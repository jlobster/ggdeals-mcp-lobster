# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

An MCP server that exposes the official GG.deals API (game prices, historical lows, bundles) as tools. It is meant for anyone to install, on any OS.

**Status:** docs only; no code yet. Decided so far:

- Python ≥ 3.11, built on the official `mcp` SDK 2.x, where the old `FastMCP` class is now `MCPServer` (`from mcp.server.mcpserver import MCPServer`). Distributed via PyPI as `ggdeals-mcp-lobster` (also the GitHub repository name), so users run it with `uvx ggdeals-mcp-lobster` (preferred) or a plain pip/pipx install. The name was unclaimed on PyPI as of 2026-11-28.
- Design spec: `docs/superpowers/specs/2026-11-22-bargain-hunter-design.md` (approved; its "Versions checked" table holds the dependency floors).
- Owned games come from an optional Playnite Bridge (REST, bearer token in the keyring as `playnite_token`); treat that token like the API key.
- Roadmap, not code: MCP Skills (until the extension leaves beta) and Steam-native ownership. See the spec's "Roadmap" section. The local checkout folder is still named `ggdeals-mcp`.
- API key lookup order: OS keyring (`keyring`, service `ggdeals-mcp-lobster`, entry `api_key`) → `GGDEALS_API_KEY` environment variable → `.env` in the user config folder → `./.env`. It is never a tool argument and is never echoed. `.env` files are git-ignored; `.env.example` is the template.

Once the project is scaffolded, add a Commands section (build, lint, test, single test) and an Architecture section. Each command must be run once before it goes in this file.

## API reference

- `api-docs/` is the GG.deals API reference for people and agents: `README.md` covers auth, regions, rate limits and errors, followed by one page per API. `api-docs/openapi.yaml` is an OpenAPI 3.1 description that passes `uvx openapi-spec-validator api-docs/openapi.yaml`.
- `docs/superpowers/` holds design specs and implementation plans only; keep API material out of it.
- `docs-src/*.htm` holds the official pages, saved from a logged-in browser on 2026-11-22. They are git-ignored because they contain a session CSRF token. gg.deals returns HTTP 403 to automated fetches, so ask the user to re-save the pages when the docs change, then update `api-docs/` and the spec. To read one as text: `pup '.content-section text{}' < docs-src/<file>.htm`.
- `api-docs/` is written in our own words, not copied from gg.deals. Keep it that way, and use illustrative values in examples.

## API behaviour that shapes the design

- **The key is in the URL.** It is the `key` query parameter, and it also appears in the `next` and `previous` pagination URLs from `bundles/active/`. Never log, echo or return a raw request URL or pagination URL; redact `key` everywhere.
- **The quota counts records, and a request is all-or-nothing.** The limit is 100 records/min and 1000/hour, shared by Prices and Bundles, with one record per ID or slug. A request for more records than remain returns 429 with no partial data. Deduplicate, cache, and size batches to `x-ratelimit-remaining`.
- **Prices are decimal strings.** Parse them as `Decimal`, never `float`.
- **Region is always `us`.** Purchases must be redeemable in the US (US, North America or Global keys), so the server exposes no region option.
- **Prefer API `url` fields over redirection links.** `gg.deals/steam/...` allows only 10 requests/min and shows anti-bot challenges.
