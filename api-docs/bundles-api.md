# Bundles API

This API lists bundles (Humble, Fanatical and so on) that contain a given game, or every bundle that is active right now. See [README.md](README.md) for authentication, regions, rate limits and errors.

## Endpoints

| Endpoint | Lookup parameter | Returns |
|---|---|---|
| `GET /bundles/by-steam-app-id/` | `ids` (max 100) | Bundles containing each game |
| `GET /bundles/by-steam-sub-id/` | `ids` (max 100) | Bundles containing each package |
| `GET /bundles/by-steam-bundle-id/` | `ids` (max 100) | Bundles containing each Steam bundle |
| `GET /bundles/by-slug/` | `slugs` (max 100) | Bundles containing each game |
| `GET /bundles/active/` | none | All currently active bundles, paginated |

Every endpoint accepts `key` (required) and `region` (optional; defaults to US). The ID and slug semantics are the same as in the [Prices API](prices-api.md#endpoints).

## Lookup response (`by-*` endpoints)

`data` is an object keyed by each requested ID (as a string) or slug. Each value is a `GameBundles` object, or `null` for an unknown item.

### `GameBundles`

| Field | Type | Description |
|---|---|---|
| `title` | string | Game title on GG.deals |
| `url` | string | Game (or pack) page on GG.deals |
| `bundles` | `Bundle[]` | Bundles that have included this item; empty if none |

## Active bundles (`/bundles/active/`)

Extra query parameters:

| Name | Description |
|---|---|
| `cursor` | Pagination token |
| `offset` | Position in the result set, used together with `cursor` |

Never build `cursor` or `offset` yourself. Follow the `next` and `previous` URLs from the response as they are.

`data` is an object:

| Field | Type | Description |
|---|---|---|
| `previous` | string \| null | Full URL of the previous page; `null` on the first page |
| `next` | string \| null | Full URL of the next page; `null` on the last page |
| `totalCount` | integer | Active bundles across all pages |
| `bundles` | `Bundle[]` | The current page |

The cursor in `next` and `previous` stays valid for **one hour** from the first request. The official example shows pages of 100 bundles.

> **Security:** the `next` and `previous` URLs **include your API key** as the `key` parameter. Treat them as secrets: never log or display them unredacted.

Each page request counts as **one record** against the quota.

## Shared objects

### `Bundle`

| Field | Type | Description |
|---|---|---|
| `title` | string | Bundle name |
| `url` | string \| null | GG.deals news article about the bundle; `null` if none was published |
| `dateFrom` | string | Start, UTC, formatted `YYYY-MM-DD HH:MM:SS` |
| `dateTo` | string \| null | End, UTC, same format; `null` if there is no known end date |
| `tiers` | `BundleTier[]` | Price tiers |

### `BundleTier`

| Field | Type | Description |
|---|---|---|
| `price` | string | Tier price, two decimal places, e.g. `"9.99"` |
| `currency` | string | Three-letter currency code |
| `gamesCount` | integer \| null | For "build your own" bundles: how many games the buyer picks from `games`. `null` for standard bundles, where every listed game is included |
| `games` | `BundleTierGame[]` | Games available in this tier |

### `BundleTierGame`

| Field | Type | Description |
|---|---|---|
| `title` | string | Game title on GG.deals |
| `url` | string | Game page on GG.deals |

## Example

```
GET https://api.gg.deals/v1/bundles/by-steam-app-id/?ids=1,252410&region=us&key=<API_KEY>
```

Response (abridged; values illustrative):

```json
{
  "success": true,
  "data": {
    "1": null,
    "252410": {
      "title": "SteamWorld Dig",
      "url": "https://gg.deals/game/steamworld-dig/",
      "bundles": [
        {
          "title": "Example Build Your Own Bundle",
          "url": null,
          "dateFrom": "2026-01-10 17:00:00",
          "dateTo": "2026-02-10 08:00:00",
          "tiers": [
            {
              "price": "4.99",
              "currency": "USD",
              "gamesCount": 3,
              "games": [
                { "title": "SteamWorld Dig", "url": "https://gg.deals/game/steamworld-dig/" }
              ]
            }
          ]
        }
      ]
    }
  }
}
```

## Notes

- The official example *response* for `by-steam-bundle-id` is a copy of the `by-steam-sub-id` one: its keys don't match its request. The field structure is still the same `GameBundles` shape.
- Changelog (official): 2026-10-14 `by-slug` added; 2026-04-30 `by-steam-sub-id` and `by-steam-bundle-id` added; 2025-05-19 initial release. The docs don't say when `/bundles/active/` was added.
