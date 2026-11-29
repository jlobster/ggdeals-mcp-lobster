# AGENTS.md

Guidance for coding agents (Codex, Claude Code and others) working in this repository. This is the single source of project instructions: `CLAUDE.md` only imports it, so edit this file, not that one.

## Project

An MCP server that exposes the official GG.deals API (game prices, historical lows, bundles) as tools. It is meant for anyone to install, on any OS.

**Status:** implemented (fourteen tools, stdio). Decided:

- Python ≥ 3.11, built on the official `mcp` SDK 2.x, where the old `FastMCP` class is now `MCPServer` (`from mcp.server.mcpserver import MCPServer`). Distributed from GitHub only (`jlobster/ggdeals-mcp-lobster`, public since 2026-11-29); not published to PyPI (user decision, 2026-11-29). Users run it with `uvx --from git+https://github.com/jlobster/ggdeals-mcp-lobster ggdeals-mcp-lobster` (preferred) or pip/pipx install of the same `git+https` URL. The package and command name stay `ggdeals-mcp-lobster`.
- Design spec: `docs/superpowers/specs/2026-11-22-bargain-hunter-design.md`, local only, because `docs/superpowers/` has been git-ignored and untracked since 2026-11-29 (approved; its "Versions checked" table holds the dependency floors).
- Owned games come from an optional Playnite Bridge (REST, bearer token in the keyring as `playnite_token`); treat that token like the API key.
- Your Steam account is optional: `STEAM_ID` (setting) enables `price_check_wishlist` (keyless, public wishlist only); a Steam Web API key (keyring entry `steam_web_api_key`, then `STEAM_WEB_API_KEY`, then the two `.env` files) adds owned games from Steam, which override Playnite for `owned_on_steam` (`owned_per`). Treat that key like the API key.
- Roadmap, not code: MCP Skills (until the extension leaves beta). See the README "Roadmap" section. The local checkout folder is still named `ggdeals-mcp`.
- API key lookup order: OS keyring (`keyring`, service `ggdeals-mcp-lobster`, entry `api_key`) → `GGDEALS_API_KEY` environment variable → `.env` in the user config folder → `./.env`. It is never a tool argument and is never echoed. `.env` files are git-ignored; `.env.example` is the template.

## Commands

Each command below was run once before being listed. Commands with `< /dev/null` are for a POSIX shell (Git Bash on Windows).

- `uv sync`: install the project and dev tools.
- `uv run pytest`: the default suite (excludes `live` and `steam_live`).
- `uv run pytest tests/test_pricing.py::test_at_low_near_low_above -v`: one test.
- `uv run pytest -m steam_live`: hits the real, keyless Steam services; weekly in CI. A failure means a Steam endpoint changed, so fix the parser.
- `uv run ruff check .` and `uv run ruff format --check .`: lint and format check.
- `uv run ggdeals-mcp-lobster < /dev/null`: start the server over stdio; it exits when stdin closes.
- `uv run pytest -m live -s`: first run with the user on 2026-11-28. Needs `GGDEALS_API_KEY` and spends about 3 quota records; run it by hand with the user, never in CI.
- `uv run pytest -m live -s -k steam_account`: the Steam owned-games and wishlist check. Needs `STEAM_ID` and `STEAM_WEB_API_KEY` in the environment (never read from the keyring); skipped without them. Optional `STEAM_FAMILY_APPIDS` (comma-separated) prints which family-shared games Steam lists as owned. User-facing explanation: README "Your Steam account", step 4.

CI (`.github/workflows/ci.yml`) runs a uv job and a pip job on Linux, Windows and macOS with Python 3.11 and 3.15.

## Architecture

`src/ggdeals_mcp_lobster/`: clients, then workflows, then `server.py`.

- **Clients:** `ggdeals.py` (GG.deals: dedupe, batching, quota, cache, redaction), `steam.py` (four undocumented Steam services, each validated strictly and isolated by a circuit breaker), `owned.py` (optional Playnite Bridge), `steam_account.py` (your Steam profile: wishlist, owned games, vanity resolution; fixed failure strings because the key rides in the URL), `ownership.py` (Steam-over-Playnite precedence behind `ctx.ownership`), with `cache.py` (SQLite), `quota.py` (ledger in the same file), `credentials.py` (key lookup) and `context.py` (shared `AppContext`).
- **Workflows** (`workflows/`): orchestration and arithmetic, returning plain dicts; `pricing.py` and `bundles_math.py` are pure.
- **`server.py`:** thin `MCPServer` tool definitions (fourteen tools), boundary validation (`INVALID_INPUT`) and error-to-result mapping. Failures are returned as `is_error` results, never raised.
- **Boundary rules:** redact the key, Playnite token and Steam Web API key everywhere (`ctx.secrets()`, `redact.py`; never log or return a URL with `key=`); reserve quota with `QuotaLedger.reserve(n)` before every request; money is `Decimal` and a `null` price stays `None`; any Steam store failure becomes `SteamUnavailable`, which degrades one feature and never crashes a tool; a Steam account failure falls back to Playnite for owned flags, and Steam's empty `{"response":{}}` is never cached or read as "owns nothing".
- **Fixtures:** `tests/fixtures/` holds GG.deals responses built from the official examples, Steam store responses captured 2026-11-22, Steam account responses (wishlist, owned games, profile XML) shaped after probes on 2026-11-29 with a made-up SteamID, and Playnite Bridge-shaped responses, all sanitised. HTTP is tested with `httpx2.MockTransport`.
- **Known limitation:** SDK-level type errors (a non-integer `limit`) come back as plain SDK text, not this server's JSON error body.

## API reference

- `api-docs/` is the GG.deals API reference for people and agents: `README.md` covers auth, regions, rate limits and errors, followed by one page per API. `api-docs/openapi.yaml` is an OpenAPI 3.1 description that passes `uvx openapi-spec-validator api-docs/openapi.yaml`.
- `docs/companions.md` is the user guide for Playnite owned-game filtering and for pairing with an IsThereAnyDeal MCP server; the README links to it instead of repeating it.
- `docs/superpowers/` (git-ignored, local only) holds design specs and implementation plans only; keep API material out of it.
- `docs-src/*.htm` holds the official pages, saved from a logged-in browser on 2026-11-22. They are git-ignored because they contain a session CSRF token. gg.deals returns HTTP 403 to automated fetches, so ask the user to re-save the pages when the docs change, then update `api-docs/` and the spec. To read one as text: `pup '.content-section text{}' < docs-src/<file>.htm`.
- `api-docs/` is written in our own words, not copied from gg.deals. Keep it that way, and use illustrative values in examples.

## API behaviour that shapes the design

- **The key is in the URL.** It is the `key` query parameter, and it also appears in the `next` and `previous` pagination URLs from `bundles/active/`. Never log, echo or return a raw request URL or pagination URL; redact `key` everywhere.
- **The quota counts records, and a request is all-or-nothing.** The limit is 100 records/min and 1000/hour, shared by Prices and Bundles, with one record per ID or slug. A request for more records than remain returns 429 with no partial data. Deduplicate, cache, and size batches to `x-ratelimit-remaining`.
- **Prices are decimal strings.** Parse them as `Decimal`, never `float`.
- **Region is always `us`.** Purchases must be redeemable in the US (US, North America or Global keys), so the server exposes no region option.
- **Prefer API `url` fields over redirection links.** `gg.deals/steam/...` allows only 10 requests/min and shows anti-bot challenges.
