"""A site that refuses the current Mullvad relay gets asked again through another one."""

import subprocess

import pytest
from test_client import FakeSession, Resp, page

from vinted_scraper import client as client_mod
from vinted_scraper import cli, ebay, vpn
from vinted_scraper.client import BlockedError, ClientSettings, VintedClient

REFUSED = dict(status=403, headers={"content-type": "text/html"}, text="Access denied")


class Mullvad:
    """Stands in for the `mullvad` command: `status` prints what version 2026.5 prints."""

    def __init__(self, relays=("de-fra-wg-203", "de-ber-wg-005", "de-dus-wg-101"), state="Connected", installed=True):
        self.relays, self.state, self.installed = list(relays), state, installed
        self.at, self.calls = 0, []

    def __call__(self, argv, **kwargs):
        assert argv[0] == "mullvad" and not kwargs.get("shell")
        self.calls.append(" ".join(argv[1:]))
        if not self.installed:
            raise FileNotFoundError("mullvad")
        if argv[1] == "reconnect":
            self.at = (self.at + 1) % len(self.relays)
            return subprocess.CompletedProcess(argv, 0, "", "")
        details = (f"\n    Relay:                  {self.relays[self.at]}\n    Features:               Quantum Resistance"
                   "\n    Visible location:       Germany, Frankfurt. IPv4: 176.119.150.69") if self.state == "Connected" else ""
        return subprocess.CompletedProcess(argv, 0, self.state + details + "\n", "")

    @property
    def changes(self):
        return self.calls.count("reconnect --wait")


@pytest.fixture
def mullvad(monkeypatch):
    fake = Mullvad()
    monkeypatch.setattr(vpn.subprocess, "run", fake)
    monkeypatch.setattr(vpn, "generation", 0)
    monkeypatch.setattr(vpn, "_changes", type(vpn._changes)())
    return fake


@pytest.fixture
def naps(monkeypatch):
    slept = []
    monkeypatch.setattr(client_mod.time, "sleep", slept.append)
    return slept


def make_client(monkeypatch, responses, **settings):
    sessions = []

    def new_session(self):
        sessions.append(self.settings.impersonate[self._fingerprint_idx])
        return FakeSession(responses, [])

    monkeypatch.setattr(VintedClient, "_new_session", new_session)
    return VintedClient(ClientSettings(min_delay=0, max_delay=0, **{"mullvad_changes_per_hour": 4, **settings})), sessions


def test_second_refusal_in_a_row_changes_the_relay(monkeypatch, mullvad, naps, caplog):
    c, sessions = make_client(monkeypatch, [Resp(**REFUSED), Resp(**REFUSED), page([{"id": 1}])])
    assert [it["id"] for it in c.search({"search_text": "x"})] == [1]
    assert mullvad.changes == 1 and len(sessions) == 3
    assert len(naps) == 1  # backed off after the first refusal, not again on the new relay
    assert "Mullvad relay changed from de-fra-wg-203 to de-ber-wg-005 (www.vinted.de: HTTP 403)" in caplog.text


def test_one_refusal_only_gets_another_fingerprint(monkeypatch, mullvad, naps):
    c, sessions = make_client(monkeypatch, [Resp(**REFUSED), page([{"id": 1}])])
    assert c.search({"search_text": "x"}) and mullvad.calls == []
    assert sessions[0] != sessions[1]


def test_off_unless_configured(monkeypatch, mullvad, naps):
    c, _ = make_client(monkeypatch, [Resp(**REFUSED) for _ in range(5)], mullvad_changes_per_hour=0)
    with pytest.raises(BlockedError):
        c.search({"search_text": "x"})
    assert mullvad.calls == []
    assert ClientSettings().mullvad_changes_per_hour == 0


@pytest.mark.parametrize("answer, settings", [
    (dict(status=503, headers={"content-type": "text/html"}, text="Service Unavailable"), {}),  # the site is down
    (dict(status=500), {}),
    (REFUSED, {"proxies": ["http://proxy.invalid:8080"]}),  # the site sees the proxy, not the relay
])
def test_what_another_relay_cannot_fix(monkeypatch, mullvad, naps, answer, settings):
    c, _ = make_client(monkeypatch, [Resp(**answer) for _ in range(5)], **settings)
    with pytest.raises(BlockedError):
        c.search({"search_text": "x"})
    assert mullvad.calls == []


def test_block_on_every_relay_stops_at_the_hourly_limit(monkeypatch, mullvad, naps):
    c, _ = make_client(monkeypatch, [Resp(**REFUSED) for _ in range(10)], mullvad_changes_per_hour=2)
    now = [5000.0]
    monkeypatch.setattr(vpn.time, "monotonic", lambda: now[0])
    with pytest.raises(BlockedError, match="giving up on /catalog: HTTP 403"):
        c.search({"search_text": "x"})
    assert mullvad.changes == 2  # 5 attempts would have allowed 3
    now[0] += 3601  # also past the site's cooldown
    with pytest.raises(BlockedError):
        c.search({"search_text": "x"})
    assert mullvad.changes == 4


def test_no_relay_change_after_the_last_attempt(monkeypatch, mullvad, naps):
    c, _ = make_client(monkeypatch, [Resp(**REFUSED) for _ in range(5)], mullvad_changes_per_hour=10)
    with pytest.raises(BlockedError):
        c.search({"search_text": "x"})
    assert mullvad.changes == 3  # after attempts 2, 3 and 4 of 5


def test_catalog_page_without_items_is_tried_on_another_relay(monkeypatch, mullvad, naps):
    refresh = Resp(200, headers={"content-type": "text/html"}, text="<html><title>Session refresh</title></html>")
    c, sessions = make_client(monkeypatch, [refresh, refresh, page([{"id": 1}])])
    assert [it["id"] for it in c.search({"search_text": "x"})] == [1]
    assert mullvad.changes == 1 and len(sessions) == 3

    c, _ = make_client(monkeypatch, [refresh, refresh, refresh])
    with pytest.raises(BlockedError, match="no item data"):
        c.search({"search_text": "x"})


@pytest.mark.parametrize("state", ["Disconnected", "Connecting", "Blocked: internet access is blocked"])
def test_vpn_that_is_off_stays_off(mullvad, state):
    mullvad.state = state
    assert vpn.relay() is None
    assert vpn.change_relay("www.vinted.de: HTTP 403", 4) is False
    assert mullvad.changes == 0 and vpn.generation == 0


def test_without_the_mullvad_command(mullvad, caplog):
    mullvad.installed = False
    assert vpn.change_relay("www.vinted.de: HTTP 403", 4) is False
    assert "Mullvad isn't connected (or the mullvad command is missing)" in caplog.text


def test_pinned_relay_is_reported_instead_of_counted_as_a_change(mullvad, caplog):
    mullvad.relays = ["de-fra-wg-203"]
    assert vpn.change_relay("www.vinted.de: HTTP 403", 4) is False
    assert mullvad.changes == 2 and "Mullvad stays on de-fra-wg-203" in caplog.text


def test_same_relay_drawn_again_is_changed_once_more(mullvad):
    mullvad.relays = ["de-fra-wg-203", "de-fra-wg-203", "de-ber-wg-005"]
    assert vpn.change_relay("www.vinted.de: HTTP 403", 4) is True
    assert vpn.relay() == "de-ber-wg-005" and len(vpn._changes) == 1


def test_older_status_format(mullvad, monkeypatch):
    old = subprocess.CompletedProcess([], 0, "Connected to se-got-wg-001 in Gothenburg, Sweden\n", "")
    monkeypatch.setattr(vpn.subprocess, "run", lambda argv, **kw: old)
    assert vpn.relay() == "se-got-wg-001"


def test_other_sites_start_fresh_sessions_after_a_change(monkeypatch, mullvad, naps):
    c, sessions = make_client(monkeypatch, [page([]), page([]), page([])])
    c.search({})
    c.search({})
    assert len(sessions) == 1
    assert vpn.change_relay("www.kleinanzeigen.de: HTTP 403", 4)  # another site's client did it
    c.search({})
    assert len(sessions) == 2

    api = ebay.EbayClient(ClientSettings(domain="www.ebay.de", ebay_client_id="id", ebay_client_secret="secret"))
    api._session = old = FakeSession([], [])
    monkeypatch.setattr(ebay.requests, "Session", lambda **kw: FakeSession([], []))
    vpn.change_relay("www.vinted.de: HTTP 403", 4)
    with pytest.raises(AttributeError):  # the fake has no request(): it got as far as using the new session
        api._send("GET", "https://api.ebay.com/x")
    assert api._session is not old


def test_ebays_call_limit_is_no_reason_for_another_relay(monkeypatch, mullvad):
    from test_ebay import Resp as ApiResp, make_client as ebay_client

    monkeypatch.setattr(ebay.time, "sleep", lambda s: None)
    api = ebay_client(ApiResp(429))
    api.settings.mullvad_changes_per_hour = 4
    with pytest.raises(BlockedError, match="call limit"):
        api.search({"search_text": "optiplex"})
    assert mullvad.calls == []


def test_run_says_at_the_start_whether_relay_changes_can_work(tmp_path, monkeypatch, mullvad, caplog):
    config = tmp_path / "config.yaml"
    config.write_text(f"database: {tmp_path / 'db.sqlite'}\nlog_file: off\nclient: {{mullvad_changes_per_hour: 3}}\n"
                      "searches:\n  - {name: pcs, query: optiplex}\n")
    monkeypatch.setattr(cli.Runner, "run_forever", lambda self: None)
    caplog.set_level("INFO")
    cli.main(["-c", str(config), "run"])
    assert "Mullvad relay de-fra-wg-203, changed when a site refuses it (at most 3 times an hour)" in caplog.text
    mullvad.state = "Disconnected"
    cli.main(["-c", str(config), "run"])
    assert "Mullvad isn't connected: no relay changes until it is" in caplog.text


def test_refusal_after_a_server_error_is_still_the_first(monkeypatch, mullvad, naps):
    c, _ = make_client(monkeypatch, [Resp(500), Resp(**REFUSED), page([{"id": 1}])])
    assert c.search({"search_text": "x"}) and mullvad.calls == []
