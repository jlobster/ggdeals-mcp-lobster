# GG.deals API reference

These pages are a reference for the public GG.deals API, written for both people and AI agents. They summarise the official documentation at <https://gg.deals/api/> as of 2026-11-22 (API changelog last entry: 2026-10-14). When this reference and the official pages disagree, the official pages are correct.

| Page | Covers |
|---|---|
| [prices-api.md](prices-api.md) | Current and historical lowest prices by Steam ID or GG.deals slug |
| [bundles-api.md](bundles-api.md) | Bundles containing a game, and all currently active bundles |
| [redirections.md](redirections.md) | `gg.deals/steam/...` links that redirect to a game page |
| [openapi.yaml](openapi.yaml) | OpenAPI 3.1 description of all of the above |

## Common to every API endpoint

- **Base URL:** `https://api.gg.deals/v1/`. Every endpoint is `GET` and ends with a trailing slash.
- **Authentication:** a personal API key, generated in your GG.deals account settings, sent as the `key` query parameter. There is no header-based option, so the key is part of every request URL.
- **Region:** the optional `region` query parameter selects the regional store data and currency. Without it you get US data. Valid codes are `au`, `be`, `br`, `ca`, `ch`, `de`, `dk`, `es`, `eu`, `fi`, `fr`, `gb`, `ie`, `it`, `nl`, `no`, `pl`, `se` and `us`.
- **Envelope:** every response is a JSON object `{ "success": <bool>, "data": <payload> }`.
- **Unknown items:** a lookup for an ID or slug GG.deals doesn't know returns `null` for that key. The request as a whole still succeeds.

## Rate limits

The Prices and Bundles APIs share one quota per API key:

- **100 records per minute** and **1000 records per hour**.
- Every ID or slug in a lookup counts as one record. A `bundles/active/` request counts as one record however many bundles it returns.
- Invalid requests count against the quota too.

Every response carries these headers:

| Header | Meaning |
|---|---|
| `x-ratelimit-limit` | Total allowed in the current window |
| `x-ratelimit-remaining` | What is left in the current window |
| `x-ratelimit-reset` | Timestamp at which the window resets |

If you exceed the quota, the API returns **HTTP 429**. It also returns 429 when one request asks for more records than you have left. That request returns **no data at all**, not a partial result. For example, requesting 10 IDs with 5 records remaining fails outright. Split the batch or wait for the reset.

429 body:

```json
{
  "success": false,
  "data": {
    "name": "Too Many Requests",
    "message": "<human-readable explanation>",
    "code": 429,
    "status": 429
  }
}
```

The official docs describe no other error status or body.

The redirection links have their own, much lower limits (see [redirections.md](redirections.md)).

## Not covered by the official docs

The official docs don't say anything about:

- caching guidance or how fresh the data is
- attribution or terms-of-use requirements
- error bodies other than 429
- what unit `x-ratelimit-reset` uses. Observed on 2026-11-28: a Unix timestamp in seconds, pointing at the start of the next minute, with `x-ratelimit-limit: 100`; so the headers describe the per-minute window

The announcement for a Premium API tier mentions higher limits and per-store prices, but its documentation isn't public.
