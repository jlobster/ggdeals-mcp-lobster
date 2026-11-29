# ggdeals-mcp-lobster: bargain-hunting MCP server — design

Date: 2026-11-22. Status: **approved by the user 2026-11-22; amended spec, including the post-approval calls and live verification results, approved 2026-11-28**. The 2026-11-28 amendments added game input forms, bundle date handling, exact ID lists, owned games from Playnite and Steam's own price; added "Roadmap" (MCP Skills, deferred until the extension leaves beta, and Steam-native ownership); and re-checked every version and live endpoint (see "Versions checked").

## Intent

This is an MCP server that helps people decide **whether and where to buy a PC game cheaply**. It works from the official GG.deals API, plus Steam's public store data for discovery and ratings. The server is published for anyone to use (`uvx ggdeals-mcp-lobster`) on Windows, macOS and Linux. The typical session starts from a game the user knows, or suspects, is at a historical low, and asks: is it really, is a bundle or another edition cheaper, and what similar games are at their lows right now?

## Goals

- Answer buying questions reliably. The server does the fetching, arithmetic and quota planning; the model does not.
- Use as little of the GG.deals quota as possible (100 records/min, 1000/hour) through deduplication, a disk cache and batch sizing.
- Keep the user's API key secret and out of chat, config, logs and tool output.

## Non-goals

- Wishlist filtering, and owned-game data from GG.deals. The GG.deals wishlist and collection have no API, and the user rejected manual list upkeep and scraping. Owned games come from Playnite instead (see "Owned games"); reading them straight from Steam is on the Roadmap.
- Any purchase not redeemable in the US. Every GG.deals request uses `region=us` (USD) and there is no region option. Requirement (user): a key must be redeemable in the US, meaning its region is US, North America or Global.
- Non-Steam platforms. The API is keyed on Steam IDs and GG.deals slugs and has no platform field. This is GG.deals' limitation, documented in the README.
- Per-store prices, price-history graphs, alerts and watch lists. The first two need the Premium API, whose schema isn't public. Alerts can't be pushed from an MCP server. A watch list was deferred.

## Anti-goals (a failure even if it works)

- The API key appears anywhere a model, log or transcript can see it. This includes the `next`/`previous` URLs from `bundles/active/`, which embed the key.
- A single tool call silently burns a large share of the hourly quota.
- Prices are parsed as floats, or a `null` price is presented as free.
- Steam data stands in for GG.deals prices. Steam provides discovery and ratings only. Every price verdict comes from GG.deals.

## Constraints

- **GG.deals API:** the API reference is in `api-docs/` (`api-docs/openapi.yaml`, `api-docs/*.md`). It is lookup-only: there is no search and no deals listing.
- **Steam store services:** these are undocumented, keyless and best-effort. Verified live on 2026-11-22 and re-verified on 2026-11-28 (same fields, and `appreviews` still returns 302):
  - `store.steampowered.com/api/storesearch/?term=&cc=US&l=english` does title search. Items carry `id`, `name`, `type`, `price` (in cents), `platforms` and `metascore`.
  - `api.steampowered.com/IStoreBrowseService/GetItems/v1/?input_json=…` returns batched item details. With `include_reviews`, `include_tag_count`, `include_platforms` and `include_all_purchase_options` it gives `reviews.summary_filtered.{review_count, percent_positive, review_score_label}`, `tagids`, and `purchase_options[]` with `packageid` or `bundleid` plus Steam's price.
  - `api.steampowered.com/IStoreQueryService/Query/v1/?input_json=…` gives a discovery list. The filters `price_filters.only_discounted`, `type_filters.include_games`, `released_only` and `tagids_must_match` work without a key.
  - `appdetails` gives the `dlc` list and the `metacritic.score`.
  - `store.steampowered.com/appreviews/<id>?json=1` **now redirects (302)**. Do not use it; use GetItems for reviews instead.
- **Key storage (user decision: keyring first, `.env` fallback).** The server stops at the first source that has a key:
  1. The OS keyring via `keyring` (service `ggdeals-mcp-lobster`, username `api_key`).
  2. The `GGDEALS_API_KEY` environment variable, which is how MCP client `env` blocks, CI and containers supply it.
  3. A `.env` file in the per-user config folder (`platformdirs.user_config_dir("ggdeals-mcp-lobster")`).
  4. A `.env` file in the server's working directory, for local clones.

  `.env` files are read with `python-dotenv` **without** modifying `os.environ`, and only `GGDEALS_API_KEY`, `PLAYNITE_BRIDGE_URL` and `PLAYNITE_BRIDGE_TOKEN` are used. If a keyring backend is missing or errors (headless Linux), the server moves on to the next source; it never fails. `status` reports which source supplied the key, never its value. With no key at all, tools fail with setup instructions. The repo ships `.env.example`, and `.gitignore` excludes `.env` and `.env.*` (except the example).
- **Playnite Bridge (optional, opt-in).** The owned-games source is a local Playnite install running the Playnite Bridge add-on, which serves a REST API (no MCP endpoint) with a bearer token. Configuration follows the API key's lookup order: the token in the keyring (service `ggdeals-mcp-lobster`, username `playnite_token`), then `PLAYNITE_BRIDGE_TOKEN`, then the two `.env` files; the URL comes from `PLAYNITE_BRIDGE_URL` in the environment or the per-user config `.env` only, never from a `.env` in the working directory: a stdio server can be started inside an untrusted project, whose `./.env` could otherwise point the Bridge URL at another host and receive the keyring-stored token (security review, 2026-11-28). There is no default, so the feature is off unless configured. The token gets the same treatment as the API key: never logged, echoed or returned.

  **Verified against a live library on 2026-11-28** (4,619 games, 952 hidden):
  - `GET /api/games` returns `{total, offset, limit, games}`; each game has `id` (a Playnite GUID), `name`, `source` (a plain string such as `"Steam"`), `hidden` and display fields, but **no `gameId`, `pluginId` or `links`**. `limit` max is 5000; page with `offset`. On this endpoint `hidden=true` means *include* hidden games (3,667 without, 4,619 with). On `POST /api/games/query`, `hidden: true` means *only* hidden games, so the server uses `GET /api/games`.
  - `GET /api/games/{id}` adds `gameId`, `pluginId` and `links`. About 80 ms per call sequentially, about 34 ms each at 8 in parallel.
  - `/api/eval` still fails to compile on this install, so there is no bulk shortcut.
  - A `source` of `"Steam"` comes from two plugins. **SteamLibrary** (`pluginId` `cb91dfc9-b977-43bf-8e70-55f46e410fab`): `gameId` is the Steam app ID. **HumbleKeysLibrary** (`62ac4052-e08a-4a1a-b70a-c2c0c3673bb9`): `gameId` is a Humble key name like `<title>_<bundle>_steam_<hash>`, i.e. a Humble-sold Steam key that may never have been redeemed; its Steam app ID is only in a `store.steampowered.com/app/<id>` link, when present.
  - `"Steam Family Sharing"` (SteamLibrary plugin) and `"Steam Family Group"` (a separate plugin) carry real Steam app IDs for games shared by family members, not owned.
  - Month-named sources (`"April 2024"`, ...) belong to the HumbleChoiceUnselected plugin: Humble Choice games *not* claimed. They are never ownership.
  - Store links can be stale (one SteamLibrary entry's link pointed at a different app than its `gameId`), so `gameId` wins for SteamLibrary entries.
  - Cost: details are needed only for entries whose source is `Steam`, `Steam Family Sharing` or `Steam Family Group` (about 3,150 here), so a first full read takes about two minutes. Details are cached per Playnite GUID with no TTL; later reads list the library (one page) and fetch details only for GUIDs not seen before. A GUID whose `source` changed is re-fetched; a GUID gone from the list is dropped.
- **Key region (verified 2026-11-28).** The standard API returns one lowest keyshop price per item and no per-offer region field, so the server cannot inspect a key's region lock itself. It relies on `region=us` returning only offers usable in the US, as the GG.deals website does when the US region is selected. Verified live: for Cyberpunk 2077, ELDEN RING and Red Dead Redemption 2, `currentKeyshops` with `region=us` ($15.35, $51.50, $12.10) matched the cheapest keyshop offer on the logged-in website with the US region selected, and `region=eu` gave materially different offers (ELDEN RING €32.98 vs $51.50), so the filter is applied server-side. The README states the reliance plainly: keyshop prices are what GG.deals shows for the US region.
- **Distribution:** Python ≥ 3.11, published to PyPI as `ggdeals-mcp-lobster` (repository and package name, user's choice; unclaimed on PyPI as of 2026-11-28). The import package is `ggdeals_mcp_lobster`, with a stdio transport.
- **Install paths (user decision: uv preferred, plain Python supported).** The package exposes a console script `ggdeals-mcp-lobster` and `python -m ggdeals_mcp_lobster`, so both paths start the same server:
  - **Preferred:** `uvx ggdeals-mcp-lobster`, with the key set via `uvx keyring set ggdeals-mcp-lobster api_key`.
  - **Alternative:** `pipx install ggdeals-mcp-lobster`, or `pip install ggdeals-mcp-lobster` into a virtual environment. The MCP client then runs the `ggdeals-mcp-lobster` command, or the venv's `python -m ggdeals_mcp_lobster`. The key is set with `keyring set ggdeals-mcp-lobster api_key` (the `keyring` CLI is installed as a dependency).

  Development is documented with `uv` (`uv sync`, `uv run pytest`), with a plain `pip install -e .[dev]` equivalent. CI tests both the uv path and a plain pip install.

## Approaches considered

| Approach | Trade-off | Outcome |
|---|---|---|
| A. Thin tools, one per endpoint | Simple, but the model has to chain calls, do the arithmetic and police the quota | Rejected |
| B. Workflow tools only | Reliable and quota-safe, but questions nobody anticipated go unanswered | Rejected |
| **C. Workflow tools + a few raw lookups on one shared client** | Reliable workflows, with an escape hatch for everything else | **Chosen** (proposed by the assistant; the user moved on without objecting) |

## Decided by the user

- Python; key lookup is keyring first, then a `.env` fallback (with `.env` git-ignored and an `.env.example` provided); PyPI with `uvx`.
- Core workflows: find by name; deal verdict; bundle check; edition/DLC value; ratings; similar games at their lows.
- Second batch: bundle evaluator; bundles ending soon; price-check a list; "is this a good price?"; status. Region comparison was dropped.
- US-redeemable only (US, North America or Global keys) and Steam only, with both limitations stated in the README alongside the user documentation.
- A disk cache.
- 2026-11-28 additions: Steam store URLs, sub IDs and Steam bundle IDs as input; "upcoming" bundles and a cross-check for bundles with no end date; exact matching for app-ID lists from other deal servers; owned games from Playnite (Steam ownership directly from Steam goes on the Roadmap); Steam's own price and discount in verdicts. Player counts were dropped. MCP Skills deferred until the extension leaves beta.

## Design

### Architecture

```
server.py        MCPServer app; tool definitions only (thin)
workflows/       one module per workflow; pure orchestration + arithmetic
ggdeals.py       GG.deals client: key redaction, dedupe, batching, quota, cache
steam.py         Steam store client: search, GetItems, Query, appdetails; cache
gameref.py       game input parsing: app ID, Steam store URL, sub/bundle ID, slug, GG.deals URL, title
owned.py         optional Playnite Bridge client: owned list, cached; token redaction
cache.py         SQLite cache in the platformdirs user cache dir
quota.py         quota ledger (persisted in the same SQLite file)
models.py        typed results (pydantic); Decimal for all money
credentials.py   key lookup: keyring → env var → user-config .env → ./.env (not `secrets.py`, which would shadow the stdlib module)
```

The assistant's calls on dependencies: the official `mcp` Python SDK, `httpx2`, `keyring`, `python-dotenv`, `platformdirs` and `pydantic`. For tests: `pytest` (async tests through the `anyio` plugin that ships with `anyio`, already a dependency of `mcp`), `httpx2.MockTransport` for HTTP fixtures, and `ruff`. `mcp` 2.x replaced `httpx` with `httpx2` (Pydantic's maintained fork of `httpx`), so the server uses `httpx2` too: one HTTP stack, no extra install. `respx` mocks only `httpx`, so it is not used. In `mcp` 2.x the bundled `FastMCP` class is renamed **`MCPServer`** (`from mcp.server.mcpserver import MCPServer, Context`; `mcp.server.fastmcp` no longer exists), so code and examples written for `mcp` 1.x do not apply. Staying on `mcp` fits the Roadmap: the Skills extension is merged into it and waiting for a release.

**Versions checked (2026-11-28).** Floors are set to the current release line; dependencies are bounded below the next major version.

| Package | Current | Constraint |
|---|---|---|
| `mcp` | 2.3.0 (2026-10-02; speaks base revision `2026-07-28` and the older handshake revisions) | `>=2.3,<3` |
| `httpx2` | 2.16.2 (`mcp` 2.3.0 requires `>=2.10`) | `>=2.16,<3` |
| `keyring` | 25.7.0 | `>=25.7,<26` |
| `python-dotenv` | 1.2.4 | `>=1.2,<2` |
| `platformdirs` | 4.14.9 (needs Python ≥ 3.11) | `>=4.14,<5` |
| `pydantic` | 2.14.4 | `>=2.14,<3` |
| `pytest` / `ruff` (dev) | 9.2.0 / 0.17.6 | dev group, lock file pins exact versions |

Python: 3.10 reached end of life on 2026-10-01, and 3.15 was released on 2026-10-09. The floor stays at 3.11 (supported until 2027-10). A smoke test on 2026-11-28 installed these constraints and exercised `MCPServer`, `mcp.client.Client(server)`, `ToolAnnotations` and `httpx2.MockTransport` on both 3.11.18 and 3.15.2.

**`httpx2` logs request URLs.** At INFO level the `httpx2` logger writes `HTTP Request: GET <full URL>`, which includes `key=`. The server sets the `httpx2` logger to WARNING and adds the redaction filter to it, so the key never reaches a log.

### Shared client rules (GG.deals)

- **Redaction.** Every URL is redacted (`key=***`) before it reaches a log, an exception message or a tool result. Pagination URLs are stored internally and never returned. Pagination is consumed inside the client (only the cursor and offset are kept, behind an opaque internal token); no tool returns a page token.
- **Batching and dedupe.** Duplicates are removed and IDs or slugs already in the cache are served from it. The rest go out in batches of at most 100.
- **Quota (the assistant's call).** The docs don't say which window the headers describe, so track **both windows locally**. A SQLite ledger records records spent with timestamps across processes, and gives the remaining count for the rolling minute (100) and hour (1000). Plan against the smaller of: the local minute remaining, the local hour remaining, and the last `x-ratelimit-remaining` seen. Store `x-ratelimit-reset` raw; it is a Unix timestamp in seconds at the top of the next minute (verified 2026-11-28: `limit 100`, reset 54 s ahead), so the headers describe the per-minute window. Unconfirmed: in one live run, a `bundles/active/` call made right after two price calls reported `remaining 99` while the price calls had brought it to 94 under the same reset time, so bundle pages may be counted separately. Until confirmed, the ledger keeps counting both against one budget (the safe side). Before a request, if the needed records exceed the last known remaining, split the request or return a partial result marked `quota_limited` with the reset time. Never send a request that would return a whole-batch 429.
- **429 handling.** Record the reset time and return a structured error. No automatic retry loops.
- **Results metadata.** Every tool result includes `records_spent`, `records_from_cache`, `quota_remaining` (last known) and `region`.

### Cache (disk)

There is one SQLite file under `platformdirs.user_cache_dir("ggdeals-mcp-lobster")`. It is keyed by `(source, endpoint, region, id)` and stores the raw JSON item plus `fetched_at`. TTLs are the assistant's call:

| Data | TTL |
|---|---|
| GG.deals prices | 1 h |
| GG.deals bundles by ID or slug | 6 h |
| `bundles/active/` | 30 min |
| Steam details | 24 h |
| Steam search and discovery queries | 1 h |
| Playnite owned list | 12 h for the library listing (refreshable with `refresh_owned`); per-game details have no TTL, keyed by Playnite GUID and `source` |

The cache is safe for concurrent processes (WAL mode). A failure to read or write the cache degrades to no cache; it never fails the tool.

### Definitions

- **At low:** current price ≤ historical low (same channel: retail with retail, keyshop with keyshop).
- **Near low:** current price ≤ historical × (1 + `near_pct`). The default `near_pct` is 10%, and the user can override it per call.
- **Best price:** the lower of `currentRetail` and `currentKeyshops`, labelled with its channel. Keyshop results carry a short caveat that keys are grey-market resellers.
- **Channels: present both, the user decides (user decision).** Every result shows retail and keyshop side by side, each with its own current price, low, % above low and verdict. Nothing is hidden or merged. Tools that filter or sort (`similar_deals`, `price_check_list`, `bundle_check`'s standalone comparison) take `channel: "retail" | "keyshop" | "either"`, defaulting to `"either"`. The filter keeps a game if the chosen channel(s) is at or near its low, and the sort uses the best qualifying channel. Each result names which channel qualified, so a keyshop-only deal is always visible as one.
- **Active bundle:** `dateFrom` ≤ now, and `dateTo` is null or later than now. Both dates are parsed as UTC (`YYYY-MM-DD HH:MM:SS`, no zone marker), never as local time.
- **Upcoming bundle:** `dateFrom` > now. Listed separately as `upcoming`, never mixed into active results.
- **Unconfirmed end (user decision).** A bundle with `dateTo: null` may have ended without a recorded date. `bundle_check` confirms it by title against `bundles/active/` (cached 30 min; one record per page, fetched only when such a bundle appears). Found: `active`. Not found: `possibly_ended`, still shown. If the cross-check can't run (quota, error): `end_unknown`.
- **Owned (user decision: Playnite is the source).** Classification, from the verified data above:
  - `owned_on_steam`: a SteamLibrary entry with source `Steam`, matched by app ID (or, for callers with no app ID, by normalized title).
  - `family_shared`: a `Steam Family Sharing` or `Steam Family Group` entry, matched the same way. Flagged, never excluded.
  - `owned_elsewhere: "<source>"`: any other store source (Epic, GOG, Humble, Amazon, ...), matched by normalized title (Unicode NFKC, ™/®/© dropped, curly quotes straightened, case-folded, whitespace collapsed; edition suffixes are not stripped, so near-misses are not claimed). A HumbleKeysLibrary Steam key reports as `owned_elsewhere: "Humble (Steam key, may be unredeemed)"`, matched by its Steam link's app ID when it has one, otherwise by title.
  - Ignored: HumbleChoiceUnselected (month-named) sources. Every owned flag reads "per Playnite", because a Playnite entry can outlive the license (giveaways claimed on another account, revoked keys). `exclude_owned` removes only `owned_on_steam` games; `owned_elsewhere` games stay in results, flagged.
- **Games in a tier (the assistant's call).** The docs don't say whether a tier's `games` lists everything in the tier or only what it adds. For standard bundles, use the **union of the games in this tier and every cheaper tier**. That is correct under either reading: if each tier lists everything, the union equals the tier's own list. For "build your own" bundles (`gamesCount` not null), tiers are alternatives, so use the tier's own list with `gamesCount`. Checked against live `bundles/active/` on 2026-11-28: of 11 multi-tier standard bundles, 10 listed every game in each tier and 1 listed only what each tier adds, so the union rule is needed and correct; 15 of 30 bundles were build-your-own and 3 had `dateTo: null`.
- **Bundle per-game cost:** tier price ÷ `gamesCount` for "build your own" bundles. Otherwise tier price ÷ the number of games in the tier, as defined above.

### Tools

**Game input (user decision, 2026-11-28).** Every tool takes a game as one string, parsed by `gameref.py`:

| Input | Treated as | GG.deals endpoint |
|---|---|---|
| A bare number, or `store.steampowered.com/app/<id>/...` | Steam app ID | `by-steam-app-id` |
| `store.steampowered.com/sub/<id>/...`, or `sub:<id>` | Steam sub (package) ID | `by-steam-sub-id` |
| `store.steampowered.com/bundle/<id>/...`, or `bundle:<id>` | Steam bundle ID | `by-steam-bundle-id` |
| `gg.deals/game/<slug>/`, or `slug:<slug>` (the API defines slugs only for `/game/` pages; a `/pack/` URL is read as a title) | GG.deals slug | `by-slug` |
| Anything else | Title, resolved with Steam search: the first exact case-insensitive name match, otherwise the first `type == app` result | `by-steam-app-id` |

URL parsing accepts `http`/`https`, an optional `www.`, locale or query suffixes, and a trailing title segment. Every result echoes how the input was read, so the user can correct a wrong title match. Sub and bundle inputs are priced and bundle-checked directly; tools that need one app (`similar_deals`, ratings) say so when given a sub or bundle.

**ID lists from other deal servers (user decision).** `price_check_list` takes a mixed list of the inputs above. When another server's results carry Steam app IDs, the agent passes the IDs, not titles, so matches are exact and no Steam search runs. Titles still work, and each title match is echoed with a `matched_by: "title"` flag.

**Slug input (the assistant's call).** Prices by slug return no Steam app ID. Steam-backed data (ratings, tags, editions) is attached only when a Steam search on the returned title gives an **exact, case-insensitive name match**. Otherwise those fields are `null` with `rating_unavailable: "no confirmed Steam match for slug"`. A wrong-game rating is worse than none. `edition_value` and `similar_deals` need a confirmed app ID and return `NOT_FOUND` with that reason when there isn't one. Region is fixed to `us`.

| Tool | What it returns | GG.deals records |
|---|---|---|
| `find_game(title, limit=10)` | Steam matches: app ID, name, Steam price, Metacritic, platforms | 0 |
| `deal_verdict(game, near_pct)` | Current vs low for retail and keyshop, % above low, verdict (`at_low`/`near_low`/`above`), best price, GG.deals URL, Steam review summary and Metacritic; Steam's own price and discount % (from the GetItems call already made, labelled as Steam's price, never used for the verdict); owned flags when Playnite is configured | 1 |
| `bundle_check(game)` | Active bundles containing the game (with the unconfirmed-end status above), the cheapest tier that includes it, that tier vs the standalone best price, and upcoming bundles; bundle history (count, last seen, cheapest tier ever). With Playnite, each tier also reports how many of its games are already owned | 1–2, plus one per `bundles/active/` page when a cross-check runs |
| `edition_value(game)` | Every Steam purchase option (package and bundle IDs from GetItems) and its contents (GetItems on those IDs with `include_included_items`, which returns `included_appids`; verified 2026-11-22, same service, no new endpoint). Each option and each contained app is priced on GG.deals. Flags any option whose best price is below the sum of its contents' best prices; contents GG.deals doesn't know are listed as unpriced, never counted as free | one per option/DLC, capped by `max_records` (default 30) |
| `similar_deals(game, channel, near_pct, min_review_pct, min_reviews, max_price, limit, max_records=50, exclude_owned=true)` | Takes the seed game's tags (GetItems `tagids`), queries Steam for discounted released games matching them, and prices up to `max_records` candidates on GG.deals. Returns those at or near their low that pass the rating and price filters, sorted by % above low and then rating | ≤ `max_records` |
| `evaluate_bundle(bundle)` | For an active bundle (chosen by title: exact match first, then a unique substring match; several matches list the candidates. The page-token option was dropped on 2026-11-28 because no tool returns tokens): per tier, the sum of the current best prices of its games (games priced by slug from their GG.deals URLs) vs the tier price, as a discount %. With Playnite, a second figure counts only the games not owned on Steam | one per unique game, capped by `max_records` (default 60) |
| `bundles_ending_soon(days=7, max_tier_price)` | Active bundles ending within N days, with the cheapest tier, game count and end time | one per page |
| `price_check_list(games[], channel, exclude_owned=false)` | Each game's verdict for both channels, sorted by % above low in the chosen channel(s), plus the total of the best prices; owned games flagged, or removed with `exclude_owned` | one per game |
| `is_good_price(game, price, channel)` | The given price compared with the historical low for that channel | 1 |
| `status()` | Key configured (yes/no) and its source, last known quota and reset time, cache location and size; Playnite configured (yes/no), reachable, owned-list size and age | 0 |
| `refresh_owned()` | Re-reads the owned list from Playnite now, bypassing the 12 h cache | 0 |
| `lookup_prices(ids or slugs, id_type)` | Raw GG.deals prices (escape hatch) | one per item |
| `lookup_bundles(ids or slugs, id_type)` | Raw GG.deals bundles (escape hatch) | one per item |

Ratings are not a separate tool. They appear in the verdict and discovery results, and filter `similar_deals`.

### Errors

Errors are structured as `{code, message}` with these codes: `MISSING_API_KEY`, `AUTH_ERROR`, `RATE_LIMITED` (with a reset time), `QUOTA_INSUFFICIENT`, `NOT_FOUND`, `UPSTREAM_ERROR`, `STEAM_UNAVAILABLE` and `INVALID_INPUT` (a bad argument rejected at the tool boundary, e.g. a negative price or an empty bundle title; added 2026-11-28 during the build). When Steam fails, GG.deals-only parts still return, with the Steam fields marked unavailable.

**Owned games.** Playnite is optional and never fails a tool. Not configured: owned fields are absent and `exclude_owned` is ignored with a note (`owned_unavailable: "Playnite not configured"`). Configured but unreachable, or a bad token: the last cached list is used if it is under 7 days old (results say how old); otherwise owned fields are `null` with the reason. **First read.** Because the first read takes about two minutes, it runs in a background thread started when the server starts (if Playnite is configured). Until it finishes, owned fields carry `owned_unavailable: "owned list still loading (n of m)"` and tools never wait for it; `status` shows progress, and `refresh_owned` starts a read if none is running and returns immediately. The Bridge URL is shown in messages without its token; the token never is.

### Steam dependency and graceful failure (user requirement)

Every Steam service is undocumented, and one of them (`appreviews`) had already broken by the time of design. Each Steam call is therefore isolated so that a break degrades a feature rather than the server.

| Feature | Steam service | If it fails |
|---|---|---|
| Title → app ID (any tool given `title`) | storesearch | The tool asks for an `appid` or GG.deals `slug` instead. Slug and ID input keep working. |
| Ratings in verdicts and lists | GetItems (reviews) + appdetails (Metacritic) | Prices still return; the rating fields are `null` with `rating_unavailable: "<reason>"` |
| `edition_value` | GetItems (purchase options) + appdetails (DLC) | Whole tool returns `STEAM_UNAVAILABLE` naming the service |
| `similar_deals` | GetItems (tags) + Query (discounted) | Whole tool returns `STEAM_UNAVAILABLE`. `min_review_pct` filtering is impossible without ratings, so the tool says so rather than ignoring the filter |
| `find_game` | storesearch | `STEAM_UNAVAILABLE` |

These tools never depend on Steam: `bundle_check` (with ID or slug), `evaluate_bundle`, `bundles_ending_soon`, `is_good_price`, `price_check_list` (with IDs or slugs), `status` and the raw lookups.

Rules:
- **Strict parsing at the boundary.** Every Steam response is validated by a pydantic model holding only the fields we use. A redirect, non-JSON body, HTTP error, timeout or failed validation becomes `SteamUnavailable(service, reason)`. It never surfaces as a crash or as silently missing data.
- **Specific messages.** The user sees the message, e.g. "Steam's review data is unavailable right now (unexpected response format); prices are unaffected." The message names the feature and service, never a raw URL.
- **Short circuit.** After a failure, the same service is skipped for 10 minutes (an in-process circuit breaker), so a broken endpoint isn't retried on every item of a batch.
- **No hidden fallbacks.** Do not quietly switch to another undocumented endpoint. A replacement is a code change, made when a contract test fails.

### User documentation (README)

The README covers:
- Install: `uvx ggdeals-mcp-lobster` (preferred), then the pipx and pip alternatives, with client config examples for each (Claude Code, Claude Desktop).
- Key setup: `keyring` first (per OS); then the environment variable and `.env` fallbacks, with the `.env` locations and a plain-text warning.
- Every tool, with example prompts.
- **Limitations:** Steam and PC only (a GG.deals API limit); US prices only, with the region-lock assumption below stated plainly; no wishlist filtering; owned-game filtering only through Playnite, and "owned per Playnite" is not proof of a license; keyshops are grey-market; Steam endpoints are undocumented and may break.
- **Optional Playnite setup:** installing the Playnite Bridge add-on, setting `PLAYNITE_BRIDGE_URL` and storing the token with `keyring set ggdeals-mcp-lobster playnite_token`; a note to bind the Bridge to localhost where possible.
- **Roadmap:** the items in this spec's "Roadmap" section, in user terms.
- **Which features depend on Steam:** the feature table from "Steam dependency and graceful failure", in user terms, including what still works when Steam is unavailable.
- Quota behaviour and where the cache lives.
- A "not affiliated with GG.deals or Valve" line.

### Testing

- Unit tests for arithmetic, verdicts, redaction and batch or quota planning.
- Client tests with `httpx2.MockTransport`. Fixtures are built from the official example responses and the Steam responses captured on 2026-11-22, with keys and identifiers sanitised.
- One opt-in live smoke test, skipped without `GGDEALS_API_KEY`.
- **Steam contract tests.** For each Steam service, a recorded fixture test checks that the parser accepts today's shape. A test also feeds it a changed shape (missing field, HTML body, 302) and asserts it returns `SteamUnavailable`, never an exception.
- **Live Steam contract check.** Steam needs no key, so these tests hit the real services and assert the parsed fields are present. They run in a scheduled weekly CI job and on demand (`pytest -m steam_live`), and are excluded from the default run. A failure there is the signal that an endpoint changed.
- **Game input parsing.** A table-driven test of `gameref.py`: every URL form (with and without `www.`, locale and query suffixes, trailing title segments), bare IDs, slugs and titles, plus malformed URLs that must fall back to a title search rather than a wrong ID.
- **Bundle dates.** Fixtures with a future `dateFrom`, a past `dateTo`, a `null` `dateTo` found and not found in `bundles/active/`, and a timestamp near midnight UTC that would flip under local-time parsing.
- **Playnite client.** `httpx2.MockTransport` fixtures for a multi-page library, a 401, a timeout and a stale cache; assertions that the token never appears in a log, exception or result, and that an unconfigured Playnite leaves every tool working.
- CI matrix: Windows, macOS and Linux on Python 3.11 (the floor) and 3.15 (the newest release).

## Roadmap

### MCP Skills (planned, after the extension leaves beta)

**Status: deferred (user decision, 2026-11-28) until the MCP Skills extension leaves beta.** Standing user requirement: every MCP server should ship skills that help an agent operate it well, using the MCP Skills extension (`io.modelcontextprotocol/skills`; github.com/modelcontextprotocol/ext-skills). Nothing here is built for the first release. When the extension is stable, re-check SDK support (on 2026-11-28 the `mcp` Python SDK had it merged but unreleased, while standalone `fastmcp` 4.2+ shipped it) and refresh this section against the stable spec before planning the work.

The extension (beta revision, as read on 2026-11-28) serves [Agent Skills](https://agentskills.io/specification) as MCP resources under `skill://`, adds `skills/list` and `skills/get` (each entry carries the verbatim frontmatter and a manifest of every file with its SHA-256 digest and size), and makes `resources/directory/read` optional. It requires base protocol revision `2026-07-28` or later. Claude Code (public beta, invoked as `/<server>:<skill>` with per-version approval) and claude.ai connectors support it; most other clients do not yet.

**Why this server benefits.** Skills are meant for workflow guidance too large for server `instructions` and for orchestration across servers. This server needs both:
- Quota discipline: each tool's record cost, checking `status` before a big job, sizing `max_records`, and preferring the cache.
- Input choice: app ID, then slug, then title, and confirming the echoed title match with the user before acting on it.
- Reading results correctly: retail and keyshop are separate channels, keyshops are grey-market, `dateTo: null` bundles may have ended, tier contents use the union rule, and the US region-lock assumption must be stated.
- Cross-server recipes, written generically (the package is public): if a price-history server is connected, join its results on Steam app ID; if an owned-library source is connected, exclude or flag owned games. No product names and nothing specific to one user's setup.

**Skill set (the assistant's call).** One skill, `bargain-hunting` (the name matches its directory and follows the Agent Skills naming rules), so a host asks for one approval, not several. `SKILL.md` carries the core rules above in a short body. Detail goes in `references/`, loaded on demand: `workflows.md` (the three starting questions: single-game verdict, bundle check, list triage), `reading-results.md` (field meanings and caveats) and `cross-server.md` (the generic joins).

**Rules.**
- **Declare** the `io.modelcontextprotocol/skills` extension and the `resources` capability. Leave `directoryRead` off unless the framework provides it for free.
- **Plain Markdown only.** No scripts and no `allowed-tools`. Hosts must approval-gate execution and ignore `allowed-tools` for MCP-served skills, so either would only add friction for every user.
- **Static content.** Entries carry a full `resources` array with digests, never `"dynamic"`. Digests are computed at startup from the installed package bytes (FastMCP 4.2's `Skill.from_package` does this; check what the chosen SDK provides), never hardcoded: a CRLF checkout on Windows changes the bytes.
- **Tool descriptions still stand alone.** Most clients won't load skills, so no tool may depend on the skill to be used safely.
- **Server `instructions`** stay at a few lines (the key is never shown, the quota is shared and counted per record, and the `skill://bargain-hunting/SKILL.md` URI). The extension allows this pointer, and a client without the extension can still read the file as an ordinary resource.
- **Tool-only clients.** Expose the skill files through `list_resources` and `read_resource` tools (FastMCP 4.2 has a `ResourcesAsTools` transform for this), so clients that never show resources to the model can still reach them.
- **Same truth in two places.** The skill and the README make the same claims (limitations, region, keyshops). A change to one is checked against the other.
- **Packaging test.** Build the wheel, install it into a clean environment, start the server, and assert that `skills/list` returns `bargain-hunting` with every file in its manifest, that each `resources/read` matches its listed `size` and digest, and that the frontmatter matches `SKILL.md`.
- **Conformance (to verify).** The MCP conformance suite (github.com/modelcontextprotocol/conformance) has Skills server scenarios. Confirm it can drive a stdio Python server before adding it to CI.
- **README.** Document the bundled skill: which clients load it, how to invoke it in Claude Code, and that tool-only clients can read it through `read_resource`.

### Owned games straight from Steam (planned; user request 2026-11-28)

Playnite is the owned-games source for the first release. Later, add a way to confirm Steam ownership with Steam itself, which is authoritative where a Playnite entry is only a cache. The likely route is the official Steam Web API's `IPlayerService/GetOwnedGames`, which needs a free Steam Web API key (issued by Valve) and the user's SteamID64. Neither has been tried. **To verify before planning:** whether it works for a private profile when the key belongs to the same account, whether it includes family-shared games, and its rate limits. The key and SteamID would use the same keyring lookup as the API key. When it lands, Steam's answer overrides Playnite's for `owned_on_steam`, and Playnite stays the source for other stores.

## Left to the builder

Internal module boundaries beyond the sketch above, pydantic model shapes, exact tool descriptions, the Steam User-Agent string (generic, no personal data) and the logging format (stderr only; stdout belongs to MCP).
