# Companions

ggdeals-mcp-lobster works on its own: every tool runs with just a GG.deals API key. The two companions below are optional. One is built into this server and turns on when you configure it. The other is a separate MCP server that you run next to this one.

- [Playnite: filter out games you already own](#playnite-filter-out-games-you-already-own)
- [An IsThereAnyDeal MCP server next to this one](#an-isthereanydeal-mcp-server-next-to-this-one)

Back to the [README](../README.md).

## Playnite: filter out games you already own

If you use [Playnite](https://playnite.link) as your game library, the server can flag games you already own and drop them from `similar_deals` (`exclude_owned`, on by default there), `price_check_list` and `price_check_wishlist` (`exclude_owned`, off by default). Without this setup every tool still works; owned fields are simply absent.

**Playnite and Steam together.** The server can also read your owned games straight from Steam, on any OS (see [Your Steam account](../README.md#your-steam-account-optional)). With both set up, Steam's list decides whether a game is owned on Steam, because Playnite's store entries can be out of date. Playnite still supplies family-shared games and games owned on other stores, which Steam's owned list does not cover, and it decides alone whenever Steam's list is unavailable. Each owned block names its source: `owned_per` (`"steam"` or `"playnite"`) for `owned_on_steam`, and `family_and_elsewhere_per: "playnite"` for the other two flags.

**Before you start:**

- **Playnite runs on Windows only.** Owned-game filtering therefore needs a Windows PC running Playnite. On macOS or Linux, the rest of the server works normally and this add-on stays off.
- **The Playnite Bridge add-on is local.** It runs inside Playnite on your PC and serves your library over a REST API on that machine, protected by a bearer token. It is not a cloud service. The easiest setup is to run this server on the same PC, so it reaches the Bridge at `127.0.0.1`. A server on another machine can reach the Bridge only if you expose it on your network, which this guide does not recommend.
- **Playnite has to be running** for the server to read a fresh list. If it is closed, the server falls back to its cached copy (see below).

**Setup:**

1. Install the Playnite Bridge add-on in Playnite.
2. Bind the Bridge to localhost (`127.0.0.1`) where its settings allow, so nothing else on your network can reach your library.
3. Tell the server where the Bridge is: set `PLAYNITE_BRIDGE_URL`, for example `http://127.0.0.1:<port>`, as an environment variable or in the `.env` file in your user config folder. A `.env` in the folder the server happens to start from is deliberately ignored for this setting, so an untrusted project folder cannot redirect your token to another host.
4. Store the token in the keyring, typing `playnite_token` literally and pasting the token only at the hidden prompt:

   ```
   uvx keyring set ggdeals-mcp-lobster playnite_token
   ```

   The environment variable `PLAYNITE_BRIDGE_TOKEN` and the two `.env` files work as fallbacks, in the same order as for the API key (see [Set up your API key](../README.md#set-up-your-api-key)).

**How it behaves:** the first read of a large library takes a couple of minutes. It runs in the background when the server starts, and tools never wait for it: until it finishes, owned fields say the list is still loading, and `status` shows progress. The list is cached for 12 hours, and a tool call after that starts a background re-read (after a failed read it waits 5 minutes before trying again). If Playnite is unreachable later, a copy up to 7 days old is used, and results say so. `refresh_owned` re-reads the list on demand.

**What the flags mean:** games owned on Steam (per Steam when that is set up, otherwise per Playnite) are dropped by `exclude_owned`. Games that are family-shared or owned on another store are flagged but never dropped, since you may still want a better price. Only entries from Playnite's Steam library count as owned on Steam. "Owned per Playnite" is what Playnite's library says; it is not proof that you hold a license.

## An IsThereAnyDeal MCP server next to this one

[IsThereAnyDeal](https://isthereanydeal.com) (ITAD) is another price tracker with its own API. An MCP server for it, such as (but not limited to) [itad-mcp-lobster](https://github.com/jlobster/itad-mcp-lobster), can run in the same assistant next to this one. The assistant then picks whichever server fits the question, or asks both.

**Where they overlap:** both can answer "what does this game cost now?", "is that its historical low?" and "which bundles include it?". Asking both is a useful cross-check on a price that looks too good.

**What ITAD adds:**

- **Your account data.** Through OAuth, an ITAD server can read your waitlist, collection and ignore list, and ITAD can sync your collection and waitlist from linked store accounts such as Steam (Steam's "Game details" privacy setting must be public for that). That gives an assistant an owned-games and wishlist view across stores. This server reads only your Steam wishlist and Steam library (see [Your Steam account](../README.md#your-steam-account-optional)), and no ITAD data; the assistant combines the two answers.
- **Price history per store, and other regions.** ITAD keeps a store-by-store price history and lets you choose a country. This server is fixed to US prices.
- **Stores beyond Steam keys.** GG.deals' API prices only Steam games; ITAD also tracks other storefronts, such as GOG, the Epic Games Store, the EA, Ubisoft and Microsoft stores, and Blizzard.

**What this server adds:**

- **Keyshops.** GG.deals lists grey-market keyshops next to retail stores. ITAD leaves out marketplaces and grey-market shops; it tracks official stores and authorized key sellers such as Fanatical and Humble.
- **Decision workflows.** `deal_verdict`, `edition_value`, `evaluate_bundle` and `similar_deals` combine prices with Steam ratings, edition contents and similar-game discovery, so one call answers "should I buy this, and where?".

**Running both:** add each server to your MCP client under its own name (for example `ggdeals` and `itad`). Each needs its own API key; ITAD's account features also need an OAuth token. Both servers spend their own API quota, so ask for a cross-check only when it matters.
