from __future__ import annotations

import dataclasses
import json
import logging
import random
import time
from urllib.parse import urlparse

from .client import BlockedError, ClientSettings, VintedClient
from .config import Config, SearchConfig
from .models import Listing
from .notify import Deal, Podium, build_notifiers
from .ranking import build_podium, changed, rescore, score_stored
from .scoring import Score, build_scorer
from .storage import Placed, Store

log = logging.getLogger(__name__)


def make_client(settings: ClientSettings) -> VintedClient:
    from .ebay import EbayClient, is_ebay
    from .kleinanzeigen import KleinanzeigenClient, is_kleinanzeigen
    from .mydealz import MydealzClient, is_mydealz
    from .shopify import ShopifyClient

    if is_ebay(settings.domain):
        return EbayClient(settings)
    if is_mydealz(settings.domain):
        return MydealzClient(settings)
    if settings.domain in settings.shop_domains:
        return ShopifyClient(settings)
    return KleinanzeigenClient(settings) if is_kleinanzeigen(settings.domain) else VintedClient(settings)


class Runner:
    def __init__(self, config: Config, client_factory=make_client):
        self.config = config
        self.store = Store(config.database)
        self.notifiers = build_notifiers(config.notifiers)
        self._client_factory = client_factory
        self._clients: dict[str, VintedClient] = {}
        self._blocked: dict[str, set[str]] = {}  # search -> sites that failed in its current run
        self._failed: dict[str, str] = {}  # site or "search <name>" -> error, since the last health report
        self._answered: set[str] = set()  # the same, for what worked
        self._gap: dict[str, float] = {}  # seconds until a search is due again, jitter included
        # `once --full`: page every query to the end (or `sweep_pages` deep) instead of stopping
        # at listings seen before, e.g. to catch up after a break or after widening the filters
        self.sweep = False
        self.sweep_pages = 0

    def client(self, domain: str) -> VintedClient:
        if domain not in self._clients:
            settings = dataclasses.replace(self.config.client, domain=domain)
            self._clients[domain] = self._client_factory(settings)
        return self._clients[domain]

    def client_for(self, search: SearchConfig, url: str = "") -> VintedClient:
        """The client of the site a listing came from (one search can span several sites)."""
        return self.client(urlparse(url).netloc or search.domain)

    def _down(self, search: SearchConfig, url: str) -> bool:
        """The listing's site failed in this run: asking it for one more page only repeats that."""
        return (urlparse(url).netloc or search.domain) in self._blocked.get(search.name, ())

    def fetch(self, search: SearchConfig) -> list[Listing]:
        seen: dict[int, Listing] = {}
        blocked = self._blocked[search.name] = set()

        def mostly_known(batch: list[dict]) -> bool:
            # Results are newest first: once a page is mostly listings from earlier runs, the
            # pages after it hold nothing new.
            ids = [int(raw["id"]) for raw in batch if str(raw.get("id") or "").isdigit()]
            return self.store.known(search.name, ids) >= len(ids) / 2

        for query in search.queries:
            domain = query.get("domain") or search.domain
            if domain in blocked:
                continue
            client = self.client(domain)
            params = {k: v for k, v in query.items() if k != "domain"}
            # Same key as before searches could span sites, so existing queries aren't crawled deep again.
            key = json.dumps(params if domain == search.domain else query, sort_keys=True)
            # Each query is fetched `pages` deep once (also after `pages` was raised); after that
            # only until the listings from earlier runs start, usually a single page.
            full = self.sweep or self.store.crawled_pages(search.name, key) < search.pages
            pages = max(search.pages, self.sweep_pages) if self.sweep else search.pages
            try:
                raw_items = client.search(params, pages=pages, until=None if full else mostly_known)
            except Exception as exc:
                # BlockedError: retries are exhausted, and hammering on with the remaining queries only
                # digs the hole deeper. Anything else is a bug or a changed site. Either way keep what
                # we have and try again next run; the other sites go on.
                if isinstance(exc, BlockedError):
                    log.error("[%s] blocked on %s %s, skipping the rest of this site this run: %s",
                              search.name, domain, params.get("search_text") or params, exc)
                else:
                    log.exception("[%s] %s %s failed, skipping the rest of this site this run",
                                  search.name, domain, params.get("search_text") or params)
                blocked.add(domain)
                self._failed[domain] = f"{type(exc).__name__}: {exc}"[:300]
                continue
            if full:
                self.store.set_crawled_pages(search.name, key, pages)
            log.info("[%s] %s %s: %d items", search.name, domain.removeprefix("www."),
                     params.get("search_text") or "(no text)", len(raw_items))
            if raw_items:
                self._answered.add(domain)
            for raw in raw_items:
                try:
                    listing = Listing.from_api(raw)
                except (KeyError, TypeError, ValueError):
                    continue
                seen.setdefault(listing.id, listing)
        return list(seen.values())

    def run_search(self, search: SearchConfig) -> list[Deal] | Podium | None:
        """Returns new deals, or in podium mode the new podium (None if it didn't change)."""
        scorer = build_scorer(search.scorer)
        listings = []
        for item in self.fetch(search):
            if search.keeps(item):
                listings.append(item)
            else:
                # Stored too, so paging knows it has seen it and a looser filter later picks it up.
                self.store.upsert(search.name, item, Score(0, item.effective_price, "excluded by filters", reject="excluded"))
        scored: list[tuple[Listing, Score]] = []
        detail_budget = search.fetch_details
        failures: list[Exception] = []
        log.info("[%s] scoring %d listings (fetching up to %d descriptions)", search.name, len(listings), detail_budget)
        for listing in listings:
            prev = self.store.previous(search.name, listing.id)
            # A description fetched earlier beats the snippet some sites put in search results.
            if prev and len(prev.description) > len(listing.description):
                listing.description, listing.partial_description = prev.description, prev.partial
            try:
                score = scorer.score(listing)
                if (score.needs_details and detail_budget > 0 and (score.reject is None or score.reject.endswith(" unknown"))
                        and (not listing.description or listing.partial_description)
                        and not self._down(search, listing.url)):
                    detail_budget -= 1
                    desc = self.client_for(search, listing.url).item_description(listing.id)
                    if desc:
                        listing.description, listing.partial_description = desc, False
                        if search.exclude and search.exclude.search(desc):
                            # Still stored, so the description isn't fetched again next run.
                            score = Score(0, listing.effective_price, "excluded by description", reject="excluded")
                        else:
                            score = scorer.score(listing)
            except Exception as exc:
                # One odd listing must not take down the whole search. It is stored as rejected
                # so a description fetched above stays cached; the next run scores it again.
                log.exception("[%s] could not score %s (%s)", search.name, listing.id, listing.title)
                failures.append(exc)
                score = Score(0, listing.effective_price, "scoring failed", reject="scoring error")
            self.store.upsert(search.name, listing, score)
            scored.append((listing, score))
        if failures and len(failures) == len(listings):
            # Every listing failed: that's a scorer bug, not odd listings. Let run_once report it.
            self.store.commit()
            raise RuntimeError(f"scoring failed for all {len(failures)} listings") from failures[-1]

        rules = search.notify
        rescored = rescore(self.store, search, rules.podium_hours, skip={lst.id for lst, _ in scored}, scorer=scorer)
        log.debug("[%s] rescored %d stored listings", search.name, rescored)
        if rules.podium > 0:
            podium = self.update_podium(search, {lst.id for lst, _ in scored}, scorer)
            self.store.commit()
            log.info("[%s] %d listings, podium %s", search.name, len(scored), "changed" if podium else "unchanged")
            return podium

        deals: list[Deal] = []
        ignored = self.store.ignored()
        for listing, score in sorted(scored, key=lambda pair: pair[1].value, reverse=True):
            if score.reject or score.value < rules.min_value or listing.id in ignored:
                continue
            prev = self.store.previous(search.name, listing.id)
            notified = prev.notified_price if prev else None
            if notified is None or (rules.price_drop and listing.price < notified - 0.01):
                deals.append(
                    Deal(search.name, listing.title, listing.price, listing.currency, score.value,
                         score.summary, listing.url, listing.photo, price_drop_from=notified, extra=listing.extra,
                         item_id=listing.id)
                )
                self.store.mark_notified(search.name, listing.id, listing.price)
            if len(deals) >= rules.top:
                break
        self.store.commit()
        log.info("[%s] %d listings, %d new deals%s", search.name, len(scored), len(deals),
                 f", {len(failures)} could not be scored" if failures else "")
        return deals

    def update_podium(self, search: SearchConfig, seen: set[int], scorer=None) -> Podium | None:
        """Rank the best stored listings and return the podium if it differs from the last one sent."""
        rules = search.notify
        down = self._blocked.get(search.name)
        if down:
            # Whether their missing listings were sold can't be checked now, so those keep their places
            # until a clean run. The other sites' listings are ranked as usual: one site being down
            # used to freeze the whole podium, which meant no alerts at all for as long as it lasted.
            log.info("[%s] %s failed this run: its listings stay ranked unchecked", search.name, ", ".join(sorted(down)))
        # Items not in this run's results may have been sold (search is newest first, so older
        # listings simply drop off the first page). Their item page tells us.
        checks, checked = rules.podium * 2, set()
        while True:
            rows = self.store.top(search.name, rules.podium, rules.podium_hours, rules.min_value)
            # Missing from this run's results (sold?) or known without its full description (Vinted results
            # have none, Kleinanzeigen only a snippet), which may say "nur PayPal F&F": look at the listing.
            unverified = [r["id"] for r in rows if (r["id"] not in seen or r["partial"] or not r["description"])
                          and r["id"] not in checked and not self._down(search, r["url"])]
            if not unverified or checks <= 0:
                break
            urls = {r["id"]: r["url"] for r in rows}
            for item_id in unverified[:checks]:
                checks -= 1
                checked.add(item_id)
                page = self.client_for(search, urls[item_id]).item_page(item_id, url=urls[item_id])
                if page is None or page.available is None:
                    # Blocked, or the site changed its page again: keep it ranked, but say so.
                    log.warning("[%s] couldn't tell whether %s is still for sale", search.name, urls[item_id])
                    continue
                if page.available:
                    self.store.mark_seen(search.name, item_id)
                    self._complete(search, scorer, item_id, page.description, page.price)
                else:
                    log.info("[%s] no longer for sale (%s): %s", search.name, page.status or "gone", urls[item_id])
                    self.store.mark_gone(search.name, item_id)

        old = self.store.podium(search.name)
        new = [Placed(r["id"], r["price"], r["title"]) for r in rows]
        if not changed(old, new, rules.price_drop):
            return None
        self.store.save_podium(search.name, new)
        for r in rows:
            self.store.mark_notified(search.name, r["id"], r["price"])
        if not rows:
            return None
        podium = build_podium(search.name, rows, old)
        podium.collected = self.store.collected(search.name)
        return podium

    def _complete(self, search: SearchConfig, scorer, item_id: int, description: str,
                  price: float | None = None) -> None:
        """The availability check loaded the listing anyway: keep its full description and current
        price and rescore, so a podium place never rests on a search snippet ("Es ist ein i5
        verbaut. Es...") or on a price the seller has changed since."""
        listing = self.store.listing(search.name, item_id)
        if not listing:
            return
        longer = len(description) > len(listing.description)
        repriced = price is not None and price > 0 and abs(price - listing.price) > 0.01
        if longer:
            self.store.set_description(search.name, item_id, description)
        if repriced:
            log.info("[%s] price changed %g -> %g: %s", search.name, listing.price, price, listing.url)
            self.store.set_price(search.name, item_id, price)
        if longer or repriced:
            listing = self.store.listing(search.name, item_id)
            self.store.update_score(search.name, item_id, score_stored(listing, search, scorer or build_scorer(search.scorer)))

    @property
    def active(self) -> list[SearchConfig]:
        return [s for s in self.config.searches if s.enabled]

    def run_once(self, names: list[str] | None = None) -> list[Deal]:
        """Run every enabled search (or the named ones, even if disabled) now, whatever its schedule."""
        unknown = set(names or []) - {s.name for s in self.config.searches}
        if unknown:
            raise ValueError(f"no search named {', '.join(sorted(unknown))}")
        return self.run_searches([s for s in self.config.searches if s.name in names] if names else self.active)

    def run_due(self, slack: float = 0.0) -> list[Deal]:
        """Run the searches whose interval is up, unless it's quiet hours.

        `slack` lets a search run a bit early: a systemd timer that fires every 10 minutes
        would otherwise turn a 20-minute interval into 30 when it fires a few seconds early.
        """
        now = time.time()
        if self.config.is_quiet(_minute_of_day(now)):
            log.info("quiet hours, nothing to do")
            return []
        due = [s for s in self.active if self.seconds_until_due(s, now) <= slack]
        return self.run_searches(due)

    def seconds_until_due(self, search: SearchConfig, now: float) -> float:
        last = self.store.last_run(search.name)
        if last is None:
            return 0.0
        return last + self._gap.get(search.name, self.config.interval(search) * 60) - now

    def _schedule(self, search: SearchConfig) -> None:
        interval = self.config.interval(search) * 60
        # ±jitter so runs never happen at exact, bot-like intervals; at most a quarter of the interval
        spread = min(self.config.jitter_minutes * 60, interval / 4)
        self._gap[search.name] = interval + random.uniform(-spread, spread)

    def run_searches(self, searches: list[SearchConfig]) -> list[Deal]:
        all_deals: list[Deal] = []
        for search in searches:
            started = time.time()
            try:
                self._schedule(search)
                self.store.set_last_run(search.name, started)
                result = self.run_search(search)
            except Exception as exc:
                log.exception("[%s] search crashed", search.name)
                self._failed[f"search {search.name}"] = f"{type(exc).__name__}: {exc}"[:300]
                continue
            self._answered.add(f"search {search.name}")
            if isinstance(result, Podium):
                all_deals += result.deals
                if False in [self._deliver(notifier.send_podium, result) for notifier in self.notifiers]:
                    # The next run compares against what was last delivered, so it sends this again.
                    log.warning("[%s] podium alert failed, sending it again next run", search.name)
                    self.store.save_podium(search.name, result.previous)
                    self.store.commit()
            elif result:
                all_deals += result
                for notifier in self.notifiers:
                    self._deliver(notifier.send, result)
            log.info("[%s] run took %.0f s", search.name, time.time() - started)
        try:
            self.report_health()
        except Exception:
            log.exception("could not report which sites are failing")
        return all_deals

    @staticmethod
    def _deliver(send, message) -> bool | None:
        """A notifier that raises counts as not delivered instead of ending the run."""
        try:
            return send(message)
        except Exception:
            log.exception("notifier failed")
            return False

    def report_health(self) -> None:
        """Tell the notifiers once when a site (or a whole search) failed several runs in a row, and
        once when it works again. Without it an outage looks exactly like a quiet day."""
        failed, answered = self._failed, self._answered - self._failed.keys()
        self._failed, self._answered = {}, set()
        after = self.config.alert_after_failures
        for what, error in failed.items():
            streak = self.store.failed(what, error)
            if after > 0 and streak["failures"] >= after and not streak["alerted"]:
                if self._tell(f"⚠️ {what} has failed {streak['failures']} runs in a row, since {_clock(streak['since'])}. "
                              f"Its listings are missing until it works again.\nLast error: {error}"):
                    self.store.set_alerted(what)
        for what in answered:
            streak = self.store.recovered(what)
            if streak:
                log.info("%s works again after %d failed runs", what, streak["failures"])
                if streak["alerted"]:
                    self._tell(f"✅ {what} works again (was failing since {_clock(streak['since'])}).")

    def _tell(self, text: str) -> bool:
        log.warning("%s", text.replace("\n", " "))
        sent = [self._deliver(notifier.send_text, text) for notifier in self.notifiers]
        return True in sent or False not in sent

    def run_forever(self) -> None:
        if not self.active:
            log.error("every search is disabled (enabled: false), nothing to run")
            return
        while True:
            try:
                delay = self._tick()
            except Exception:
                # e.g. SQLite "database is locked": one bad moment must not end a process meant to run for weeks
                log.exception("run failed, trying again in a minute")
                delay = 60.0
            _sleep(delay)

    def _tick(self) -> float:
        """Run what is due; returns the seconds to sleep until the next look."""
        now = time.time()
        if self.config.is_quiet(_minute_of_day(now)):
            wait = _seconds_until(self.config.quiet_hours[1], now)
            log.info("quiet hours, sleeping %.0f min", wait / 60)
            return wait
        self.run_due()
        now = time.time()
        waits = {s.name: self.seconds_until_due(s, now) for s in self.active}
        name = min(waits, key=waits.get)
        delay = max(60.0, waits[name])
        log.info("next: %s in %.1f min", name, delay / 60)
        return delay


def _sleep(seconds: float) -> None:
    """Sleep until the wall clock has moved on by `seconds`. A single long time.sleep doesn't count
    the time a laptop is suspended, so the quiet-hours sleep would run on for hours after waking up."""
    end = time.time() + seconds
    while (left := end - time.time()) > 0:
        time.sleep(min(60.0, left))


def _clock(when: float) -> str:
    return time.strftime("%H:%M" if time.time() - when < 20 * 3600 else "%d.%m. %H:%M", time.localtime(when))


def _minute_of_day(when: float) -> int:
    t = time.localtime(when)
    return t.tm_hour * 60 + t.tm_min


def _seconds_until(minute_of_day: int, now: float) -> float:
    """Seconds from `now` until the next time the local clock shows `minute_of_day`."""
    t = time.localtime(now)
    minutes = (minute_of_day - (t.tm_hour * 60 + t.tm_min)) % (24 * 60)
    return max(60.0, minutes * 60 - t.tm_sec)
