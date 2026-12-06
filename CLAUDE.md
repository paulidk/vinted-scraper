# CLAUDE.md

Notes for Claude Code sessions in this repo. Also read `README.md` and `git log`: the commit
messages explain why each change was made.

## What this is

A Vinted watcher. Every ~30 min it scrapes the configured searches, gives each listing a
value score (points per 100 € of total cost), stores results in SQLite, and notifies about
new deals and price drops. It was built for used mini PCs (OptiPlex Micro, ThinkCentre Tiny,
EliteDesk Mini, NUC, ...), but any Vinted search works through the generic `rules` / `price`
scorers. A local web UI edits `config.yaml`.

## The user's setup

- Arch Linux, **fish** shell. Activate the venv with `source .venv/bin/activate.fish`, not
  `activate`. Arch blocks system-wide `pip install` (PEP 668), so always use the venv, or call
  `.venv/bin/python` / `.venv/bin/pip` directly.
- Checkout: `~/scraper/vinted-scraper`. The scraper runs as `run` in a terminal (no systemd unit installed).
- Mullvad VPN is on (app 2026.5, location `country de`, no split tunnelling). Vinted refuses some of its
  exits completely; `client.mullvad_changes_per_hour: 4` in the user's config changes the relay then, see "Outages".
- Branch `claude/vinted-mini-pc-scraper-u4ym6a` is the only branch and is used as main.
  Commit and push there.
- `config.yaml`, `config.yaml.bak`, `.env` and `data/` are gitignored. They hold the user's
  settings and may contain Discord/Telegram tokens. Never commit them.

## Commands

```fish
python -m pytest -q                                 # all tests are offline, no network needed
ruff check --select E,F,W,B --ignore E501 .         # lint config used so far
python -m vinted_scraper probe "https://www.vinted.de/catalog?search_text=optiplex"  # live check
python -m vinted_scraper -v -c config.yaml once     # one full run with debug logging
python -m vinted_scraper -c config.yaml run         # forever, each search on its own interval, quiet_hours off
python -m vinted_scraper -c config.yaml once        # every search now; `once --if-due` = only due ones (timer)
python -m vinted_scraper -c config.yaml once --full --pages 10 mini-pc   # deep re-sweep, ignores "already known"
python -m vinted_scraper -c config.yaml top         # best items seen in the last 72h (rescored first)
python -m vinted_scraper -c config.yaml podium      # current top-N of every search
python -m vinted_scraper -c config.yaml ui          # config editor at http://localhost:8765
python -m vinted_scraper -c config.yaml score "M720q i5-8500T 16GB 256GB" --price 100
```

`probe` prints a diagnostics block (status, cookies, start of the response) when it finds
nothing. Start there when scraping breaks, and read `data/scraper.log` (`log_file`): `run` and `once`
write everything they log there. `.venv/bin/ruff` when `ruff` isn't on the PATH.

## Layout

| File | Role |
|---|---|
| `vinted_scraper/client.py` | curl_cffi HTTP client, Cloudflare handling, catalog-page and item-page parsing |
| `vinted_scraper/kleinanzeigen.py` | Kleinanzeigen client: search paths, Astro island parsing, listing page (description, reserved/deleted) |
| `vinted_scraper/mydealz.py`, `shopify.py` | Mydealz group RSS feeds; Shopify shops' `products.json` (refurbishers like it-versand.com) |
| `vinted_scraper/ebay.py` | eBay client on the official Browse API (OAuth app token), search filters, `getItem` for description/ended/price |
| `vinted_scraper/vpn.py` | `mullvad reconnect` when a site refuses the current relay (`mullvad_changes_per_hour`) |
| `vinted_scraper/models.py` | `Listing` built from a normalized item dict |
| `vinted_scraper/scoring/cpu_db.py` | ~380 CPUs (mini PC, desktop, Xeon, EPYC) → approx. PassMark + TDP, estimation for unknown models |
| `vinted_scraper/scoring/gpu_db.py` | ~120 graphics cards → approx. G3D Mark, idle watts |
| `vinted_scraper/scoring/specs.py` | free-text → CPU, GPU, RAM, storage, form factor, defect/lot/barebone/part/offsite flags |
| `vinted_scraper/scoring/computer.py` | mini PC value scorer: points vs. price + fees + shipping + electricity |
| `vinted_scraper/scoring/memory.py` | `type: ram`: RAM sticks/kits → GB, DDR gen, SO-DIMM/DIMM, MHz; points = GB |
| `vinted_scraper/scoring/drives.py` | `type: drive`: drive sets → TB, HDD/SSD, 3.5"/2.5", hours; cost adds idle power per drive |
| `vinted_scraper/scoring/nas.py` | `type: nas`: model → bays, x86, year (Synology/QNAP/Asustor/...); included TB |
| `vinted_scraper/scoring/rules.py` | generic regex-points scorer; `type: price` = no rules = cheapest first |
| `vinted_scraper/runner.py` | fetch → filter → score (+ optional description fetch) → store → notify |
| `vinted_scraper/ranking.py` | rescoring stored listings with the current config; podium diff → `Podium` message |
| `vinted_scraper/storage.py` | SQLite: seen items, cached descriptions, notified price, sold (`gone`), last podium per search, failure streaks (`health`) |
| `vinted_scraper/notify.py` | console, Discord, Telegram, ntfy, generic webhook |
| `vinted_scraper/discord_bot.py` | gateway connection that receives Ignore button presses |
| `vinted_scraper/config.py` | YAML loading, `${VAR}` / `${VAR:-default}` expansion, search URL → params |
| `vinted_scraper/webui.py` + `webui.html` | stdlib-only config editor, no CDN, works offline |
| `deploy/`, `Dockerfile`, `docker-compose.yml` | systemd timer (`once` every 30 min), Docker (`run`; `--profile ui` for the editor) |

## How scraping works (and what broke before)

- **The JSON API is gone.** `/api/v2/catalog/items` now returns 404. Search results are
  server-rendered into the Next.js RSC payload of the `/catalog` HTML page.
  `parse_catalog_page` pulls the items out and `_normalize_item` maps them onto the *old
  API field names*, so `Listing.from_api` and everything downstream didn't change. The
  catalog page always renders 96 items per page.
- **Descriptions** come from the item page's JSON-LD (`parse_item_description`), because
  `/api/v2/items/{id}/details` now returns 403. Search results don't include descriptions,
  so the runner fetches up to `fetch_details` of them per run, only for listings whose
  title lacks a CPU or RAM, and caches them in SQLite.
- **Anti-bot:** curl_cffi impersonates real browser TLS/HTTP2 fingerprints. The User-Agent
  is never overridden, because it must match the fingerprint. The client:
  - loads the homepage first to collect cookies, and renews the session on 401
  - waits a random 2–6 s between requests; each search's schedule has ±4 min jitter (≤ 1/4 interval)
  - on 403/429/challenge, backs off exponentially, then rotates fingerprint (and proxy); from the second
    refusal in a row it changes the Mullvad relay instead of waiting, if that is turned on (`vpn.py`)
  - after `max_retries` raises `BlockedError` and trips its `Breaker`: for `cooldown_minutes` every further
    request to that site fails at once (the runner skips the site's remaining terms anyway)
- **Stale sessions:** after about a day a kept session gets status 200 pages without items ("Session
  refresh"; seen on the user's machine, not captured here). `session_hours` (default 6) renews it, and
  `search` retries once with a fresh session when a page has no item data. Still none on page 1 raises
  `BlockedError` (a later page: keep the earlier ones). A search without results is not that case: it
  still has an item block with `items: []` (checked live 2026-11-10). Kleinanzeigen's empty result has no
  `resultAds` island at all, so there an item-less page stays an empty result.
- **Expect Vinted to change its site again.** When it does, the catalog parsing in
  `client.py` is the place to fix. The client tests build small fake catalog pages
  (`catalog_html` in `tests/test_client.py`) in the format seen at the time, so passing tests
  don't prove it works live. Verify against the live site with `probe`. The cloud sandbox
  this was first written in could not reach vinted.de at all, so the scraping code was fixed
  from live responses captured on the user's machine.

## Kleinanzeigen (`kleinanzeigen.py`)

Second source. A search runs on `sites: [vinted, kleinanzeigen]` (or `site:` for one): `config._search`
turns every search term into one query per site, each query dict carrying its `domain`
(`params` = Vinted filters, `kleinanzeigen` = Kleinanzeigen filters; a Kleinanzeigen-only search may
use `params`). The runner picks the client per query (`make_client` by domain) and per listing
(`client_for` by the listing URL's host) for descriptions and availability checks. All results of a
search share one ranking. Kleinanzeigen ids are stored as `ID_OFFSET` (10^15) + ad id so they can't
collide with Vinted ids; `item_page` strips it. `crawled` keys leave out the domain for the search's
main site, so queries crawled before multi-site support aren't crawled deep again. Verified live on 2026-10-24:

- Search results are an Astro page. The `astro-island` whose `props` contain `resultAds` holds every
  listing (id, title, description snippet ending in "...", seoLink, price text like "120 € VB",
  locationName/parentLocationName, shippingAvailableValue, posterType, imageList), encoded as
  `[type, value]` pairs (type 1 = array). Sponsored slots have no `organicAdPreview`.
- Paths: `/s-<filters>/<query>/k0c<cat>[l<loc>r<km>]`, filters `anzeige:angebote` (no "Gesuche"),
  `preis:min:max`, `versand:ja`, `anbieter:privat`, `seite:N`. Newest first is the default.
  25 listings per page plus top ads. Pasted URLs keep their path; `seite:N` goes before the query.
- `/s-anzeige/<id>` works without the slug; a deleted listing redirects to `/`. Full description is
  `#viewad-description-text`. Reserved listings are detected by "Reserviert" in the h1.
- `Listing.partial_description` marks the snippet: the runner fetches the full text when specs are
  missing, and a longer stored description wins over the snippet afterwards.
- `Listing.extra` ("06112 Halle · nur Abholung · VB") is stored and shown in alerts.
- `buyNowEnabled` on a result = the site's own checkout; `_normalize` adds "Direkt kaufen" to `extra`.
- The user's config: mini-pc (14 terms), desktops (Vinted category 3581 + Kleinanzeigen 228) and
  servers (13 terms incl. workstations), all on both sites, Kleinanzeigen with `shipping: true`.

## eBay (`ebay.py`)

Third source, `sites: [..., ebay]`, filters under `ebay:` (`category`, `seller`, `country`,
`conditions`). Uses the Browse API (`api.ebay.com/buy/browse/v1`), not the website: www.ebay.de answers
scripts with 403. Keys: `client.ebay_client_id` / `ebay_client_secret` or `EBAY_CLIENT_ID` /
`EBAY_CLIENT_SECRET`; missing or rejected keys are logged once and the site is skipped (not a block, so
podiums still update). 429 = daily call limit -> `BlockedError`. Search: `sort=newlyListed`, 100 per
page, `deliveryCountry:DE` + `itemLocationCountry:DE` by default, fixed price/best offer only (results also listing `AUCTION`, i.e. auctions with Sofort-Kaufen, are
dropped), no "for parts" condition. Ids are `ID_OFFSET` (2·10^15) + legacy item id; URLs are rebuilt as
`www.ebay.de/itm/<id>` without tracking params, so `client_for` finds the client by host.
`Listing.shipping` (stored column `shipping`) is the quoted cost and replaces `shipping_estimate` in
every scorer (`Listing.shipping_or`). Category ids were checked on ebay.de 2026-10-28: 179 PC Desktops & All-in-Ones, 11211
Computerserver, 170083 Arbeitsspeicher, 56083 Interne Festplatten, 106273 Netzgebundener Speicher.
The tests use fake responses built from eBay's documented format. The user's keys are in `config.yaml`,
so `probe` with an ebay.de search URL checks it live.

Auctions are always out, by the user's decision (2026-11-01, over an earlier `notify.auction_hours` that
showed them near their end). The `buyingOptions` filter lets through auctions that also offer `FIXED_PRICE`
or `BEST_OFFER` (seen live), so `_normalize` drops any result marked `AUCTION`. Ones stored earlier have
"Auktion" in `extra`; `LISTED` in `storage.py` hides them.

## Mydealz and Shopify (`mydealz.py`, `shopify.py`)

Feeds, not searches: `config._search` makes one query per `mydealz.groups` entry / `shopify.collections` URL and
ignores search terms for them (`FEEDS`). Mydealz: `/rss/gruppe/<group>`, 30 newest, price and shop in
`pepper:merchant`, ids `ID_OFFSET` 3·10^15 + thread id; a deal page has `"isExpired":true`, `/deals/<id>` without
slug is 410, so `item_page` takes the stored `url` (every client's `item_page(item_id, url="")` does now).
Shopify: `/collections/<c>/products.json` (250 per page), one listing per variant in stock, ids 4·10^15 + variant id,
URL `/products/<handle>?variant=<id>`; `/products/<handle>.js` (prices in cents) for availability. `make_client`
knows shop hosts from `ClientSettings.shop_domains`, filled by `load_config`. `specs._shop` exempts eBay, Mydealz
and `/products/` URLs from the payment and pickup checks. Checked live 2026-11-04 (mydealz mini-pc, it-versand).
Amazon Retourenkauf returns a captcha page and refurbed.de shows models "ab" a price without fixed specs: not sources.

## Spec parsing rules (`specs.py`)

RAM vs. storage is the hard part. The current design (commit `d7b6afa`):

1. Find every size token (`16GB`, `512 Go`, `1TB`, `2x8GB` = 16) and every RAM/disk keyword,
   in many languages.
2. Pair each size with an adjacent keyword: at most 12 non-digit chars between them, no other
   keyword in between, each keyword used once. The most constrained size picks first, so
   "16GB RAM 256GB SSD" and "RAM 16GB SSD 256GB" both come out right.
3. `8/256`-style pairs and loose sizes only fill RAM when **no** size sits next to a RAM
   keyword. Otherwise "upgradable 16GB/64GB" or "max 8GB/32GB" would count as installed specs.
4. Storage fallback: an unassigned size ≥120 GB or in TB.

Missing parts: `_MISSING` matches "kein/ohne/without/no" followed by a list of parts, so
"Kein Ram, Festplatte und Netzteil" sets both `barebone` and `no_psu`. The user's desktops and
mini-pc searches reject both; servers only penalise barebones (often sold without disks).

Before any of that, `parse_specs` cleans the text:
- `_SURCHARGE_LINE` drops option lines ("➕64GB DDR4 RAM +439,00€", "gegen Aufpreis"); "(ohne
  Aufpreis)" marks the base configuration and stays.
- `_UPGRADE_LIMIT` drops "max. 64GB", "upgradable to 32GB", "bis zu", "erweiterbar auf", ... to the
  end of the clause, so limits never count as installed.
- `_VARIANTS` collapses dealer configuration lists to the base (smallest) option: "8/16/32GB",
  "256 / 512 / 1000GB" (3+ values, rising, max ≤ 8× min), tight ranges "8-32GB", "128GB–1TB" (any dash)
  and "16 GB oder 32 GB".
  Two values ("8/256", "4/64") stay a RAM/storage pair; " - " with spaces is a separator.
When several sizes still sit next to RAM keywords, the largest wins.

`cpu_only` flags parts rather than machines: boards/controllers (`PART`) unless the title names a
machine noun or model line; processors (socket, sSpec code, "Prozessor" first, or a title that is
only a CPU model) unless it names a machine, model line, maker or RAM/storage size. Makers alone
don't count for boards ("Supermicro scheda madre"). Cases: `test_loose_cpu`.

Servers: `cpu_db._server_cpu` runs before the Core/Ryzen patterns (Xeon E3/E5 with version,
E-2xxx, W-2xxx, Scalable metal names, D, X56xx, EPYC; bare "Xeon 10 Core" is estimated by cores).
`cpu_count` → `Specs.cpus` = 2 for "2x Xeon"/"Dual CPU" (not "2x8GB"). Form factor `server`
(rack, 1U/2U, PowerEdge, ProLiant, Primergy, Supermicro, ...) is checked first and adds
`extra_watts` idle draw. Plain "server" doesn't count: "Mini PC Server" is a home server.

GPUs: `gpu_db.find_gpus` only returns cards in its table (so "Primergy RX 100" and "Vega 11"
iGPUs don't count). The title's card wins over ones in the description. A size right after a card
(≤12 GB, "GTX 1060 6GB") or followed by VRAM/GDDR is dropped before RAM/storage parsing. Points
come from `weights.gpu` (default 0); the card's idle watts are always added to the energy cost.
A card alone ("Grafikkarte ...", or a card with no CPU or machine word) is `cpu_only`.
`specs.payment_reject(listing)` runs for `reject: offsite`, first in every scorer but `rules`. PayPal F&F
(`FRIENDS_FAMILY`) without anything protected (`SAFE_PAYMENT`, "Direkt kaufen" in `extra`) gives
`reject="paypal f&f"` on Vinted and Kleinanzeigen; negations don't count ("kein F&F", "kein Käuferschutz").
On Vinted any `OFFSITE` wording also rejects unless buying through Vinted is on offer; eBay is exempt.
Cases: `test_payment_reject`. `pickup_only` (reject word `pickup`, not on eBay) reads the text only: Kleinanzeigen's
"Versand möglich" badge is ticked by sellers who still write "nur Abholung". "Abholung oder Versand" stays.

Vinted's text search is fuzzy and ignores the text almost completely with a category filter, so
the user's `desktops` search is the whole category 3581 (newest first) and `servers` uses
`params: {order: relevance}`. Category ids are in the catalog page payload (`catalogIds`).

Drives (`drives.py`): sizes need TB/To/GB/Go (no bare "T": "DMA Kingdom 75T"); GB below 100 is
ignored ("6 GB/s", "8GB RAM"); several sizes without a total relation = `mixed`, rejected. NAS
(`nas.py`): Synology only with its name or a suffix ("DS437" is a Shuttle PC); "getestet mit 2x 8TB"
means no drives included. Cases: `tests/test_drives.py`, `tests/test_nas.py`.

RAM listings (`memory.py`) are parsed from the title for the size (descriptions mention upgrade
limits and other machines); generation and module type fall back to the description, and a
`"... unknown"` reject makes the runner fetch it. Only when the title has no size at all and is about RAM
(`RAMISH`), the description's size counts, and only a kit, a total or one single size after `_UPGRADE_LIMIT`.
`PARTS` decodes makers' part numbers (Corsair, G.Skill, Kingston, Crucial, Ballistix, Samsung, SK hynix,
Micron); a part's module type beats words, its size fills a missing one and its stick count a title
without kit info ("32GB ... F4-3200C16Q-32GTZ" = 4x8). `registered` (RDIMM/LRDIMM, `[1248]Rx4`, JEDEC
"-R", "server" without UDIMM) is its own reject; `ecc` covers it plus ECC UDIMMs and any "server"
listing. The user's dimm-ram search rejects both: the sticks go into a desktop PC, no server RAM (2026-12-06). Ambiguous sizes take the smaller reading: only a
leading "2x Samsung 8GB" multiplies, "Lot de 2 / 2 barrettes / Paar" + one size = that size in total,
two sizes without a kit = the smaller, "200€ für 4 Stück" = the listing is one stick. Cases:
`tests/test_memory.py`.

When you change the parser, add the listing text as a case to `test_ram_and_storage` in
`tests/test_specs.py`. That table is the regression suite. CPU scores in `cpu_db.py` are
deliberately rough (rankings, not benchmarks). Users correct them with `cpu_overrides`.

## Schedule

Per search `interval_minutes` (else the global one) and global `quiet_hours` ([start, end] local
time, may wrap midnight). `runs` table keeps each search's last start; `Runner.run_due` runs what's
due, `run_forever` sleeps until the next search is due or quiet hours end. `once --if-due` (systemd
timer every 10 min) allows up to 5 min slack so a 20-min search doesn't slip to 30. The user's
quiet hours are 1–7. `enabled: false` pauses a search
(`Runner.active`); `once <name>` still runs it. As of 2026-11-01 only `mini-pc` (20 min) is enabled. Paused:
`desktops`, `servers`, `sodimm-ram`, `dimm-ram`, `hdd`, `nas`. All seven run on Vinted, Kleinanzeigen and eBay.

## Runner behaviour worth keeping

- A listing that fails to score is still stored, as rejected (`reject="scoring error"`), so
  its fetched description stays cached. If **every** listing fails, `run_search` raises and
  `run_once` logs "search crashed" with the real error.
- A listing whose fetched description matches `exclude` is stored with `reject="excluded"`
  for the same reason.
- **Paging:** the catalog renders 96 items per page. Each query is fetched `pages` deep (default
  5) once, recorded in the `crawled` table; after that `client.search(until=...)` stops at the
  first page that is mostly listings already stored. Listings dropped by the search filters are
  stored too (`reject="excluded"`), so they count as known and a looser filter later picks them up.
- Notifications: an item is notified once, and again only when its price drops below the
  last notified price. `notify.top` caps alerts per search per run.
- **Rescoring:** every run (and `top`, `podium` and the web UI Deals tab) scores the stored listings
  from the last `podium_hours` again with the current config and filters, so stale scores from
  older configs or parser bugs never rank. Rows store `total_price`, `brand` and `condition` so the
  rebuilt `Listing` matches a fresh one. Older rows lack `total_price`, so the buyer fee is estimated.
- **Podium mode** (`notify.podium: N`, the user runs it with 5): replaces per-deal alerts. After
  scoring, the best N (`min_value` doesn't apply, by the user's decision 2026-11-29: the podium always fills) are compared with the last podium saved in the `podium`
  table, and a `Podium` is sent via `Notifier.send_podium` only when the ids/order differ, a member
  got dearer (always: sellers on Kleinanzeigen often fix the price minutes after posting), or (with
  `price_drop`) a member got cheaper. Members missing from this run's results (or known only from a
  snippet or without a description, which may say "nur F&F") are checked with `client.item_page`. On Vinted a sold/reserved listing has **no JSON-LD
  at all**, but the RSC payload carries a `buyer_item_status` block (`"title":"Verkauft"`) and
  `"can_buy":false`; an available one has `"can_buy":true` (checked 2026-10-25). A 404 means
  deleted. `ItemPage.price` (Vinted JSON-LD `offers.price`, Kleinanzeigen `#viewad-price`) updates
  the stored price; `Store.set_price` scales `total_price` with it. Sold ones get `gone` set and
  are skipped until they show up in results again; pages that can't be classified are kept and logged as a warning. Listings of a site that failed
  in this run aren't checked and keep their places; the other sites' listings are ranked as usual.
  A notifier returning False (`send_podium`) restores the last delivered ranking, so the next run sends the alert again;
  with several notifiers the others get it twice. Per-deal alerts (`send`) aren't resent.

## Outages (`Runner.fetch`, `report_health`, `client.Breaker`)

What happened on 2026-11-10: Vinted returned nothing in all 28 runs from 10:54 to 19:59 while Kleinanzeigen and
eBay delivered every time. Mullvad had reconnected to another relay at 10:47 and was switched again at 20:21; the
next run had Vinted results. The process was never dead. The user saw nothing for nine hours because a blocked
site made `update_podium` return None for the whole search, and nothing was logged to a file. (Found from
`items.last_seen` per site and `journalctl | grep -i mullvad`; all five fingerprints worked on the new relay.)
Other holes: 2026-11-07/08 the machine was suspended; 2026-10-31 was probably the stale session.

Since then:
- `fetch` catches any exception from `client.search` per site: that site's remaining queries are skipped
  (`Runner._blocked[search]`), the other sites go on. `_down(search, url)` keeps description fetches and podium
  checks away from it. Known cost: a site failing midway can put a listing on the podium before its description
  was read; the next clean run reads it.
- `health` table: `report_health` (end of `run_searches`) counts failed runs in a row per site and per
  `search <name>` (crash). At `alert_after_failures` (default 2, 0 = off) `Notifier.send_text` sends one "⚠️ ...
  has failed N runs in a row", repeated only if no notifier delivered it, and one "✅ ... works again" once the
  site returns items. A site that answers with zero items is neither failed nor recovered.
- Notifier exceptions are caught (`_deliver`). `run_forever` catches a failing `_tick` and retries after a minute.
  `_sleep` sleeps in 60 s steps against the wall clock: one long `time.sleep` doesn't count suspend time.
- `cli._log_to_file`: rotating `log_file` (5 MB × 4), `run` logs its start, open failure streaks and why it stopped.
- **Relay changes** (`vpn.py`, `client.mullvad_changes_per_hour`, default 0 = off, 4 in the user's config):
  `VintedClient._get` marks 403/429/challenge and a blocked homepage as `_Retryable(refused=True)` (`_is_refused`;
  a plain 503, 5xx and network errors are not). The first refusal rotates the fingerprint and backs off as before;
  refusals on attempts 2 to `max_retries - 1` call `vpn.change_relay`, and when that worked the next attempt
  follows without backoff. `search` also tries one change when page 1 has no item data after the fresh-session
  retry. `change_relay` runs `mullvad status` (must start with "Connected": a VPN that is off stays off), then
  `mullvad reconnect --wait` (twice if the random pick is the same relay; still the same = a pinned relay,
  logged, False), and keeps the timestamps of the last hour for the limit. That limit is per process, so a
  `once --if-due` timer counts from zero each run. `vpn.generation` goes up with every change; every client
  (eBay too) compares it before a request and drops a session opened under an older one, because the change
  kills all connections and cookies belong to the old address. Never with `proxies`, never from the eBay
  client. Kleinanzeigen, Mydealz and Shopify inherit `_get`, so their refusals change the relay too.
  Checked live 2026-11-10: the change takes 0.4 s; the first relay it drew (de-fra-wg-406) was itself refused by
  Vinted (403 challenge on the homepage, every fingerprint), and a search with the setting on moved on to
  de-ber-wg-004 and returned 93 items after 18 s. `tests/test_vpn.py` fakes the `mullvad` command.
- Not done: a watchdog for a process that hangs inside a request (curl_cffi has `timeout`), or one that was
  killed. `data/scraper.log` ending without "stopped" is the sign of that.

## Discord Ignore buttons (`discord_bot.py`)

`type: discord` with `bot_token` + `channel_id` posts through the bot API with buttons; `webhook_url`
stays button-free. `run` starts `IgnoreListener`, a gateway connection on curl_cffi's WebSocket
(no new dependency): `read()` polls frames itself so one thread can also send heartbeats. A press is
answered first (type 7, button becomes Undo, 3 s limit) and saved to the `ignored` table afterwards by
a second thread with a long SQLite timeout, because a scrape holds the write lock for minutes.
`ignored` is per listing id, across searches; `Store.rows` and `Store.top` leave those rows out.
The WebSocket transport was checked live (hello from the gateway) without a token.

## Web UI security (`webui.py`)

It shows and writes a file that can contain tokens, so:
- it binds to 127.0.0.1 by default (`--host 0.0.0.0` prints a warning)
- POSTs must be `application/json`, and the Host/Origin checks block cross-site requests and
  DNS rebinding
- configs are validated (`load_config` plus building every scorer and notifier) before saving
- the previous file is kept as `config.yaml.bak`

Saving rewrites the YAML through `yaml.safe_dump`, which drops comments. That's expected.

## Conventions

- Python ≥3.10. Runtime dependencies: `curl_cffi` and `PyYAML` only. Keep it that way; the web
  UI is deliberately stdlib + vanilla JS.
- Match the existing style: small dataclasses, comments only where the *why* isn't obvious,
  every tunable exposed in `config.example.yaml` and the web UI.
- Tests must stay offline (fake clients and fixtures in `tests/`).
