from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse

from . import ebay, vpn
from .client import BlockedError, ClientSettings, VintedClient, params_from_url
from .config import load_config
from .kleinanzeigen import KleinanzeigenClient, is_kleinanzeigen
from .models import Listing
from .notify import MEDALS
from .ranking import ranked
from .runner import Runner
from .scoring import build_scorer
from .storage import Store

log = logging.getLogger(__name__)
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vinted-scraper", description="Watch Vinted searches and rank deals by value.")
    parser.add_argument("-c", "--config", default="config.yaml")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="scrape forever, each search on its own interval, pausing in quiet_hours")
    once = sub.add_parser("once", help="scrape every search once and exit")
    once.add_argument("--if-due", action="store_true",
                      help="only searches whose interval is up, nothing in quiet_hours (for cron / systemd timers)")
    once.add_argument("--full", action="store_true",
                      help="page every search term deep instead of stopping at listings seen before")
    once.add_argument("--pages", type=int, default=0,
                      help="with --full: result pages per term (default: each search's `pages`)")
    once.add_argument("search", nargs="*", help="only these searches (default: all)")
    top = sub.add_parser("top", help="show the best items seen recently")
    top.add_argument("search", nargs="?")
    top.add_argument("-n", type=int, default=15)
    top.add_argument("--hours", type=float, default=72)
    podium = sub.add_parser("podium", help="show the current top listings of each search")
    podium.add_argument("search", nargs="?")
    podium.add_argument("-n", type=int, help="places (default: notify.podium of the search, else 3)")
    score = sub.add_parser("score", help="score a single title/description without scraping")
    score.add_argument("text")
    score.add_argument("--price", type=float, required=True)
    score.add_argument("--search", help="use the scorer of this configured search")
    ui = sub.add_parser("ui", help="web page for editing the config and browsing deals")
    ui.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach it from other devices (exposes your tokens)")
    ui.add_argument("--port", type=int, default=8765)
    probe = sub.add_parser("probe", help="fetch one Vinted, Kleinanzeigen or eBay search URL and print the results (connectivity check)")
    probe.add_argument("url")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format=LOG_FORMAT)

    if args.command == "probe":
        return _probe(args.url, args.config)

    if args.command == "ui":
        from .webui import serve

        serve(args.config, args.host, args.port)
        return 0

    config = load_config(args.config)
    if args.command == "score":
        search = next((s for s in config.searches if s.name == args.search), config.searches[0])
        listing = Listing(id=0, title=args.text, price=args.price, currency="EUR", url="")
        result = build_scorer(search.scorer).score(listing)
        print(json.dumps({**result.__dict__, "value": result.value}, indent=2))
        return 0
    if args.command in ("top", "podium"):
        store = Store(config.database)
        searches = [s for s in config.searches if args.search in (None, s.name)]
        if args.search and not searches:
            print(f"no search named {args.search!r}", file=sys.stderr)
            return 1
    if args.command == "podium":
        for search in searches:
            n = args.n or search.notify.podium or 3
            rows = ranked(store, search, search.notify.podium_hours, n, search.notify.min_value)
            print(f"🏆 {search.name}" + ("" if rows else "  (nothing above min_value yet)"))
            for i, row in enumerate(rows):
                medal = MEDALS[i] if i < len(MEDALS) else f"#{i + 1}"
                print(f"  {medal} {row['value']:6.1f}  {row['price']:>7g} {row['currency']}  {row['title']}")
                print(f"           {row['summary']}\n           {row['url']}")
        return 0
    if args.command == "top":
        rows = sorted((r for s in searches for r in ranked(store, s, args.hours, args.n)), key=lambda r: -r["value"])
        for row in rows[: args.n]:
            print(f"{row['value']:7.1f}  {row['price']:>7g} {row['currency']}  [{row['search']}] {row['title']}")
            print(f"         {row['summary']}\n         {row['url']}")
        return 0

    _log_to_file(config.log_file)
    runner = Runner(config)
    if args.command == "once" and args.if_due:
        # The timer fires every 10 minutes: let a search run up to 5 minutes (or a quarter of its
        # interval) early, so a 20-minute search doesn't slip to 30 because the timer came early.
        runner.run_due(slack=min(300.0, min(config.interval(s) for s in config.searches) * 60 / 4))
    elif args.command == "once":
        runner.sweep, runner.sweep_pages = args.full, args.pages
        try:
            runner.run_once(args.search)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
    else:
        _start_ignore_buttons(config)
        log.info("started: %s", ", ".join(f"{s.name} every {config.interval(s):g} min" for s in runner.active))
        for streak in runner.store.failing():
            log.warning("%s failed its last %d runs: %s", streak["what"], streak["failures"], streak["error"])
        if config.client.mullvad_changes_per_hour > 0:
            relay = vpn.relay()
            if relay is None:
                log.warning("mullvad_changes_per_hour is set, but Mullvad isn't connected: no relay changes until it is")
            else:
                log.info("Mullvad relay %s, changed when a site refuses it (at most %d times an hour)",
                         relay or "?", config.client.mullvad_changes_per_hour)
        try:
            runner.run_forever()
        except KeyboardInterrupt:
            log.info("stopped (Ctrl+C)")
        except BaseException:
            # so the log file says why the process ended, not just that the lines stop
            log.exception("stopped by an error")
            raise
    return 0


def _log_to_file(path: str) -> None:
    """`run` and `once` also write what they log to a file: the terminal's scrollback is gone after a
    restart, which is exactly when one wants to know why nothing came in for hours."""
    if not path:
        return
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    except OSError as exc:
        log.warning("can't write the log file %s: %s", path, exc)
        return
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(handler)


def _probe(url: str, config_path: str) -> int:
    if ebay.is_ebay(url):
        # the API keys come from the config (or the environment)
        settings = load_config(config_path).client if Path(config_path).exists() else ClientSettings()
        client = ebay.EbayClient(ClientSettings(domain=urlparse(url).netloc or ebay.DOMAIN,
                                                ebay_client_id=settings.ebay_client_id,
                                                ebay_client_secret=settings.ebay_client_secret))
        params = ebay.params_from_url(url)
    elif is_kleinanzeigen(url):
        client = KleinanzeigenClient(ClientSettings(domain=urlparse(url).netloc, min_delay=1, max_delay=2))
        params = {"path": urlparse(url).path}
    else:
        domain, params = params_from_url(url)
        client = VintedClient(ClientSettings(domain=domain or "www.vinted.de", min_delay=1, max_delay=2))
    try:
        items = client.search(params, per_page=20)
    except BlockedError as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        items = []
    for item in items:
        listing = Listing.from_api(item)
        print(f"{listing.price:>8g} {listing.currency}  {listing.title}  {listing.url}")
    print(f"{len(items)} items", file=sys.stderr)
    if not items:
        _diagnose(client)
    return 0


def _start_ignore_buttons(config) -> None:
    for notifier in config.notifiers:
        if notifier.get("type") == "discord" and notifier.get("bot_token"):
            from .discord_bot import IgnoreListener

            IgnoreListener(notifier["bot_token"], config.database).start()
            return


def _diagnose(client: VintedClient) -> None:
    """Print what Vinted actually answered, to debug empty results."""
    resp = client.last_response
    session = client._session
    print("\n--- diagnostics (paste this when reporting a problem) ---", file=sys.stderr)
    if hasattr(client, "_fingerprint_idx"):
        print(f"curl_cffi impersonating: {client.settings.impersonate[client._fingerprint_idx]}", file=sys.stderr)
    if session is not None and hasattr(client, "_fingerprint_idx"):
        print(f"cookies: {sorted(session.cookies.keys())}", file=sys.stderr)
    if resp is None:
        print("no API response recorded", file=sys.stderr)
        return
    print(f"last request: {resp.url}", file=sys.stderr)
    print(f"status: {resp.status_code}  content-type: {resp.headers.get('content-type')}", file=sys.stderr)
    print(f"body: {resp.text[:800]}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
