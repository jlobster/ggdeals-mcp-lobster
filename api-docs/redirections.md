# Redirections

These are not API endpoints. They are plain web URLs on `gg.deals` (not `api.gg.deals`) that redirect from a Steam ID to the matching GG.deals page. They take no API key.

| URL | Steam source |
|---|---|
| `https://gg.deals/steam/app/<id>/` | `store.steampowered.com/app/<id>/` |
| `https://gg.deals/steam/sub/<id>/` | `store.steampowered.com/sub/<id>/` |
| `https://gg.deals/steam/bundle/<id>/` | `store.steampowered.com/bundle/<id>/` |

For example, `https://gg.deals/steam/app/242760/` redirects to `https://gg.deals/game/the-forest/`. Sub and bundle IDs usually land on a `/pack/` page.

## Limits

- **10 requests per minute** and **300 per hour**.
- These URLs have stricter anti-bot protection than the rest of the site and may show a challenge page instead of redirecting.

GG.deals asks integrators to prefer a direct link. Get the final page URL from the `url` field of a [Prices API](prices-api.md) response, and use a redirection link only when you cannot call the API.

## Changelog (official)

- 2026-05-21: documentation added
- 2021-05-13: redirection URLs introduced
