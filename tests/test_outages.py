"""One site failing must not silence the others, and an outage must be visible."""

import copy
import logging

import pytest
from test_runner import FakeClient, make_runner

from vinted_scraper import cli
from vinted_scraper import runner as runner_mod
from vinted_scraper.client import BlockedError, ClientSettings, VintedClient
from vinted_scraper.config import Config, NotifyRules, SearchConfig
from vinted_scraper.kleinanzeigen import ID_OFFSET
from vinted_scraper.notify import DiscordNotifier, Notifier, TelegramNotifier, WebhookNotifier
from vinted_scraper.runner import Runner

VINTED, KLEINANZEIGEN = "www.vinted.de", "www.kleinanzeigen.de"


class Recorder(Notifier):
    def __init__(self):
        self.deals, self.podiums, self.texts = [], [], []
        self.delivered = None

    def send(self, deals):
        self.deals.append(deals)

    def send_podium(self, podium):
        self.podiums.append(podium)

    def send_text(self, text):
        self.texts.append(text)
        return self.delivered


def blocked(params, pages=1, until=None):
    raise BlockedError("giving up on /catalog: HTTP 403")


def two_sites(tmp_path, catalog_items, **notify):
    search = SearchConfig(
        name="pcs", domain=VINTED, scorer={"type": "computer"}, notify=NotifyRules(min_value=1, top=10, **notify),
        queries=[{"search_text": "optiplex", "domain": VINTED}, {"search_text": "optiplex", "domain": KLEINANZEIGEN}],
        fetch_details=5,
    )
    cfg = Config(searches=[search], client=ClientSettings(), notifiers=[], database=str(tmp_path / "db.sqlite"))
    clients = {VINTED: FakeClient(ClientSettings(domain=VINTED), catalog_items),
               KLEINANZEIGEN: FakeClient(ClientSettings(domain=KLEINANZEIGEN), [])}
    runner = Runner(cfg, client_factory=lambda settings: clients[settings.domain])
    rec = Recorder()
    runner.notifiers = [rec]
    return runner, clients, rec


def kleinanzeigen_item(catalog_items, title):
    item = copy.deepcopy(catalog_items[0])
    item.update(id=ID_OFFSET + 900, title=title, url="https://www.kleinanzeigen.de/s-anzeige/900",
                description="Voll funktionsfähig, Versand möglich.")
    return item


def test_blocked_site_does_not_freeze_the_podium_of_the_others(tmp_path, catalog_items):
    runner, clients, rec = two_sites(tmp_path, catalog_items, podium=3)
    runner.run_once()
    assert [d.item_id for d in rec.podiums[0].deals] == [101, 102, 105]

    clients[VINTED].search = blocked
    clients[VINTED].page_calls.clear()
    clients[VINTED].detail_calls.clear()
    clients[KLEINANZEIGEN].items = [kleinanzeigen_item(catalog_items, "ThinkCentre M920q i7-8700T 32GB 512GB SSD")]
    runner.run_once()
    assert [d.item_id for d in rec.podiums[1].deals] == [ID_OFFSET + 900, 101, 102]  # Vinted's keep their places
    assert clients[VINTED].page_calls == [] and clients[VINTED].detail_calls == []  # and aren't asked about


def test_no_descriptions_from_a_site_that_failed_midway(tmp_path, catalog_items):
    runner, fake = make_runner(tmp_path, catalog_items, descriptions={105: "i7-8700T, 32GB RAM"}, fetch_details=5)
    client = runner.client(VINTED)
    original, calls = client.search, []

    def second_term_blocked(params, pages=1, until=None):
        calls.append(params)
        if len(calls) > 1:
            raise BlockedError("403")
        return original(params, pages)

    client.search = second_term_blocked
    deals = runner.run_once()
    assert deals and client.detail_calls == []  # the first term's listings are still ranked


def test_bug_in_one_sites_client_leaves_the_others_running(tmp_path, catalog_items, caplog):
    runner, clients, rec = two_sites(tmp_path, catalog_items)

    def broken(params, pages=1, until=None):
        raise KeyError("resultAds")

    clients[KLEINANZEIGEN].search = broken
    assert runner.run_once()
    assert "www.kleinanzeigen.de optiplex failed" in caplog.text
    assert [row["what"] for row in runner.store.failing()] == [KLEINANZEIGEN]
    assert "KeyError" in runner.store.failing()[0]["error"]


def test_outage_and_recovery_are_each_reported_once(tmp_path, catalog_items):
    runner, clients, rec = two_sites(tmp_path, catalog_items)
    working = clients[VINTED].search
    clients[KLEINANZEIGEN].items = [kleinanzeigen_item(catalog_items, "Dell OptiPlex 3060 Micro i5-8500T 16GB 256GB")]
    clients[VINTED].search = blocked
    runner.run_once()
    assert rec.texts == []  # one failed run is no outage yet
    runner.run_once()
    [alert] = rec.texts
    assert alert.startswith("⚠️ www.vinted.de has failed 2 runs in a row, since ")
    assert "giving up on /catalog: HTTP 403" in alert
    runner.run_once()
    assert len(rec.texts) == 1 and runner.store.failing()[0]["failures"] == 3

    clients[VINTED].items = []  # answers, but with nothing: not proof that it works
    clients[VINTED].search = working
    runner.run_once()
    assert len(rec.texts) == 1 and runner.store.failing()
    clients[VINTED].items = catalog_items
    runner.run_once()
    assert rec.texts[1].startswith("✅ www.vinted.de works again (was failing since ")
    runner.run_once()
    assert len(rec.texts) == 2 and runner.store.failing() == []


def test_short_outage_is_not_reported_at_all(tmp_path, catalog_items):
    runner, clients, rec = two_sites(tmp_path, catalog_items)
    working = clients[VINTED].search
    clients[VINTED].search = blocked
    runner.run_once()
    clients[VINTED].search = working
    runner.run_once()
    assert rec.texts == [] and runner.store.failing() == []


def test_outage_alerts_can_be_turned_off(tmp_path, catalog_items):
    runner, clients, rec = two_sites(tmp_path, catalog_items)
    runner.config.alert_after_failures = 0
    clients[VINTED].search = blocked
    for _ in range(3):
        runner.run_once()
    assert rec.texts == [] and runner.store.failing()[0]["failures"] == 3


def test_undelivered_outage_alert_is_sent_again(tmp_path, catalog_items):
    runner, clients, rec = two_sites(tmp_path, catalog_items)
    clients[VINTED].search = blocked
    rec.delivered = False
    runner.run_once()
    runner.run_once()
    assert len(rec.texts) == 1
    rec.delivered = None
    runner.run_once()
    runner.run_once()
    assert len(rec.texts) == 2 and "failed 3 runs" in rec.texts[1]


def test_streak_survives_a_restart(tmp_path, catalog_items):
    runner, clients, rec = two_sites(tmp_path, catalog_items)
    clients[VINTED].search = blocked
    runner.run_once()
    runner2, clients2, rec2 = two_sites(tmp_path, catalog_items)  # e.g. the systemd timer: a new process per run
    clients2[VINTED].search = blocked
    runner2.run_once()
    assert len(rec2.texts) == 1


def test_crashing_search_is_reported(tmp_path, catalog_items, monkeypatch):
    class Broken:
        def score(self, listing):
            raise ZeroDivisionError("bug")

    monkeypatch.setattr("vinted_scraper.runner.build_scorer", lambda cfg: Broken())
    runner, clients, rec = two_sites(tmp_path, catalog_items)
    runner.run_once()
    runner.run_once()
    [alert] = rec.texts
    assert alert.startswith("⚠️ search pcs has failed 2 runs") and "scoring failed for all" in alert


def test_notifier_that_raises_does_not_end_the_run(tmp_path, catalog_items, caplog):
    runner, clients, rec = two_sites(tmp_path, catalog_items)

    def boom(deals):
        raise ConnectionError("discord is down")

    rec.send = boom
    assert runner.run_once()
    assert "notifier failed" in caplog.text


def test_sleep_follows_the_wall_clock(monkeypatch):
    clock, naps = [0.0], []

    def nap(seconds, suspended=0.0):
        naps.append(seconds)
        clock[0] += seconds + suspended

    monkeypatch.setattr(runner_mod.time, "time", lambda: clock[0])
    monkeypatch.setattr(runner_mod.time, "sleep", nap)
    runner_mod._sleep(150)
    assert naps == [60, 60, 30]
    naps.clear()
    monkeypatch.setattr(runner_mod.time, "sleep", lambda s: nap(s, suspended=8 * 3600))  # the laptop lid was closed
    runner_mod._sleep(6 * 3600)
    assert naps == [60]


def test_run_forever_survives_a_failed_run(tmp_path, catalog_items, monkeypatch, caplog):
    class Stop(BaseException):
        pass

    runner, _ = make_runner(tmp_path, catalog_items)
    ticks = iter([RuntimeError("database is locked"), 1200.0, Stop()])
    naps = []

    def tick():
        result = next(ticks)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(runner, "_tick", tick)
    monkeypatch.setattr(runner_mod, "_sleep", naps.append)
    with pytest.raises(Stop):
        runner.run_forever()
    assert naps == [60.0, 1200.0] and "run failed, trying again in a minute" in caplog.text


def test_status_messages_per_notifier(monkeypatch):
    sent = []
    monkeypatch.setattr("vinted_scraper.notify._post", lambda url, payload, headers=None: sent.append(payload) or True)
    assert DiscordNotifier("https://discord.invalid/hook").send_text("⚠️ down") is True
    assert DiscordNotifier(bot_token="tok", channel_id=42).send_text("⚠️ down") is True
    TelegramNotifier("tok", "7").send_text("⚠️ down")
    WebhookNotifier("https://example.invalid/hook").send_text("⚠️ down")
    assert sent[0] == {"content": "⚠️ down", "embeds": []}
    assert sent[1]["content"] == "⚠️ down" and not sent[1].get("components")
    assert sent[2]["text"] == "⚠️ down" and sent[3] == {"status": "⚠️ down"}
    assert Notifier().send_text("x") is False  # a notifier without status messages hasn't delivered it


def test_log_file_keeps_what_was_logged(tmp_path):
    root = logging.getLogger()
    before = list(root.handlers)
    path = tmp_path / "logs" / "scraper.log"
    try:
        cli._log_to_file(str(path))
        cli._log_to_file("")  # off
        cli._log_to_file(str(tmp_path / "logs" / "scraper.log" / "below-a-file.log"))  # can't be written: goes on without
        [handler] = [h for h in root.handlers if h not in before]
        logging.getLogger("vinted_scraper.runner").error("[pcs] blocked on www.vinted.de")
        handler.flush()
        assert "ERROR vinted_scraper.runner: [pcs] blocked on www.vinted.de" in path.read_text()
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()


def test_probe_reports_a_block(monkeypatch, capsys):
    monkeypatch.setattr(VintedClient, "search", lambda self, params, per_page=96: blocked(params))
    assert cli.main(["probe", "https://www.vinted.de/catalog?search_text=optiplex"]) == 0
    err = capsys.readouterr().err
    assert "blocked: giving up on /catalog: HTTP 403" in err and "0 items" in err
