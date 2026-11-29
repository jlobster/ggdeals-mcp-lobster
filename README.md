# ggdeals-mcp-lobster

An MCP server that gives an AI assistant the [GG.deals](https://gg.deals) price data: is a game at its historical low, which bundles contain it, whether a bundle tier is worth it, and which discounted games are similar to one you like. Prices come from the official GG.deals API, in US dollars.

Not affiliated with GG.deals or Valve. Steam is a trademark of Valve.

## Contents

- [Install](#install)
- [Set up your API key](#set-up-your-api-key)
- [Your Steam account (optional)](#your-steam-account-optional)
- [The fourteen tools](#the-fourteen-tools)
- [Naming a game](#naming-a-game)
- [Limitations](#limitations)
- [Verification](#verification)
- [Companions](#companions)
- [Which features depend on Steam](#which-features-depend-on-steam)
- [Quota and cache](#quota-and-cache)
- [Roadmap](#roadmap)
- [Documentation](#documentation)
- [Sources](#sources)

## Install

You need a free GG.deals API key (create one in your GG.deals account settings) and Python 3.11 or newer. The package works on Windows, macOS and Linux.

The server is installed straight from this GitHub repository; it is not published to PyPI. To pin a release, append `@<tag-or-commit>` to the `git+https://...` URL. From a local clone you can use `.` in place of the URL (`uvx --from . ggdeals-mcp-lobster`, `pip install .`).

Any of the three routes below gives you a command that starts the server over stdio. Started by hand it waits silently for an MCP client, which is normal (press Ctrl+C to stop it).

### uvx (preferred)

[uv](https://docs.astral.sh/uv/) runs the server without a permanent install:

```
uvx --from git+https://github.com/jlobster/ggdeals-mcp-lobster ggdeals-mcp-lobster
```

Claude Code:

```
claude mcp add ggdeals -- uvx --from git+https://github.com/jlobster/ggdeals-mcp-lobster ggdeals-mcp-lobster
```

Claude Desktop: add this to `claude_desktop_config.json` (Settings, Developer, Edit Config), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "ggdeals": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/jlobster/ggdeals-mcp-lobster", "ggdeals-mcp-lobster"]
    }
  }
}
```

### pipx

```
pipx install git+https://github.com/jlobster/ggdeals-mcp-lobster
```

This puts a `ggdeals-mcp-lobster` command on your PATH. Claude Code:

```
claude mcp add ggdeals -- ggdeals-mcp-lobster
```

Claude Desktop:

```json
{
  "mcpServers": {
    "ggdeals": {
      "command": "ggdeals-mcp-lobster"
    }
  }
}
```

### pip

Install into a virtual environment, or any Python you are happy to add packages to:

```
pip install git+https://github.com/jlobster/ggdeals-mcp-lobster
```

The server then starts with `ggdeals-mcp-lobster` or `python -m ggdeals_mcp_lobster`. Claude Code:

```
claude mcp add ggdeals -- python -m ggdeals_mcp_lobster
```

That works only if the `python` your client finds on PATH has the package installed. With a virtual environment, give the full path to the venv's Python instead, for example `claude mcp add ggdeals -- /path/to/.venv/bin/python -m ggdeals_mcp_lobster` (on Windows, `C:\path\to\.venv\Scripts\python.exe`).

Claude Desktop:

```json
{
  "mcpServers": {
    "ggdeals": {
      "command": "python",
      "args": ["-m", "ggdeals_mcp_lobster"]
    }
  }
}
```

If you used a virtual environment, give the full path to its `python` as the command.

## Set up your API key

The server never takes the key as a tool argument and never shows it in a result, an error or a log. It looks for the key in this order and uses the first one it finds:

1. **The OS keyring** (Windows Credential Manager, macOS Keychain, or the Secret Service on Linux). The key is stored encrypted. This is the preferred route.
2. **The `GGDEALS_API_KEY` environment variable.**
3. **A `.env` file in your user config folder** (locations below).
4. **A `.env` file in the folder the server starts from.**

### Keyring

Run this once:

```
uvx keyring set ggdeals-mcp-lobster api_key
```

(With a pipx or pip install, `keyring set ggdeals-mcp-lobster api_key` works too if the `keyring` command is on your PATH. The `uvx` form always works.)

Type `api_key` literally, exactly as shown above, in the command. The command then asks for a password with hidden input: paste your key there, and only there. Do not put your key in the command line. If the key ends up as the username, the server will not find it.

If the keyring is unavailable (some headless Linux machines have no Secret Service), the server quietly moves on to the next source.

### Environment variable

macOS and Linux:

```
export GGDEALS_API_KEY="your-key"
```

Windows PowerShell:

```
$env:GGDEALS_API_KEY = "your-key"
```

Those set the variable for one shell only. To make it reach the server, set it in your system environment, or pass it in the client config (for Claude Code, add `-e GGDEALS_API_KEY=your-key` before the `--`). Caution: `-e` and a client config file store the key in plain text in the client's own config file. The keyring is preferred.

### `.env` file

Create a file named `.env` containing one line, `GGDEALS_API_KEY=your-key`, in your user config folder:

| OS | Folder |
|---|---|
| Windows | `C:\Users\<you>\AppData\Local\ggdeals-mcp-lobster` |
| macOS | `~/Library/Application Support/ggdeals-mcp-lobster` |
| Linux | `~/.config/ggdeals-mcp-lobster` (or `$XDG_CONFIG_HOME/ggdeals-mcp-lobster`) |

The `status` tool prints the exact path on your machine. A `.env` in the folder the server was started from also works; [`.env.example`](.env.example) is a template.

A `.env` file is plain text. Anyone who can read your files can read the key, so never commit it or share it. If a key ever appears in a public place (a repository, a forum post, a pasted log or screenshot), treat it as compromised and generate a new one in your GG.deals account.

## Your Steam account (optional)

Two features read your own Steam account. Both are off until you set them up, and every other tool works without them.

- **Your wishlist** (`price_check_wishlist`) needs only your Steam profile. It uses Steam's keyless wishlist service, so the wishlist must be public.
- **Your owned games** need your Steam profile and a free Steam Web API key. When this is set up, Steam's own list decides whether a game is owned on Steam, for every tool that shows or drops owned games. Playnite, if you also use it, still supplies family-shared and other-store games (see [Companions](docs/companions.md)).

**1. Tell the server who you are.** Set `STEAM_ID` to your 17-digit SteamID64, your profile URL (`https://steamcommunity.com/profiles/<id>/` or `https://steamcommunity.com/id/<name>/`) or your custom URL name. Put it in your environment, or as a `STEAM_ID=...` line in the `.env` file in your user config folder (see [`.env` file](#env-file)). A `.env` in the folder the server starts from is ignored for this setting. A custom URL name is looked up once and cached for 24 hours.

**2. Make the wishlist and library visible.** Steam returns nothing for a profile whose details are private. Sign in at <https://steamcommunity.com/my/edit/settings> (in Steam: your profile, **Edit Profile**, **Privacy Settings**) and set **My profile** and **Game details** to **Public**.

> **Before you change that setting:** a public **Game details** setting shows more than your wishlist. It also lets anyone see every game you own, your playtime and when you last played. Two things are not yet checked live: whether the wishlist needs **Game details** public (and not only **My profile**), and whether owned games (read with your own Steam Web API key) need either setting public at all. Decide whether you are comfortable with a public library before you change it.

If your wishlist cannot be read, `price_check_wishlist` returns `NOT_FOUND` with these steps. Steam answers a private wishlist and an empty one in exactly the same way, so the message says what it can rule out (it checks whether your profile is public) and does not guess beyond that.

**3. For owned games, store a Steam Web API key.** Get one at <https://steamcommunity.com/dev/apikey>. The key is handled exactly like the GG.deals key: never a tool argument, never shown in a result, an error or a log, and looked up in the same order under its own names:

1. The OS keyring, entry `steam_web_api_key`:

   ```
   uvx keyring set ggdeals-mcp-lobster steam_web_api_key
   ```

   Type `steam_web_api_key` literally and paste the key only at the hidden password prompt.
2. The `STEAM_WEB_API_KEY` environment variable.
3. `STEAM_WEB_API_KEY=...` in the `.env` file in your user config folder.
4. The same line in a `.env` in the folder the server starts from.

The key is looked up only when `STEAM_ID` is set. With a key, a custom URL name is resolved through Steam's official `ResolveVanityURL`; without one, through your public profile page.

`status` shows the Steam setup: whether a profile and a key are configured (never the key), the resolved SteamID64, where the key came from, and the owned list's size and age. `refresh_owned` re-reads the owned list from Steam at once.

**4. Optional: check your setup and family-shared games live.** From a checkout of this repository (`git clone https://github.com/jlobster/ggdeals-mcp-lobster`, then `uv sync`), one test reads your real owned list and wishlist and prints counts and any error message, never the key:

```
uv run pytest -m live -s -k steam_account
```

It reads three environment variables and nothing else: not the keyring and not a `.env` file, so set them in the shell you run it from. It is skipped unless the first two are set.

| Variable | What it is |
| --- | --- |
| `STEAM_ID` | Your profile, in any form step 1 accepts. |
| `STEAM_WEB_API_KEY` | Your Steam Web API key from step 3. |
| `STEAM_FAMILY_APPIDS` | Optional. A comma-separated list of Steam app IDs for games you play only through Steam Families (borrowed from a family member, not bought on your account), such as `620,1145350`. An app ID is the number in the game's store URL: `https://store.steampowered.com/app/620/` is `620`. The test prints which of them Steam's owned list includes, which shows whether this server can see your family-shared games through Steam. The server itself never reads this variable. |

In PowerShell, for this window only (the key is typed at a hidden prompt and kept out of your shell history):

```powershell
$env:STEAM_ID = "<your name or SteamID64>"
$env:STEAM_WEB_API_KEY = Read-Host -MaskInput "Steam Web API key"
$env:STEAM_FAMILY_APPIDS = "<app ID>,<app ID>"
uv run pytest -m live -s -k steam_account
```

In a POSIX shell, use `read -rs STEAM_WEB_API_KEY && export STEAM_WEB_API_KEY` for the key and `export` for the other two.

## The fourteen tools

Each entry gives an example prompt. "Quota" means GG.deals API records (see [Quota and cache](#quota-and-cache)).

| Tool | What it does | Example prompt |
|---|---|---|
| `find_game` | Searches Steam by title and lists matches with app ID, Steam price, Metacritic score and platforms. No quota. | "Find the Steam app ID for Hades II." |
| `deal_verdict` | Is the game at or near its historical low? Compares current and lowest prices for retail stores and keyshops separately, with ratings. `near_pct` sets how close counts as near (default 0.10). | "Is Hades II at a good price right now?" |
| `bundle_check` | Active and upcoming bundles that contain the game, the cheapest tier against the best standalone price, and bundle history. | "Is Hades II in any bundle at the moment?" |
| `edition_value` | Every Steam purchase option for a game (editions, packages, bundles), priced against its contents, and flags options cheaper than buying the parts. | "Which edition of this game is the best value?" |
| `similar_deals` | Finds discounted games similar to one you name (by Steam tags) that are at or near their lows and pass your rating and price filters. | "Find games like Hades II that are at their lowest price and well reviewed, under $15." |
| `evaluate_bundle` | Values one active bundle: per tier, the games' best current prices added up against the tier price. Pick it by title (`bundles_ending_soon` lists titles). A tier with any unpriced game shows no full total or discount, only the sum of the priced games and how many were priced. | "Is the current strategy-games bundle worth it? Check each tier." |
| `bundles_ending_soon` | Active bundles ending within N days (default 7), optionally under a maximum tier price. | "Which bundles end this week for under $10?" |
| `price_check_list` | Prices a list of games and ranks them by how close each is to its low. | "Here is my wishlist: ... Which ones are at their lowest price?" |
| `price_check_wishlist` | Reads your public Steam wishlist and ranks it like `price_check_list`. Prices at most `max_records` games (default 100) in Steam's wishlist order and lists the rest as not checked; with `exclude_owned`, owned games are dropped first and do not count. Needs [your Steam profile](#your-steam-account-optional). | "Which games on my Steam wishlist are at their lowest price?" |
| `is_good_price` | Compares a price you were offered with the game's historical low in one channel (retail or keyshop). | "A key shop wants $12.50 for Hades II. Is that good?" |
| `status` | Shows whether a key is configured and where it came from (never the key), quota state, cache location and size, and the Playnite and Steam account state. No quota. | "Check the GG.deals server status." |
| `refresh_owned` | Re-reads your owned games now instead of waiting for the cache to expire: Steam's list during the call, Playnite's in the background. Needs [Steam owned games](#your-steam-account-optional) or Playnite (see [Companions](docs/companions.md)). | "Refresh my owned games." |
| `lookup_prices` | Raw GG.deals prices for exact IDs or slugs. An escape hatch for when you want the unprocessed data. | "Look up raw prices for app IDs 1145350 and 620." |
| `lookup_bundles` | Raw GG.deals bundles for exact IDs or slugs. | "Show the raw bundle data for the slug `hades-ii`." |

Every price is exact: money is handled as decimal values, never floating point. A price of `null` means GG.deals has no value, never "free".

Every result also carries a `meta` block: how many quota records the call spent, how many answers came from the cache, how much quota is left, and when the quota resets.

If something goes wrong the tool returns a JSON error with a `code`: `MISSING_API_KEY`, `AUTH_ERROR`, `RATE_LIMITED`, `QUOTA_INSUFFICIENT`, `NOT_FOUND`, `UPSTREAM_ERROR`, `STEAM_UNAVAILABLE`, `INVALID_INPUT` (an argument the server rejected, such as a negative price) or `MISSING_STEAM_ID` (`price_check_wishlist` without a configured Steam profile).

Known limitation: type errors caught by the MCP SDK before the server sees the call (for example a non-integer `limit`) come back as plain error text from the SDK, not in this server's JSON error format.

## Naming a game

Tools that take a game accept one string in any of these forms:

| You give | Example |
|---|---|
| A Steam app ID | `1145350` |
| A Steam store URL | `https://store.steampowered.com/app/1145350/Hades_II/` |
| A Steam package or bundle | `sub:390036`, `bundle:61368`, or the matching `/sub/` or `/bundle/` store URL |
| A GG.deals slug or game URL | `slug:hades-ii`, or `https://gg.deals/game/hades-ii/` |
| A title | `Hades II` (looked up with Steam search) |

Every result says how your input was read: `resolved_from` echoes what you gave, and `matched_by` says whether it was taken as an ID, a URL, a slug or a title. Check these before acting on a title match. An app ID or slug is exact and always preferable when you have one. Titles need Steam to be reachable. A title is read as a Steam app: an exact name match if there is one, otherwise the first app in the search results. For `bundle_check` that is all there is to it, and a title, slug, `sub:` or `bundle:` input all work.

`edition_value` and `similar_deals` work from one Steam app, so they are stricter. They accept an app ID or Steam store URL, or a title that resolves to a Steam app. A slug works only if its GG.deals title exactly matches a Steam app's name (it costs one quota record to look that up); otherwise the tool says it needs a Steam app ID. `sub:` and `bundle:` inputs are rejected.

## Limitations

- **Steam and PC only.** GG.deals' API offers prices only for Steam games, packages and bundles. This is a limit of that API, not a choice made here.
- **US prices only.** The server always asks for the US region and has no region option. It assumes you want to buy a key you can redeem in the US, which includes US, North America and Global keys. Keys locked to other regions are not what is being priced, and a keyshop offer that looks cheaper may not activate for you.
- **Only a public Steam wishlist.** `price_check_wishlist` reads the wishlist without signing in, so it must be public (see [Your Steam account](#your-steam-account-optional)). Other stores' wishlists are not read; pass those games to `price_check_list`.
- **Owned games come from Steam or Playnite, each with limits.** Steam's list (any OS, needs a Steam Web API key) covers games your own account owns: Valve's Steamworks docs say GetOwnedGames returns a player's games "if their owned games/game details are visible to you". Two points are not yet checked live: whether it includes Steam Family shared games (they are expected to be missing), and whether your own key can read your library while Game details are private. Playnite (Windows only, see [Companions](docs/companions.md#playnite-filter-out-games-you-already-own)) adds family-shared and other-store games, but "owned per Playnite" is what Playnite's library says and is not proof that you hold a license. Every owned block says which source answered (`owned_per`).
- **Keyshops are the grey market.** Keyshop prices come from third-party resellers of Steam keys. They are often cheaper than retail and sometimes riskier. The tools show retail and keyshop prices side by side so you can decide.
- **Steam's own endpoints are undocumented.** Ratings, title search, edition contents and similar-game discovery use public Steam web services that Valve does not document and may change without notice. When one breaks, the features that need it say so and everything else keeps working (see [Which features depend on Steam](#which-features-depend-on-steam)). A weekly CI job tests those endpoints.
- **The API rate limit is shared and counted per record** (see [Quota and cache](#quota-and-cache)).

## Verification

Checked live on 2026-11-28:

- **GG.deals US prices:** for three games, the US keyshop prices from the API matched the cheapest keyshop offer on gg.deals with the US region selected. EU results differed, so GG.deals applies the region filter. This check relies on GG.deals' US filter, as noted above.
- **GG.deals rate limit:** `x-ratelimit-reset` is a Unix timestamp in seconds for the next minute. Most multi-tier bundles list every game in each tier; the server handles both list styles.
- **Steam:** the store endpoints the server uses returned the expected fields, tags came back ordered by weight, and one batched lookup of more than 150 apps worked.
- **Steam wishlist (2026-11-29):** the keyless wishlist service returned the full list for public wishlists (217 items in one response, each with `appid`, `priority` and `date_added`). It returned `{"response":{}}` with HTTP 200 alike for a friends-only profile, for a public profile with nothing readable, and for an arbitrary SteamID. `GetOwnedGames` without a key returned HTTP 401, and `ResolveVanityURL` without a key HTTP 400. The profile page's XML gave the SteamID64 and privacy state without a key.
- **Playnite:** tested against a real library of about 4,600 games. Steam-owned, family-shared and other-store games were classified separately, hidden games were included, and a repeat load within 12 hours came from the cache.

## Companions

Two optional extras are described on their own page, [Companions](docs/companions.md):

- **Playnite owned-game filtering** (Windows only). Through the local Playnite Bridge add-on, the server can flag games you already own and leave them out of `similar_deals` and `price_check_list`.
- **An IsThereAnyDeal MCP server next to this one**, such as [itad-mcp-lobster](https://github.com/jlobster/itad-mcp-lobster). It overlaps on current prices, historical lows and bundles, and adds your ITAD waitlist and collection, per-store price history and other regions.

## Which features depend on Steam

Prices and bundles come from GG.deals. Steam supplies ratings, title search, edition contents and discovery. If a Steam service stops working, here is what happens:

| Feature | Uses Steam for | If Steam fails |
|---|---|---|
| Passing a title instead of an ID | Title search | The tool asks for an app ID or GG.deals slug instead. IDs and slugs keep working. |
| Ratings in verdicts and lists | Review scores and Metacritic | Prices still return. The rating fields are empty and say why. Ratings in lists carry no Metacritic score; a single-game verdict does. |
| `edition_value` | Purchase options and DLC lists | The tool returns `STEAM_UNAVAILABLE`, naming the service. |
| `similar_deals` | Tags and the discounted-games query | The tool returns `STEAM_UNAVAILABLE`. It does not quietly ignore a rating filter it cannot apply. |
| `find_game` | Title search | `STEAM_UNAVAILABLE`. |
| `price_check_wishlist` | Your wishlist (`IWishlistService/GetWishlist`, no key) and, for a custom URL name, your profile | A failed request returns `STEAM_UNAVAILABLE`. A private or empty wishlist returns `NOT_FOUND` with how to make it public. |
| Owned games from Steam | Your library (`IPlayerService/GetOwnedGames`, needs your Steam Web API key) | Owned flags fall back to Playnite if configured (`owned_per: "playnite"`, with `steam_unavailable` saying why), or say the owned list is unavailable. A copy up to 7 days old is used and marked `stale`. After a failure Steam is not asked again for 5 minutes. A rejected key shows in `status`. An empty answer is never read as "owns nothing". |

These never depend on Steam: `bundle_check` (with an ID or slug), `evaluate_bundle`, `bundles_ending_soon`, `is_good_price` (with an ID or slug), `price_check_list` (with IDs or slugs), `status`, and the raw lookups.

After a failure of a Steam store service the server skips that service for 10 minutes, so one broken endpoint is not retried on every game in a list.

## Quota and cache

GG.deals allows **100 records per minute and 1000 per hour** per key, shared between prices and bundles. One record is one ID or slug in a request, and one page of active bundles counts as one record. A request that asks for more records than remain is refused whole by GG.deals, with no partial data. The server therefore checks its own tally before every request, never sends more than it has left, and reports `QUOTA_INSUFFICIENT` or marks results `quota_limited` instead of failing the whole job. The tools that take `max_records` let you cap a large job. The bundle-list pages that `evaluate_bundle` and `bundle_check` read to find a bundle (or to cross-check an open-ended one) are spent outside `max_records`; `status` shows what is left. Tools that cost nothing say so in the table above.

Answers are cached on disk to save quota. Prices are kept for 1 hour; bundles by ID or slug for 6 hours; pages of active bundles for 30 minutes; Steam details for 24 hours; Steam search and discovery for 1 hour; your Steam wishlist for 30 minutes; the Playnite and Steam owned lists for 12 hours; a custom URL name's SteamID64 for 24 hours. A private or empty wishlist and an empty owned-games answer are never cached. A cache problem is treated as a cache miss and never fails a tool.

The cache is one SQLite file, `cache.sqlite3`, in your user cache folder, which holds no API key, Playnite token or Steam Web API key:

| OS | Folder |
|---|---|
| Windows | `C:\Users\<you>\AppData\Local\ggdeals-mcp-lobster\Cache` |
| macOS | `~/Library/Caches/ggdeals-mcp-lobster` |
| Linux | `~/.cache/ggdeals-mcp-lobster` (or `$XDG_CACHE_HOME/ggdeals-mcp-lobster`) |

Delete the file at any time to reset it. `status` prints its path and size.

## Roadmap

Nothing below is built yet.

- **Bundled skills.** Guidance that teaches an assistant to use this server well: how to spend quota, which input form to choose, and how to read results (retail against keyshop, bundles with no end date, the US region assumption). It will use the MCP Skills extension, which is still in beta; the work waits until the extension is stable and the Python SDK supports it. Today the tool descriptions and the server's own instructions carry the essentials.

## Documentation

- [Companions](docs/companions.md): Playnite owned-game filtering, and running an IsThereAnyDeal MCP server next to this one.
- [`api-docs/`](api-docs/README.md): a reference for the GG.deals API (authentication, regions, rate limits, errors, prices, bundles), with an OpenAPI 3.1 description in [`api-docs/openapi.yaml`](api-docs/openapi.yaml).
- [`AGENTS.md`](AGENTS.md): working notes for contributors and coding agents, with the build, test and lint commands. `CLAUDE.md` imports it for Claude Code.

## Sources

Other projects this server borrowed ideas from or was checked against. None of their code is copied here.

- [pierro-bn/gg-deals-mcp](https://github.com/pierro-bn/gg-deals-mcp) (MIT): an earlier GG.deals MCP server. Its `src/client.ts` gave the first picture of the Prices API response shape (`currentRetail`, `historicalKeyshops` and so on), before the official docs were available; [`api-docs/`](api-docs/README.md) was then checked against GG.deals' own pages. Also a general reference for the tool design.
- [brewek/mcp-server-ggdeals](https://github.com/brewek/mcp-server-ggdeals): another GG.deals MCP server. Source of the idea of resolving game titles through Steam's store search, which `find_game` and title input use. Otherwise a general reference.
- [jlobster/itad-mcp-lobster](https://github.com/jlobster/itad-mcp-lobster): the IsThereAnyDeal MCP server described in [Companions](docs/companions.md). It set the scope of this server (no ITAD features duplicated here), and its tool list and the IsThereAnyDeal API spec were used to check the ITAD claims on that page.
- [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk): the official MCP Python SDK this server is built on; its v2 docs and migration notes were the reference for `MCPServer` and the test client.
- [modelcontextprotocol/ext-skills](https://github.com/modelcontextprotocol/ext-skills): the MCP Skills extension behind the "Bundled skills" [Roadmap](#roadmap) item.
- [pydantic/httpx2](https://github.com/pydantic/httpx2): the HTTP client; the tests fake HTTP responses with its `MockTransport`.
- [UnboundFate/Steam-Game-Price-Alert](https://github.com/UnboundFate/Steam-Game-Price-Alert) (MIT): its notes on Steam's keyless endpoints pointed to `IWishlistService/GetWishlist` for a public wishlist.
- [Isma-L154/histlow-tracker](https://github.com/Isma-L154/histlow-tracker) (MIT): reads the wishlist and treats Steam's empty answer as "not public or empty" rather than as an empty list, which `price_check_wishlist` also does.
- [zarif98/DeckySales](https://github.com/zarif98/DeckySales) (GPL-3.0): a wishlist watcher; the idea of bounding the work for very large wishlists. Ideas only.
- [koffcheck/potato-deals](https://github.com/koffcheck/potato-deals) (GPL-3.0): reads public wishlists by SteamID or custom URL. Ideas only.
- [sa1ntsinner/sift](https://github.com/sa1ntsinner/sift) (MIT): `GetOwnedGames` with app names, `ResolveVanityURL`, never caching an empty owned list, and its privacy-setting guidance. It reads family members' libraries separately, a hint that `GetOwnedGames` leaves family-shared games out.
- [Drakey83/steam-deals](https://github.com/Drakey83/steam-deals) (no license stated): which Steam endpoints need a key, the keyless profile XML, and filtering deals to games you do not own. Ideas only.
- [python-openapi/openapi-spec-validator](https://github.com/python-openapi/openapi-spec-validator): validation of [`api-docs/openapi.yaml`](api-docs/openapi.yaml).

## License

MIT. See [LICENSE](LICENSE).
