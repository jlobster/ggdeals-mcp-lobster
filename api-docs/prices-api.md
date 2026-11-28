# Prices API

This API returns the current and all-time lowest prices for a game, split into **retail** stores (official sellers) and **keyshops** (key resellers). See [README.md](README.md) for authentication, regions, rate limits and errors.

## Endpoints

| Endpoint | Lookup parameter | What the key means |
|---|---|---|
| `GET /prices/by-steam-app-id/` | `ids` | Steam App ID: `store.steampowered.com/app/<id>/` |
| `GET /prices/by-steam-sub-id/` | `ids` | Steam Sub (package) ID: `store.steampowered.com/sub/<id>/` |
| `GET /prices/by-steam-bundle-id/` | `ids` | Steam Bundle ID: `store.steampowered.com/bundle/<id>/` |
| `GET /prices/by-slug/` | `slugs` | GG.deals slug: the last path segment of `gg.deals/game/<slug>/` |

## Query parameters

| Name | Required | Description |
|---|---|---|
| `key` | yes | Your API key |
| `ids` | yes (ID endpoints) | Comma-separated numeric IDs, **max 100** |
| `slugs` | yes (`by-slug`) | Comma-separated slugs, **max 100** |
| `region` | no | Region code; defaults to US |

## Response

`data` is an object keyed by each requested ID (as a string) or slug. Each value is either a `GamePrices` object or `null` if GG.deals doesn't know the item.

### `GamePrices`

| Field | Type | Description |
|---|---|---|
| `title` | string | Game title on GG.deals |
| `url` | string | Game page on GG.deals. For Steam sub and bundle lookups this can be a `/pack/` page instead of `/game/` |
| `prices` | object | See below |

### `prices`

| Field | Type | Description |
|---|---|---|
| `currentRetail` | string \| null | Current lowest retail price |
| `currentKeyshops` | string \| null | Current lowest keyshop price |
| `historicalRetail` | string \| null | All-time lowest retail price |
| `historicalKeyshops` | string \| null | All-time lowest keyshop price |
| `currency` | string | Currency code that applies to all four prices |

Prices are **decimal strings** such as `"19.99"`, not numbers. Parse them as decimals, not floats. Any price is `null` when there is no data for it.

## Example

Request (the ID `1` is deliberately unknown):

```
GET https://api.gg.deals/v1/prices/by-steam-app-id/?ids=1,420&region=pl&key=<API_KEY>
```

Response (prices are illustrative):

```json
{
  "success": true,
  "data": {
    "1": null,
    "420": {
      "title": "Half-Life 2: Episode Two",
      "url": "https://gg.deals/game/half-life-2-episode-two/",
      "prices": {
        "currentRetail": "39.99",
        "currentKeyshops": "12.50",
        "historicalRetail": "2.50",
        "historicalKeyshops": "4.75",
        "currency": "PLN"
      }
    }
  }
}
```

A `by-slug` response has the same shape, keyed by slug instead of ID.

## Changelog (official)

- 2026-10-14: `by-slug` added
- 2026-04-30: `by-steam-sub-id` and `by-steam-bundle-id` added
- 2025-05-19: initial release
