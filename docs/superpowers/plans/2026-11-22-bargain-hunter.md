# ggdeals-mcp-lobster Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a Python MCP server that answers PC-game buying questions from the official GG.deals API, with Steam's public store data for discovery and ratings.

**Architecture:**
- **Shared clients.** One GG.deals client owns key redaction, deduplication, batching, a SQLite disk cache and a two-window quota ledger. A Steam client parses responses strictly and stops calling a service after it fails (a circuit breaker).
- **Workflows.** Pure workflow functions turn client data into results.
- **Optional owned games.** A Playnite Bridge client reads the user's library (when configured) so results can flag or drop owned games.
- **Server.** `server.py` registers those workflows as tools on the SDK's `MCPServer` over stdio.

**Tech Stack:**
- Runtime: Python ≥ 3.11, `mcp` 2.x (`from mcp.server.mcpserver import MCPServer`; the 1.x `FastMCP` name and `mcp.server.fastmcp` module are gone), `httpx2`, `pydantic` v2, `keyring`, `python-dotenv`, `platformdirs`, stdlib `sqlite3`.
- Tests and lint: `pytest` with the `anyio` plugin (ships with `anyio`, a dependency of `mcp`), `httpx2.MockTransport` for HTTP fixtures, `ruff`. No `respx`: it mocks only `httpx`.
- Tooling: `uv` (0.13.10 on the dev machine, 2026-11-28).

**Revision:** first written 2026-11-22; revised 2026-11-28 for the amended spec (game input forms, bundle dates, Playnite owned games, Steam's own price, `refresh_owned`) and for the versions checked that day (`mcp` 2.x renamed `FastMCP` to `MCPServer` and moved to `httpx2`; Python 3.15 released).

**Spec:** `docs/superpowers/specs/2026-11-22-bargain-hunter-design.md`. Executors read it alongside this plan. API reference: `api-docs/openapi.yaml`.

## Global Constraints

**Dependencies (spec "Versions checked", 2026-11-28):** `mcp>=2.3,<3`, `httpx2>=2.16,<3`, `keyring>=25.7,<26`, `python-dotenv>=1.2,<2`, `platformdirs>=4.14,<5`, `pydantic>=2.14,<3`; dev: `pytest`, `ruff` (exact versions in `uv.lock`). Build backend `hatchling`. `requires-python = ">=3.11"`. CI Python versions: 3.11 and 3.15.

**Naming and region**
- Package `ggdeals-mcp-lobster`, import package `ggdeals_mcp_lobster`, console script `ggdeals-mcp-lobster`, plus `python -m ggdeals_mcp_lobster`.
- Region is always `us`. No tool exposes a region parameter, and every GG.deals request sends `region=us`.

**Money**
- All money is `decimal.Decimal`, never `float`.
- A `null` price stays `None` and is never treated as `0`.

**The API key**
- The key never appears in a tool result, an exception message or a log line.
- Every URL passes through `redact_url` before any of those. Pagination URLs never leave the client.

**Quota**
- Limits are 100 records/min and 1000 records/hour, one record per ID or slug, and one per `bundles/active/` page.
- Never send a request whose record count exceeds what `QuotaLedger.reserve(n)` granted (an atomic check-and-claim across processes; ruling 2026-11-28 in Task 4's review).

**Key lookup order:** keyring (`service="ggdeals-mcp-lobster"`, `username="api_key"`), then the `GGDEALS_API_KEY` environment variable, then a `.env` in `platformdirs.user_config_dir("ggdeals-mcp-lobster", appauthor=False)`, then `./.env`. Rules:
- Read `.env` files with `dotenv_values` and never modify `os.environ`.
- Any keyring exception means "try the next source".

**Storage**
- The cache file is `platformdirs.user_cache_dir("ggdeals-mcp-lobster", appauthor=False)/cache.sqlite3` in WAL mode.
- A cache error degrades to a cache miss; it never fails a tool.
- Cache lifetimes: GG.deals prices 3600 s; GG.deals bundles by ID or slug 21600 s; active-bundle pages 1800 s; Steam details 86400 s; Steam search and query 3600 s; Playnite owned list 43200 s (a stale copy up to 604800 s old is used when Playnite is unreachable).

**Playnite (optional)**
- Off unless `PLAYNITE_BRIDGE_URL` is set (env, then the user-config `.env` only; never `./.env`, so an untrusted working directory cannot redirect the token). No default URL.
- Token lookup mirrors the key: keyring (`service="ggdeals-mcp-lobster"`, `username="playnite_token"`), then `PLAYNITE_BRIDGE_TOKEN`, then the two `.env` files.
- The token is a secret exactly like the API key: never in a result, exception, log line or the cache file. It travels only in the `Authorization: Bearer` header.
- Owned flags always say "per Playnite". `exclude_owned` drops only `owned_on_steam`; `family_shared` and `owned_elsewhere` are flagged, never dropped. Only SteamLibrary entries (plugin `cb91dfc9-b977-43bf-8e70-55f46e410fab`) with source `Steam` are owned on Steam.

**Steam**
- Use only `storesearch`, `IStoreBrowseService/GetItems/v1`, `IStoreQueryService/Query/v1` and `appdetails`. Never `appreviews`.
- Any non-200, redirect, non-JSON body, timeout or validation failure raises `SteamUnavailable(service, reason)`.
- After a failure the circuit breaker skips that service for 600 s.
- The User-Agent is `ggdeals-mcp-lobster/<version>`, with no personal data.

**Logging and defaults**
- Log to stderr only; stdout belongs to MCP.
- The `httpx2` logger writes every request URL (with `key=`) at INFO. Set it to WARNING and attach the redaction filter at startup (verified by smoke test, 2026-11-28).
- Defaults: `near_pct = Decimal("0.10")`, `channel = "either"`, `similar_deals.max_records = 50`, `edition_value.max_records = 30`, `evaluate_bundle.max_records = 60`, `bundles_ending_soon.days = 7`, `find_game.limit = 10`.

**Git**
- **Never push and never open a PR.** `origin` (`git@github.com:jlobster/ggdeals-mcp-lobster.git`) is configured, but the user said not to push yet.
- Commit per task on the feature branch only.

**Error codes:** `MISSING_API_KEY`, `AUTH_ERROR`, `RATE_LIMITED`, `QUOTA_INSUFFICIENT`, `NOT_FOUND`, `UPSTREAM_ERROR`, `STEAM_UNAVAILABLE`, `INVALID_INPUT` (added in Task 14 for tool-boundary validation).

**Metadata:** every tool result carries a `meta` object with `records_spent`, `records_from_cache`, `quota_remaining`, `region`, `quota_limited` and `reset_at`.

## Review Focus

1. **A title search hits a soundtrack or DLC first.** Steam's search for "Hades II" also returns "Hades II Original Soundtrack", with `type: app`. Resolution must prefer an exact case-insensitive name match and always echo what it picked. → Task 8, `test_title_prefers_exact_name_over_first_result`.
2. **A historical low of `0.00`** (a past giveaway). The % above the low must be `None`, not a division error. The verdict is `at_low` only when the current price is also 0. → Task 5, `test_zero_historical_low_has_no_percentage`.
3. **Both channels are `null`.** The verdict is `no_data` for each channel, the game never counts as a deal, and the best price is `None`. → Task 5, `test_all_null_prices_are_no_data`.
4. **A network error message contains the key.** httpx2 exceptions include the request URL. Error text must come out redacted. → Task 6, `test_transport_error_message_is_redacted`.
5. **Quota runs out partway through a list.** Return the items that fit, list the unpriced IDs, set `quota_limited=True` and send no request that would get a 429. → Task 6, `test_partial_result_when_quota_short`.

Added 2026-11-28 with the amended spec (each has its test in the owning task):
6. **A Steam URL with extras** (`https://store.steampowered.com/app/620/Portal_2/?snr=1_7`, a `/agecheck/app/<id>/` link, or a mistyped `/ap/620/`). Real IDs must parse; anything not matched exactly must fall back to a title search, never a wrong ID. → Task 8, `test_parse_game_table`.
7. **A bundle timestamp near midnight UTC.** Parsing as local time flips active/upcoming for US users. → Task 10, `test_bundle_status_is_utc`.
8. **The Playnite token in an error.** A 401 or connection error from the Bridge must not echo the token, and the token must never reach the cache file. → Task 9, `test_token_never_leaks`.
9. **A Humble Steam key or a family-shared game read as owned.** Both carry `source: "Steam"`-like data in Playnite. Only SteamLibrary entries with source `Steam` count as owned on Steam. → Task 9, `test_classify_table` and `test_flags`.

---

## File map

```
pyproject.toml                     package metadata, deps, console script, pytest markers, ruff
README.md                          user documentation (Task 15)
LICENSE                            MIT
.github/workflows/ci.yml           matrix tests (uv path + pip path)
.github/workflows/steam-live.yml   weekly live Steam contract check
src/ggdeals_mcp_lobster/
  __init__.py                      __version__
  __main__.py                      main(): run server over stdio
  errors.py                        ToolError, SteamUnavailable, codes
  redact.py                        redact_url, redact_text
  credentials.py                   find_secret, find_api_key, find_playnite_token, find_setting
  cache.py                         Cache (SQLite, WAL, TTL)
  quota.py                         QuotaLedger (two windows + headers)
  models.py                        pydantic API models, ResultMeta
  pricing.py                       channel verdicts, best price, filtering/sorting
  bundles_math.py                  bundle status (active/upcoming/ended), tier union, per-game cost, slug_from_url
  ggdeals.py                       GGDealsClient
  steam.py                         SteamClient, Steam models, CircuitBreaker
  gameref.py                       parse_game: string → GameRef (app/sub/bundle/slug/title)
  resolve.py                       GameRef → ResolvedGame, slug → appid confirmation
  owned.py                         OwnedSource (Playnite Bridge), OwnedFlags
  context.py                       AppContext, build_context()
  workflows/__init__.py
  workflows/ratings.py             ratings_for
  workflows/verdict.py             deal_verdict, is_good_price, price_check_list, lookups
  workflows/bundles.py             bundle_check, evaluate_bundle, bundles_ending_soon
  workflows/editions.py            edition_value
  workflows/discovery.py           find_game, similar_deals
  workflows/status.py              status
  server.py                        create_server(ctx) -> MCPServer
tests/
  conftest.py                      tmp cache/quota fixtures, fake clock, MockTransport router helper
  fixtures/ggdeals/*.json          illustrative API responses (own values)
  fixtures/steam/*.json            trimmed live captures
  fixtures/playnite/*.json         illustrative Bridge pages (own values)
  test_<module>.py                 one per module
  test_live.py                     opt-in live smoke (GGDEALS_API_KEY) + steam_live marker
```

---

### Task 1: Package skeleton, errors and redaction

**Files:**
- Create: `pyproject.toml`, `LICENSE`, `src/ggdeals_mcp_lobster/{__init__,__main__,errors,redact}.py`, `tests/conftest.py`, `tests/test_errors.py`, `tests/test_redact.py`
- Modify: `.gitignore` (append `.venv/`, `__pycache__/`, `*.egg-info/`, `dist/`, `.pytest_cache/`, `.ruff_cache/`)

**Interfaces:**
- Produces:
  - `ErrorCode = Literal[...]` with the seven codes.
  - `class ToolError(Exception)`, built as `ToolError(code: ErrorCode, message: str, reset_at: str | None = None)`, with `.to_dict() -> dict` returning `{"code", "message", "reset_at"}`.
  - `SteamService = Literal["storesearch", "getitems", "query", "appdetails"]`.
  - `class SteamUnavailable(Exception)`, built as `SteamUnavailable(service: SteamService, reason: str)`, with `.user_message(feature: str) -> str`.
  - `redact_url(url: str) -> str`, which replaces the `key` query value with `***`.
  - `redact_text(text: str, secret: str | None) -> str`, which runs `redact_url` on every URL in the text and replaces any literal occurrence of `secret` with `***`.
  - `install_log_redaction(secrets: Sequence[str]) -> None`: sets `logging.getLogger("httpx2")` to WARNING and adds a `logging.Filter` to the root and `httpx2` loggers that rewrites each record's message through `redact_text` for every secret. Called by `run_stdio()` (Task 14) with the API key and Playnite token.
  - `__version__ = "0.1.0"`.

- [ ] **Step 1: Create the project.** Run `uv init --lib --build-backend hatch --name ggdeals-mcp-lobster --python 3.11`, then `uv add "mcp>=2.3,<3" "httpx2>=2.16,<3" "pydantic>=2.14,<3" "keyring>=25.7,<26" "python-dotenv>=1.2,<2" "platformdirs>=4.14,<5"` and `uv add --dev pytest ruff`.
  - In `pyproject.toml`, set:
    - `[project.scripts] ggdeals-mcp-lobster = "ggdeals_mcp_lobster.__main__:main"`
    - `requires-python = ">=3.11"`
    - `license = "MIT"`
    - pytest `markers = ["live: needs GGDEALS_API_KEY", "steam_live: hits real Steam"]`
    - `addopts = "-m 'not live and not steam_live'"`
  - Add `[project.optional-dependencies] dev = ["pytest", "ruff"]` so `pip install -e .[dev]` works.
  - In `tests/conftest.py`, add an `anyio_backend` fixture returning `"asyncio"` (async tests use `@pytest.mark.anyio`), and a helper `mock_http(handler) -> httpx2.Client` that wraps `httpx2.MockTransport(handler)`, used by every HTTP test in later tasks.
  - Write the MIT `LICENSE`.
- [ ] **Step 2: Write failing tests.**

```python
def test_redact_url_hides_key():
    u = "https://api.gg.deals/v1/bundles/active/?key=abc123&cursor=x&region=us"
    assert "abc123" not in redact_url(u) and "key=***" in redact_url(u) and "cursor=x" in redact_url(u)

def test_redact_text_hides_urls_and_literal_secret():
    t = "GET https://api.gg.deals/v1/prices/by-slug/?slugs=a&key=s3cr3t failed; key s3cr3t"
    assert "s3cr3t" not in redact_text(t, "s3cr3t")

def test_tool_error_to_dict():
    assert ToolError("RATE_LIMITED", "slow down", "1700000000").to_dict() == {
        "code": "RATE_LIMITED", "message": "slow down", "reset_at": "1700000000"}

def test_httpx2_info_log_has_no_key(caplog):
    install_log_redaction(["s3cr3t"])
    caplog.set_level(logging.INFO)
    with httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(200))) as c:
        c.get("https://api.gg.deals/v1/prices/by-slug/?slugs=a&key=s3cr3t")
    assert "s3cr3t" not in caplog.text

def test_steam_unavailable_message_names_feature_not_url():
    m = SteamUnavailable("getitems", "unexpected response format").user_message("review data")
    assert "review data" in m and "http" not in m
```

- [ ] **Step 3: Run** `uv run pytest tests/test_errors.py tests/test_redact.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 4: Implement** `errors.py`, `redact.py` and `__init__.py`. `__main__.main()` calls `server.run_stdio()`; that function is added in Task 14, so for now `main` can import lazily.
- [ ] **Step 5: Run** the same tests, then `uv run ruff check .`. Expected: PASS, no lint errors.
- [ ] **Step 6: Commit:** `git add -A && git commit -m "feat: package skeleton, errors, URL redaction"`

### Task 2: Credentials lookup

**Files:** Create `src/ggdeals_mcp_lobster/credentials.py`, `tests/test_credentials.py`

**Interfaces:**
- Produces:
  - `KeySource = Literal["keyring", "env", "user_env_file", "cwd_env_file"]`
  - `@dataclass(frozen=True) class KeyLookup: key: str | None; source: KeySource | None; user_env_path: Path`
  - `find_secret(username: str, env_var: str, *, environ: Mapping[str, str] | None = None, config_dir: Path | None = None, cwd: Path | None = None, keyring_get: Callable[[str, str], str | None] | None = None) -> KeyLookup`: the shared lookup (keyring → env var → user-config `.env` → `./.env`).
  - `find_api_key(**kw) -> KeyLookup` = `find_secret("api_key", "GGDEALS_API_KEY", **kw)`.
  - `find_playnite_token(**kw) -> KeyLookup` = `find_secret("playnite_token", "PLAYNITE_BRIDGE_TOKEN", **kw)`.
  - `find_setting(env_var: str, *, environ=None, config_dir=None) -> str | None`: env var, then the user-config `.env` only; never `./.env`; no keyring. Used for `PLAYNITE_BRIDGE_URL`.
  - Constants `SERVICE = "ggdeals-mcp-lobster"`, `USERNAME = "api_key"`, `ENV_VAR = "GGDEALS_API_KEY"`, `PLAYNITE_USERNAME = "playnite_token"`, `PLAYNITE_TOKEN_ENV = "PLAYNITE_BRIDGE_TOKEN"`, `PLAYNITE_URL_ENV = "PLAYNITE_BRIDGE_URL"`.

- [ ] **Step 1: Failing tests.** Each test injects `keyring_get`, `environ`, `config_dir=tmp/a` and `cwd=tmp/b`:
  - `test_keyring_wins` → source `"keyring"`.
  - `test_keyring_error_falls_through_to_env`: `keyring_get` raises `RuntimeError`, the environment has the key → source `"env"`.
  - `test_user_env_file_before_cwd_env_file` → `"user_env_file"`.
  - `test_cwd_env_file_last` → `"cwd_env_file"`.
  - `test_env_file_does_not_touch_os_environ`: after the lookup, `ENV_VAR not in os.environ`.
  - `test_blank_values_are_ignored`: `GGDEALS_API_KEY=` in `.env` gives `KeyLookup(None, None, …)`.
  - `test_nothing_found`: `key is None and source is None`, and `user_env_path == config_dir/".env"`.
  - `test_playnite_token_uses_its_own_names`: keyring is queried with `("ggdeals-mcp-lobster", "playnite_token")`, and `PLAYNITE_BRIDGE_TOKEN` in `.env` is found while `GGDEALS_API_KEY` there is ignored.
  - `test_find_setting_env_then_files_no_keyring`: `PLAYNITE_BRIDGE_URL` from env wins over `.env`; a `keyring_get` that raises is never called.
- [ ] **Step 2: Run** `uv run pytest tests/test_credentials.py -v`. Expected: FAIL. (`.env.example` already lists `PLAYNITE_BRIDGE_URL` and `PLAYNITE_BRIDGE_TOKEN`, commented out; keep it in step with these names.)
- [ ] **Step 3: Implement.** By default, `keyring_get` is `keyring.get_password`. Wrap it in `try/except Exception`. Strip whitespace, and treat an empty string as missing.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: keyring-first secret lookup (API key, Playnite token) with .env fallback`

### Task 3: SQLite cache

**Files:** Create `src/ggdeals_mcp_lobster/cache.py`, `tests/test_cache.py`

**Interfaces:**
- Produces:
  - `default_cache_path() -> Path`
  - `class Cache`, built as `Cache(path: Path | None = None, clock: Callable[[], float] = time.time)`, with:
    - `.path: Path`
    - `.get(source: str, endpoint: str, region: str, item_id: str, ttl: int) -> Any | None`
    - `.put(source: str, endpoint: str, region: str, item_id: str, value: Any) -> None`
    - `.size_bytes() -> int`
  - The table is `cache(source, endpoint, region, item_id, value_json, fetched_at, PRIMARY KEY(source, endpoint, region, item_id))`.
  - A `None` value is stored as JSON `null` and must round-trip as a hit, not a miss. Return a sentinel-wrapped hit: `.get` returns a `CacheHit(value)` or `None`.
    - `@dataclass class CacheHit: value: Any`, so `.get` returns `CacheHit | None`.

- [ ] **Step 1: Failing tests:**
  - `test_put_get_roundtrip`
  - `test_expired_entry_is_miss`: a fake clock advanced by `ttl + 1`.
  - `test_cached_null_is_a_hit`: `put(..., None)` then `get` returns `CacheHit(None)`.
  - `test_wal_mode_enabled`: `PRAGMA journal_mode` is `wal`.
  - `test_unwritable_path_degrades_to_miss`: point the path at a directory. `put` does not raise and `get` returns `None`.
  - `test_two_instances_share_file`.
- [ ] **Step 2: Run** `uv run pytest tests/test_cache.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Create the parent directories, use `PRAGMA journal_mode=WAL` and a `busy_timeout` of 5000 ms, and open one connection per call. Catch `sqlite3.Error` and `OSError` and log a warning to stderr.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: SQLite disk cache with TTL and graceful degradation`

### Task 4: Quota ledger

**Files:** Create `src/ggdeals_mcp_lobster/quota.py`, `tests/test_quota.py`

**Interfaces:**
- Consumes: `Cache.path` (the same SQLite file, with its own table `quota_spend(ts REAL, n INTEGER)` and `quota_header(id INTEGER PRIMARY KEY CHECK(id=1), limit_ INTEGER, remaining INTEGER, reset_raw TEXT, observed_at REAL)`).
- Produces:
  - `MINUTE_LIMIT = 100`, `HOUR_LIMIT = 1000`
  - `@dataclass class QuotaSnapshot: minute_remaining: int; hour_remaining: int; header_remaining: int | None; header_reset_raw: str | None; available: int`
  - `class QuotaLedger`, built as `QuotaLedger(db_path: Path, clock=time.time)`, with:
    - `.record(n: int) -> None`
    - `.observe(limit: int | None, remaining: int | None, reset_raw: str | None) -> None`
    - `.available() -> int`
    - `.snapshot() -> QuotaSnapshot`
  - `available()` is the minimum of the minute remaining, the hour remaining and the header remaining. The header counts only if it was observed in the last 60 s; otherwise it is ignored.
  - It falls back to in-memory counting if the database fails.

- [ ] **Step 1: Failing tests:**
  - `test_minute_window_rolls_off`: record 100, then `available() == 0`; advance 61 s, then `available() == 100`.
  - `test_hour_window_caps`: record 1000 spread over 59 minutes, so the minute window is fine but `available() == 0`.
  - `test_header_remaining_tightens_when_fresh`: `observe(100, 7, "123")` gives `available() == 7`; after 61 s it no longer applies.
  - `test_shared_across_instances`: two ledgers on one file.
  - `test_reset_raw_kept_verbatim`.
- [ ] **Step 2: Run** `uv run pytest tests/test_quota.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Prune rows older than 3600 s on each `record`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: two-window quota ledger shared across processes`

### Task 5: API models and pricing arithmetic

**Files:** Create `src/ggdeals_mcp_lobster/models.py`, `src/ggdeals_mcp_lobster/pricing.py`, `tests/test_models.py`, `tests/test_pricing.py`, `tests/fixtures/ggdeals/{prices_by_app.json, bundles_by_app.json, active_page1.json, active_page2.json, error_429.json}`

**Interfaces:**
- Produces in `models.py` (pydantic, camelCase aliases matching `api-docs/openapi.yaml`, `populate_by_name=True`):
  - `GamePrices(title, url, current_retail, current_keyshops, historical_retail, historical_keyshops: Decimal | None, currency: str)`. The price fields are nested under `prices` in the JSON; flatten them with a validator.
  - `BundleTierGame(title, url)`
  - `BundleTier(price: Decimal, currency: str, games_count: int | None, games: list[BundleTierGame])`
  - `Bundle(title, url: str | None, date_from: datetime, date_to: datetime | None, tiers: list[BundleTier])`. Dates are parsed from `"%Y-%m-%d %H:%M:%S"` as UTC.
  - `GameBundles(title, url, bundles: list[Bundle])`
  - `ResultMeta(records_spent: int = 0, records_from_cache: int = 0, quota_remaining: int | None = None, region: Literal["us"] = "us", quota_limited: bool = False, reset_at: str | None = None)`
- Produces in `pricing.py`:
  - `Channel = Literal["retail", "keyshop"]`, `ChannelChoice = Literal["retail", "keyshop", "either"]`, `Verdict = Literal["at_low", "near_low", "above", "no_data"]`
  - `DEFAULT_NEAR_PCT = Decimal("0.10")`
  - `@dataclass class ChannelVerdict: channel: Channel; current: Decimal | None; low: Decimal | None; pct_above_low: Decimal | None; verdict: Verdict`
  - `channel_verdict(channel, current, low, near_pct) -> ChannelVerdict`
  - `verdicts(p: GamePrices, near_pct) -> dict[Channel, ChannelVerdict]`
  - `best_price(p) -> tuple[Channel, Decimal] | None`
  - `qualifying_channels(vs, choice) -> list[Channel]`, which returns the channels in `choice` whose verdict is `at_low` or `near_low`.
  - `sort_key(vs, choice) -> tuple`, the lowest `pct_above_low` among the qualifying channels, with `None` sorting last.
  - `pct_above_low = (current − low) / low × 100`, quantized to `Decimal("0.1")`, and `None` when either price is `None` or `low == 0`.
  - The verdict is:
    - `no_data` when either price is `None`.
    - When `low == 0`: `at_low` if `current == 0`, otherwise `above`.
    - Otherwise: `at_low` if `current <= low`, `near_low` if `current <= low × (1 + near_pct)`, else `above`.

- [ ] **Step 1: Write the fixtures** in the response shapes of `api-docs/prices-api.md` and `api-docs/bundles-api.md`, using our own illustrative values.
  - Include one `null` item and one game with `currentKeyshops: null`.
  - Include a standard tiered bundle and a "build your own" bundle (`gamesCount` 3).
  - The active page has a `next` URL containing `key=FAKEKEY`.
- [ ] **Step 2: Failing tests:**
  - `test_prices_parse_as_decimal_not_float`
  - `test_bundle_dates_are_utc`
  - `test_null_item_parses_as_none`
  - `test_at_low_near_low_above`: low 10.00 with current 10.00, 10.50 and 12.00 at `near_pct` 0.10.
  - `test_zero_historical_low_has_no_percentage`
  - `test_all_null_prices_are_no_data`
  - `test_best_price_picks_lower_channel_and_labels_it`
  - `test_qualifying_channels_respects_choice`: keyshop at its low and retail above, so `"retail"` gives `[]` and `"either"` gives `["keyshop"]`.
  - `test_sort_key_orders_by_best_qualifying_pct`
- [ ] **Step 3: Run** `uv run pytest tests/test_models.py tests/test_pricing.py -v`. Expected: FAIL.
- [ ] **Step 4: Implement** both modules.
- [ ] **Step 5: Run** the tests. Expected: PASS.
- [ ] **Step 6: Commit:** `feat: API models and channel verdict arithmetic`

### Task 6: GG.deals client

**Files:** Create `src/ggdeals_mcp_lobster/ggdeals.py`, `tests/test_ggdeals.py`

**Interfaces:**
- Consumes: `Cache`, `CacheHit`, `QuotaLedger`, `redact_text`, `ToolError`, and the models from Task 5.
- Produces:
  - `IdType = Literal["app", "sub", "bundle", "slug"]`
  - `@dataclass class FetchResult(Generic[T]): items: dict[str, T | None]; unfetched: list[str]; meta: ResultMeta`. `unfetched` lists IDs skipped because the quota was short.
  - `@dataclass class ActivePage: bundles: list[Bundle]; total_count: int; next_token: str | None; previous_token: str | None`
  - `class GGDealsClient`, built as `GGDealsClient(api_key: str, cache: Cache, quota: QuotaLedger, http: httpx2.Client | None = None, base_url: str = "https://api.gg.deals/v1")`, with:
    - `.prices(id_type: IdType, ids: Sequence[str | int]) -> FetchResult[GamePrices]`
    - `.bundles(id_type: IdType, ids: Sequence[str | int]) -> FetchResult[GameBundles]`
    - `.active_page(token: str | None = None) -> tuple[ActivePage, ResultMeta]`
    - `.all_active() -> tuple[list[Bundle], ResultMeta]`
  - Path map: app → `by-steam-app-id`, sub → `by-steam-sub-id`, bundle → `by-steam-bundle-id`, slug → `by-slug`, with `slugs=` for slug and `ids=` otherwise.
  - A page token is `sha256(cursor + ":" + offset)[:16]`. **The key never reaches disk.** Only the parsed `cursor` and `offset` from `next`/`previous` are stored in the cache, under `("ggdeals", "active_token", "us", token)` with a TTL of 3600 s, matching the cursor's 1-hour validity. Never store the URL itself. The request URL is rebuilt from `base_url`, the key, `region=us`, `cursor` and `offset` at call time.
  - Cached active pages store only the parsed bundles, `totalCount` and the two tokens. The raw `data.next`/`data.previous` strings are never cached.
  - An unknown or expired token raises `ToolError("NOT_FOUND", "page token expired; start from the first page")`.
- Behaviour:
  1. Normalise IDs to `str`, deduplicate them in order, and serve them from the cache where possible.
  2. Before each batch, call `granted = quota.reserve(len(batch_ids))` and send only the first `granted` IDs, in batches of up to 100 (`reserve` claims the records atomically, so there is no separate `record` call). Anything left over goes in `unfetched`, and `meta.quota_limited = True`.
  3. After every response, call `quota.observe` with the three headers.
  4. A 429 records the reset time and raises `ToolError("RATE_LIMITED", …, reset_at)`. A 401 or 403 raises `AUTH_ERROR`. Any other non-2xx, or a transport error, raises `UPSTREAM_ERROR`. Every message passes through `redact_text(…, api_key)`.
  5. Cache each item, `None` included, under `("ggdeals", "prices" | "bundles", "us", id)`.

- [ ] **Step 1: Failing tests** (`mock_http` from conftest):
  - `test_sends_region_us_and_key`
  - `test_dedupes_and_uses_cache`: the second call for the same IDs makes no HTTP request and reports `records_from_cache == n`.
  - `test_batches_over_100`: 150 IDs → 2 requests (100 + 50).
  - `test_partial_result_when_quota_short`: the ledger has 5 available and 10 IDs are requested. One request goes out with 5 IDs; `unfetched` has 5 entries and `quota_limited` is set.
  - `test_429_raises_rate_limited_with_reset`
  - `test_401_raises_auth_error`
  - `test_transport_error_message_is_redacted`: the MockTransport handler raises `httpx2.ConnectError` with the full URL in its message, and `"FAKEKEY" not in str(err.message)`.
  - `test_active_page_hides_next_url`: the result contains a token and `"FAKEKEY"` appears nowhere in `repr(page)`.
  - `test_cache_file_never_contains_key`: after `active_page()`, a token round-trip and a `prices` call, read the SQLite file's bytes, including the `-wal` file, and assert `b"FAKEKEY"` is not in them.
  - `test_active_token_roundtrip_fetches_next_url`
  - `test_unknown_token_not_found`
  - `test_null_item_cached_and_counted`
- [ ] **Step 2: Run** `uv run pytest tests/test_ggdeals.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use an `httpx2.Client` with a 15 s timeout, the `User-Agent` from the global constraints and `follow_redirects=False`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: GG.deals client with batching, cache, quota and redaction`

### Task 7: Steam client and contract tests

**Files:** Create `src/ggdeals_mcp_lobster/steam.py`, `tests/test_steam.py`, `tests/fixtures/steam/{storesearch_hades.json, getitems_apps.json, getitems_packages.json, query_discounted.json, appdetails_1145350.json}`

**Interfaces:**
- Consumes: `Cache`, `SteamUnavailable`.
- Produces these pydantic models, holding only the fields we use:
  - `SearchItem(appid: int, name: str, type: str, price_cents: int | None, metascore: int | None, windows: bool)`
  - `PurchaseOption(packageid: int | None, bundleid: int | None, name: str, price_cents: int | None)`
  - `StoreItem(appid: int, name: str, tagids: list[int], review_pct: int | None, review_count: int | None, review_label: str | None, purchase_options: list[PurchaseOption], steam_price_cents: int | None, steam_original_cents: int | None, steam_discount_pct: int | None)`. The three `steam_*` fields come from `best_purchase_option`: `final_price_in_cents` (a string in the JSON, e.g. `"999"`), `original_price_in_cents` and `discount_pct`, both `null` when the item isn't discounted (verified live 2026-11-28).
  - `IncludedItem(kind: Literal["package", "bundle"], id: int, name: str, included_appids: list[int])`
  - `AppDetails(appid: int, name: str, dlc: list[int], metacritic: int | None)`
- Produces:
  - `class CircuitBreaker`, built as `CircuitBreaker(cooldown: float = 600, clock=time.monotonic)`, with `.check(service)`, which raises `SteamUnavailable(service, "temporarily disabled after a recent failure")`, plus `.trip(service)`.
  - `class SteamClient`, built as `SteamClient(cache: Cache, http: httpx2.Client | None = None, breaker: CircuitBreaker | None = None)`, with:
    - `.search(term: str, limit: int = 10) -> list[SearchItem]`
    - `.items(appids: list[int]) -> dict[int, StoreItem]`
    - `.included(packageids: list[int], bundleids: list[int]) -> dict[tuple[str, int], IncludedItem]`
    - `.query_discounted(tagids: list[int], count: int) -> list[int]`
    - `.appdetails(appid: int) -> AppDetails`
  - Request shapes are as verified in the spec's Constraints, with `country_code: "US"` and `language: "english"`. `items` sends `include_reviews`, `include_tag_count: 20` and `include_all_purchase_options`. `included` sends `include_included_items`. Review fields come from `reviews.summary_filtered`, and `metascore: ""` maps to `None`.
  - Every call goes through a single `_get_json(service, url, params) -> Any`. That helper checks the breaker; uses `follow_redirects=False`; treats a non-200, a redirect, a non-JSON body or a timeout as a trip followed by a raise; and validates with the model, where a `ValidationError` also trips the breaker and raises.

- [ ] **Step 1: Capture the fixtures live, then trim them** to the fields used. Commands:
  - storesearch: `curl -s "https://store.steampowered.com/api/storesearch/?term=hades&l=english&cc=US"`
  - GetItems for apps: the `input_json` with `ids: [{"appid":1145350},{"appid":1145360}]` and the four `include_*` flags.
  - GetItems for packages: `ids: [{"packageid":390036},{"bundleid":61368}]` with `include_included_items`.
  - Query: `only_discounted`, `include_games`, `released_only` and `tagids_must_match: [{"tagids":[1716]}]`, with `count` 5.
  - `appdetails?appids=1145350&cc=us&l=english`

  Use `jq` to drop unused fields, but keep `best_purchase_option`. If neither app is discounted on capture day, also capture one app that is (pick any ID from the Query fixture) so a discounted `best_purchase_option` is covered. These responses contain no personal data.
- [ ] **Step 2: Failing tests:**
  - Contract tests, one per service against its fixture: `test_contract_storesearch`, `test_contract_getitems_apps` (review_pct 95, tagids non-empty, an option with `bundleid` 61368, `steam_price_cents` an `int`; for the discounted app, `steam_original_cents > steam_price_cents` and `steam_discount_pct > 0`; for an undiscounted one, both `None`), `test_contract_getitems_included` (bundle 61368 includes 1145360), `test_contract_query`, `test_contract_appdetails` (dlc contains 2950840, metacritic 94).
  - Drift tests, parametrized over each service:
    - `test_html_body_raises_unavailable`
    - `test_redirect_raises_unavailable`: a 302 to the Steam home page, like today's `appreviews`.
    - `test_missing_field_raises_unavailable`
    - `test_timeout_raises_unavailable`
  - `test_breaker_skips_service_for_600s`: after one failure the next call makes no HTTP request; at 601 s it retries.
  - `test_breaker_is_per_service`
  - `test_results_cached`
- [ ] **Step 3: Run** `uv run pytest tests/test_steam.py -v`. Expected: FAIL.
- [ ] **Step 4: Implement** `steam.py`.
- [ ] **Step 5: Run** the tests. Expected: PASS.
- [ ] **Step 6: Commit:** `feat: Steam store client with strict parsing and circuit breaker`

### Task 8: Game input parsing, resolution and app context

**Files:** Create `src/ggdeals_mcp_lobster/gameref.py`, `src/ggdeals_mcp_lobster/resolve.py`, `src/ggdeals_mcp_lobster/context.py`, `tests/test_gameref.py`, `tests/test_resolve.py`, `tests/test_context.py`

**Interfaces:**
- Consumes: `SteamClient.search`, `IdType`, `find_api_key`, `Cache`, `QuotaLedger`, `GGDealsClient`.
- Produces:
  - `@dataclass(frozen=True) class GameRef: kind: Literal["app", "sub", "bundle", "slug", "title"]; value: str; raw: str`.
  - `parse_game(raw: str) -> GameRef`, per the spec's "Game input" table. Rules, in order (case-insensitive, whitespace trimmed; an empty string raises `ToolError("NOT_FOUND", "give a game: a Steam app ID, Steam store URL, sub:/bundle:/slug: value, GG.deals game URL, or title")`):
    1. All digits → `app`.
    2. `sub:<digits>`, `bundle:<digits>`, `slug:<slug>` → that kind.
    3. A URL (scheme `http(s)://` optional, `www.` optional) on `store.steampowered.com` whose path matches `^/(agecheck/)?(app|sub|bundle)/(\d+)(/|$)` → that kind and ID. Query strings, fragments, locale and title segments after the ID are ignored.
    4. A URL (same scheme and `www.` rules) on `gg.deals` whose path matches `^/game/([a-z0-9-]+)/?` → `slug`.
    5. Anything else (including other URLs and `gg.deals/pack/...`) → `title` with the raw text.
  - `@dataclass class ResolvedGame: id_type: IdType; id: str; appid: int | None; matched_by: Literal["id", "url", "slug", "title"]; resolved_from: str`. `resolved_from` always echoes the reading, e.g. `'title "hades 2" → Hades II (app 1145350)'` or `'Steam URL → sub 7877'`.
  - `resolve(ref: GameRef, steam: SteamClient) -> ResolvedGame`. `app`/`sub`/`bundle`/`slug` never call Steam. `appid` is set only for `app` (and for `title` once resolved).
  - `confirm_appid(title: str, steam: SteamClient) -> int | None`, which returns the appid only for an exact case-insensitive match and swallows `SteamUnavailable` as `None`.
  - Title rules: take the first exact case-insensitive name match among the search items, otherwise the first `type == "app"` item. If there is none, raise `NOT_FOUND`. If Steam is unavailable, raise `ToolError("STEAM_UNAVAILABLE", "title search is unavailable right now; pass a Steam app ID, Steam URL or GG.deals slug instead")`.
  - `@dataclass class AppContext: steam: SteamClient; cache: Cache; quota: QuotaLedger; key: KeyLookup; _gg: GGDealsClient | None` (Task 9 adds `owned`), with the property `.gg -> GGDealsClient`. When there is no key, `.gg` raises `ToolError("MISSING_API_KEY", <setup text naming the keyring command, GGDEALS_API_KEY and key.user_env_path>)`.
  - `build_context() -> AppContext`

- [ ] **Step 1: Failing tests:**
  - `test_parse_game_table`: parametrized `(raw, kind, value)`:
    - `"620"` → app 620; `"sub:7877"` → sub; `"BUNDLE:234"` → bundle 234; `"slug:portal-2"` → slug
    - `"https://store.steampowered.com/app/620/Portal_2/?snr=1_7"` → app 620; `"store.steampowered.com/sub/7877"` (no scheme) → sub 7877; `"http://www.store.steampowered.com/bundle/234/"` → bundle 234; `"https://store.steampowered.com/agecheck/app/620/"` → app 620
    - `"https://store.steampowered.com/ap/620/"` → title (never a wrong ID); `"https://gg.deals/game/portal-2/"` → slug portal-2; `"https://gg.deals/pack/portal-bundle/"` → title; `"Portal 2"` → title
  - `test_parse_game_empty_is_not_found`
  - `test_title_prefers_exact_name_over_first_result`: the search fixture lists the OST before the game, the input is "Hades II", and the result is 1145350.
  - `test_title_falls_back_to_first_app_item_and_echoes`
  - `test_ids_urls_and_slugs_pass_through_without_steam`: a Steam stub that raises on any call; app, sub, bundle and slug refs all resolve, with `matched_by` `"id"`, `"url"` or `"slug"`.
  - `test_title_when_steam_down_suggests_ids`
  - `test_confirm_appid_requires_exact_match`
  - `test_missing_key_error_names_setup_paths`: the message contains `keyring set ggdeals-mcp-lobster api_key` and `GGDEALS_API_KEY`, and contains no key.
- [ ] **Step 2: Run** `uv run pytest tests/test_gameref.py tests/test_resolve.py tests/test_context.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: game input parsing, resolution and app context`

### Task 9: Playnite owned-games source

**Files:** Create `src/ggdeals_mcp_lobster/owned.py`, `tests/test_owned.py`, `tests/fixtures/playnite/{games_page1.json, games_page2.json, details.json}`. Modify `src/ggdeals_mcp_lobster/context.py` (add `owned: OwnedSource` to `AppContext`; `build_context` builds it from `find_setting("PLAYNITE_BRIDGE_URL")` and `find_playnite_token()`), `tests/test_context.py`.

The Bridge's shape was checked against a live library on 2026-11-28; the spec's "Playnite Bridge" constraint records it. Fixtures use our own illustrative values in that shape.

**Interfaces:**
- Consumes: `Cache`, `KeyLookup`, `redact_text`.
- Produces:
  - Constants: `STEAM_LIBRARY_PLUGIN = "cb91dfc9-b977-43bf-8e70-55f46e410fab"`, `HUMBLE_KEYS_PLUGIN = "62ac4052-e08a-4a1a-b70a-c2c0c3673bb9"`, `FAMILY_SOURCES = {"Steam Family Sharing", "Steam Family Group"}`, `DETAIL_SOURCES = {"Steam"} | FAMILY_SOURCES`, `HUMBLE_KEY_LABEL = "Humble (Steam key, may be unredeemed)"`, `LIST_TTL = 43200`, `STALE_MAX = 604800`, `DETAIL_WORKERS = 8`.
  - `normalize_title(t: str) -> str`: Unicode NFKC, drop `™`, `®` and `©`, map curly quotes and apostrophes to straight ones, case-fold, collapse whitespace. Nothing else (no edition-suffix stripping), per the spec's no-near-miss rule.
  - `Kind = Literal["owned_on_steam", "family_shared", "elsewhere", "ignore"]`
  - `classify(source: str, detail: dict | None) -> tuple[Kind, int | None, str | None]`, returning (kind, Steam app ID, label for `owned_elsewhere`):
    - source `Steam` + `pluginId == STEAM_LIBRARY_PLUGIN` → `("owned_on_steam", int(gameId), None)`.
    - source `Steam` + `pluginId == HUMBLE_KEYS_PLUGIN` → `("elsewhere", <app ID from the first store.steampowered.com/app/<id> link, or None>, HUMBLE_KEY_LABEL)`.
    - source `Steam` with any other plugin, or a non-numeric `gameId` from SteamLibrary → `("elsewhere", None, "Steam (unrecognized entry)")`.
    - source in `FAMILY_SOURCES` → `("family_shared", int(gameId) if numeric else None, None)`.
    - a month-named source (`^(January|February|March|April|May|June|July|August|September|October|November|December) \d{4}$`) → `("ignore", None, None)`.
    - any other source → `("elsewhere", None, source)`; no detail needed.
  - `@dataclass(frozen=True) class OwnedFlags: owned_on_steam: bool; family_shared: bool; owned_elsewhere: list[str]`. Serialized as `{owned_on_steam, family_shared, owned_elsewhere, per: "Playnite"}`.
  - `@dataclass class OwnedList: steam_appids: set[int]; steam_titles: set[str]; family_appids: set[int]; family_titles: set[str]; elsewhere_by_appid: dict[int, list[str]]; elsewhere_by_title: dict[str, list[str]]; fetched_at: float; stale: bool`
  - `@dataclass class OwnedStatus: configured: bool; loading: bool; progress: tuple[int, int] | None; reachable: bool | None; steam_count: int | None; family_count: int | None; elsewhere_count: int | None; age_seconds: int | None; error: str | None`
  - `class OwnedSource`, built as `OwnedSource(url: str | None, token: KeyLookup, cache: Cache, http: httpx2.Client | None = None, clock=time.time)`, with:
    - `.configured -> bool`: `url` set and a token found.
    - `.load(force: bool = False) -> OwnedList | None`: `None` when not configured. Blocking. Within `LIST_TTL` and without `force`, returns the cached list. Otherwise:
      1. Lists `GET {url}/api/games?hidden=true&limit=5000&offset=N` with `Authorization: Bearer <token>`, paging until `offset + len(games) >= total`.
      2. For each game whose `source` is in `DETAIL_SOURCES` and whose `(id, source)` is not in the detail cache (`("playnite", "detail", "-", id)`, no TTL, value `{source, kind, appid, label}`), fetches `GET {url}/api/games/{id}` with `DETAIL_WORKERS` threads and caches the classification only.
      3. Drops cached details for GUIDs no longer listed, builds the `OwnedList`, caches it under `("playnite", "owned", "-", "list")`.
      - A failure (non-200, timeout, bad JSON) falls back to the cached list if it is under `STALE_MAX` old (`stale=True`); otherwise it raises `OwnedUnavailable(reason)` with a redacted reason. Failed detail fetches leave that GUID out of the cache, so the next read retries it.
    - `.start_background_load(force: bool = False) -> bool`: starts `load` on a daemon thread unless one is running; returns whether it started. Progress (`done`, `total` detail fetches) is visible through `status()`.
    - `.current() -> OwnedList | None`: the last built list (memory or cache) without any HTTP; `None` if none yet.
    - `.flags(appid: int | None, title: str | None) -> OwnedFlags | None`: from `current()`; `None` when not configured or no list yet. An app ID, when given, is authoritative for the Steam and family sets; titles are used only when `appid is None`. `owned_elsewhere` checks `elsewhere_by_appid` (Humble Steam keys with a link) and `elsewhere_by_title`.
    - `.status() -> OwnedStatus`
  - `class OwnedUnavailable(Exception)` with `.reason: str`.
  - Only classifications, sets and maps are cached, never a URL, the token or a raw response.

- [ ] **Step 1: Write the fixtures.** `games_page1.json`: `total: 6`, five games: a SteamLibrary Steam game (source `Steam`), a Humble key (source `Steam`), an Epic game titled `"Hades"`, a `Steam Family Sharing` game, and a `"April 2024"` game. `games_page2.json`: one hidden SteamLibrary game. `details.json`: a map from GUID to detail documents: SteamLibrary `gameId: "620"`; Humble key `gameId: "portal2_examplebundle_steam_AbC123"` with link `https://store.steampowered.com/app/400`; family `gameId: "977950"`; the hidden game `gameId: "247120"`.
- [ ] **Step 2: Failing tests:**
  - `test_not_configured_returns_none_and_no_http`: no URL; a transport that fails on any request is never called.
  - `test_pages_until_total`: two list requests (`offset=0`, then `offset=5`), both with `hidden=true`.
  - `test_details_only_for_steam_family_sources`: detail requests go to exactly the four Steam/family GUIDs; none for Epic or the month source.
  - `test_classify_table`: parametrized over `classify` for each fixture row, plus a SteamLibrary entry with a non-numeric `gameId` → `"Steam (unrecognized entry)"`.
  - `test_normalize_title_symbols`: `normalize_title("Tom Clancy's Rainbow Six® Siege") == normalize_title("Tom Clancy’s Rainbow Six Siege")`, and `"Hades II"` stays distinct from `"Hades"`.
  - `test_flags`: app 620 → `owned_on_steam`; 247120 (hidden) → `owned_on_steam`; 977950 → `family_shared` only; 400 → `owned_elsewhere == [HUMBLE_KEY_LABEL]`; title `"hades"` → `owned_elsewhere == ["Epic"]`; title `"Hades II"` → nothing; `flags(None, "PORTAL  2")` → `owned_on_steam` via `steam_titles`; `flags(4000, <title of 620>)` → not owned on Steam (the app ID wins); the April 2024 game's title → nothing.
  - `test_incremental_details`: a second `load(force=True)` after adding one GUID to page 1 fetches details for that GUID only; removing a GUID drops it from the sets.
  - `test_source_change_refetches_detail`
  - `test_cache_ttl_and_force_refresh`: a second `load()` within 43200 s makes no request; `load(force=True)` lists again.
  - `test_unreachable_uses_stale_cache_then_errors`: with a cached list 1 day old and a failing transport, `stale=True`; at 8 days, `OwnedUnavailable`.
  - `test_background_load_progress`: with a transport that blocks until released, `start_background_load()` returns `True`, a second call returns `False`, `status().loading is True` with a progress tuple, and `flags()` returns `None` until the thread finishes.
  - `test_token_never_leaks`: the token `"PNTOKEN"`, a 401 response and a `httpx2.ConnectError` whose message carries the Authorization header text. `"PNTOKEN"` is absent from `OwnedUnavailable.reason`, from captured log records, from `status()` and from the SQLite file bytes (including `-wal`).
  - `test_status_reports_counts_and_age`
  - `test_context_without_playnite_settings_is_unconfigured` (in `test_context.py`): no URL in env or `.env` → `ctx.owned.configured is False`.
- [ ] **Step 3: Run** `uv run pytest tests/test_owned.py tests/test_context.py -v`. Expected: FAIL.
- [ ] **Step 4: Implement** `owned.py` with a 10 s timeout and `follow_redirects=False`; detail fetches use a `concurrent.futures.ThreadPoolExecutor(max_workers=DETAIL_WORKERS)` sharing one `httpx2.Client`.
- [ ] **Step 5: Run** the tests. Expected: PASS.
- [ ] **Step 6: Commit:** `feat: optional Playnite owned-games source`

### Task 10: Bundle arithmetic

**Files:** Create `src/ggdeals_mcp_lobster/bundles_math.py`, `tests/test_bundles_math.py`

**Interfaces:**
- Consumes: `Bundle`, `BundleTier`, `BundleTierGame`.
- Produces:
  - `BundleStatus = Literal["active", "upcoming", "ended"]`
  - `bundle_status(b: Bundle, now: datetime) -> BundleStatus`: `upcoming` when `date_from > now`; `ended` when `date_to` is set and `<= now`; otherwise `active` (including `date_to is None`). `now` must be timezone-aware UTC.
  - `is_active(b, now) -> bool` = `bundle_status(b, now) == "active"`.
  - `ordered_tiers(b) -> list[BundleTier]`, sorted by price ascending.
  - `tier_games(b, i: int) -> list[BundleTierGame]`: for standard bundles, the union of the games in `ordered_tiers[0..i]`, deduplicated by URL; for "build your own" bundles, the tier's own list.
  - `per_game_cost(b, i) -> Decimal | None`: price ÷ `games_count` for "build your own", otherwise price ÷ `len(tier_games)`. `None` if there are zero games. Quantize to `Decimal("0.01")`.
  - `cheapest_tier_with(b, game_url: str) -> int | None`
  - `slug_from_url(url: str) -> str | None`: extracts `<slug>` from `https://gg.deals/game/<slug>/` only. `/pack/` and other paths return `None`.

- [ ] **Step 1: Failing tests:**
  - `test_active_window`: `date_to` of `None` counts as active; a future `date_from` is `upcoming`; a past `date_to` is `ended`.
  - `test_bundle_status_is_utc`: `dateFrom "2026-12-01 03:00:00"` with `now = 2026-11-30 22:00 America/Chicago` (04:00 UTC on Dec 1) is `active`, not `upcoming`; a naive `now` raises `ValueError`.
  - `test_union_rule_cumulative_and_additive_agree`: the same bundle written once with cumulative lists and once with additive lists gives the same `tier_games` for every tier.
  - `test_byo_tier_uses_own_list_and_count`
  - `test_per_game_cost`
  - `test_per_game_cost_zero_games_is_none`
  - `test_cheapest_tier_with`
  - `test_slug_from_url_game_only`
- [ ] **Step 2: Run** `uv run pytest tests/test_bundles_math.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: bundle tier arithmetic`

### Task 11: Price workflows (verdict, good price, list, raw lookups, ratings)

**Files:** Create `src/ggdeals_mcp_lobster/workflows/{__init__,ratings,verdict}.py`, `tests/test_wf_verdict.py`

**Interfaces:**
- Consumes: `AppContext` (including `ctx.owned`), `parse_game`, `resolve`, `confirm_appid`, `GGDealsClient.prices` and `.bundles`, `pricing.*`, `SteamClient.items` and `.appdetails`, `OwnedSource.flags`, `OwnedUnavailable`.
- Produces (every function returns a plain `dict` ready for MCP, with Decimals serialized as strings and a `meta` key):
  - `ratings_for(ctx, appid: int | None) -> dict` returns `{review_pct, review_count, review_label, metacritic, rating_unavailable: str | None}`.
    - On `SteamUnavailable`, the values are `None` and `rating_unavailable` is `e.user_message("review data")`.
    - When `appid` is `None`, `rating_unavailable` is `"no confirmed Steam match for slug"`, or `"ratings need a single Steam app; this is a sub/bundle"` for sub and bundle inputs.
  - `steam_price_for(ctx, appid: int | None) -> dict | None` returns `{price, original_price, discount_pct, label: "Steam store price (not used for the verdict)"}` from the `StoreItem` already fetched for ratings (no extra Steam call), with cents converted to `Decimal` dollars; `None` when there is no appid or Steam is unavailable.
  - `owned_for(ctx, appid, title) -> dict | None`: `OwnedFlags` serialized; `{owned_unavailable: "owned list still loading (n of m)"}` while the first read runs; `{owned_unavailable: <reason>}` after `OwnedUnavailable`; `None` when Playnite is not configured. Never blocks on Playnite.
  - `deal_verdict(ctx, ref: GameRef, near_pct: Decimal = DEFAULT_NEAR_PCT) -> dict` returns `{game: {title, url, resolved_from, matched_by}, currency, channels: {retail: {...}, keyshop: {...}}, best: {channel, price} | None, keyshop_note, ratings, steam_price, owned, meta}`. `steam_price` and `owned` are omitted when `None`.
  - `is_good_price(ctx, ref, price: Decimal, channel: Channel) -> dict` returns `{game, channel, your_price, historical_low, pct_above_low, verdict, meta}`. A `None` low gives `verdict: "no_data"`.
  - `price_check_list(ctx, refs: list[GameRef], channel: ChannelChoice = "either", near_pct=…, exclude_owned: bool = False) -> dict` returns `{results: [...sorted by sort_key, each with matched_by and owned], unpriced: [...], excluded_owned: [...], total_best: str, meta}`.
    - It groups app, sub, bundle and slug IDs into one `prices` call per ID type.
    - With `exclude_owned`, games `owned_on_steam` move to `excluded_owned` and are left out of `total_best`; `owned_elsewhere` games stay in `results`, flagged. Owned app IDs are dropped before pricing, so they spend no records. If Playnite is not configured, the flag is ignored and the result carries `owned_unavailable: "Playnite not configured"`.
    - Titles are resolved first. A failed title resolution goes in `unpriced` with its reason; it does not fail the whole list.
  - `lookup_prices(ctx, id_type: IdType, ids: list[str]) -> dict` and `lookup_bundles(ctx, id_type, ids) -> dict` pass results through, with `meta`.
  - `KEYSHOP_NOTE = "Keyshops are third-party key resellers (grey market). US redeemability relies on GG.deals' US region filter."`

- [ ] **Step 1: Failing tests** (`mock_http` for GG.deals plus Steam fixtures):
  - `test_verdict_shows_both_channels_and_best`
  - `test_verdict_survives_steam_outage`: GetItems returns HTML; prices are still present and `ratings.rating_unavailable` mentions "review data".
  - `test_slug_without_exact_match_has_no_ratings`
  - `test_null_game_is_not_found`: `ToolError("NOT_FOUND")`.
  - `test_is_good_price_compares_to_channel_low`
  - `test_list_sorts_by_channel_choice_and_reports_unpriced`
  - `test_list_mixed_appids_and_slugs_one_call_each`
  - `test_list_quota_short_marks_unpriced_and_limited`
  - `test_no_decimal_floats_in_output`: walk the dict and assert no value is a `float`.
  - `test_verdict_includes_steam_price_without_affecting_verdict`: Steam shows 4.99 (50% off 9.99) while GG.deals retail is 9.99 at a low of 2.50; the verdict is still `above`, and `steam_price` has `price "4.99"`, `original_price "9.99"`, `discount_pct 50`.
  - `test_verdict_sub_input_has_no_ratings_but_prices`: `sub:7877` prices via `by-steam-sub-id` and explains why ratings are absent.
  - `test_list_ids_match_exactly_without_steam_search`: a list of app IDs makes no storesearch request and every result has `matched_by: "id"`.
  - `test_list_exclude_owned_spends_no_records_on_owned`: with Playnite owning 620, `exclude_owned=True` sends `ids=` without 620 and lists it in `excluded_owned`; an Epic-owned title stays, flagged `owned_elsewhere`.
  - `test_list_exclude_owned_without_playnite_is_noted`
- [ ] **Step 2: Run** `uv run pytest tests/test_wf_verdict.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Merge `meta` across multiple client calls by summing the counts, taking the latest `quota_remaining`, and OR-ing `quota_limited`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: verdict, good-price, list and raw lookup workflows`

### Task 12: Bundle workflows

**Files:** Create `src/ggdeals_mcp_lobster/workflows/bundles.py`, `tests/test_wf_bundles.py`

**Interfaces:**
- Consumes: `GGDealsClient.bundles`, `.prices`, `.all_active` and `.active_page`; `bundles_math.*`; `pricing.best_price`; `resolve`; `OwnedSource.flags`.
- Produces:
  - `bundle_check(ctx, ref, channel: ChannelChoice = "either", now: datetime | None = None) -> dict` returns `{game, active: [{bundle, end_status, cheapest_tier_price, cheapest_tier_index, per_game_cost, ends, owned_in_tier, vs_standalone: {standalone_channel, standalone_price, saving}}], upcoming: [{bundle, starts, cheapest_tier_price}], history: {count, last_seen, cheapest_tier_ever}, meta}`. The standalone price is the best price in `channel`; `"either"` uses `best_price`.
    - `end_status`: `"scheduled"` when `date_to` is set. When `date_to is None`, call `all_active()` once per tool call (only if such a bundle exists) and match by case-insensitive title: found → `"active"`, not found → `"possibly_ended"` (still listed). If `all_active()` raises `RATE_LIMITED` or `QUOTA_INSUFFICIENT`, or comes back `quota_limited`, use `"end_unknown"` and do not fail the tool.
    - `owned_in_tier`: `{owned_on_steam: n, of: m}` counting the tier's games by exact title against `ctx.owned` (GG.deals bundle games carry no Steam app ID); omitted when Playnite is not configured.
  - `bundles_ending_soon(ctx, days: int = 7, max_tier_price: Decimal | None = None, now=None) -> dict` returns `{bundles: [{title, url, ends, cheapest_tier_price, game_count, currency}], meta}`, sorted by `ends`.
  - `evaluate_bundle(ctx, title: str | None = None, page_token: str | None = None, max_records: int = 60, now=None) -> dict` returns `{bundle, tiers: [{index, price, games_count, game_count, value_sum, unpriced_games, discount_pct, unowned_value_sum, unowned_discount_pct, owned_games}], meta}`. The `unowned_*` and `owned_games` fields appear only when Playnite is configured, and leave out only games owned on Steam (matched by exact title); owned-elsewhere games still count.
    - The bundle is matched case-insensitively against active bundle titles. Zero matches → `NOT_FOUND`; more than one → `NOT_FOUND` listing the candidates.
    - Games are priced by `slug_from_url`. Games with no slug, or past `max_records`, are listed in `unpriced_games` and never counted as 0.
    - `discount_pct = (1 − price / value_sum) × 100`, and `None` when `value_sum` is 0 or there are no priced games.

- [ ] **Step 1: Failing tests:**
  - `test_bundle_check_active_vs_history`
  - `test_bundle_check_compares_with_standalone_best`
  - `test_ending_soon_filters_window_and_price`
  - `test_ending_soon_spends_one_record_per_page`
  - `test_evaluate_bundle_value_and_discount`
  - `test_evaluate_bundle_respects_max_records`
  - `test_evaluate_bundle_ambiguous_title_lists_candidates`
  - `test_evaluate_bundle_never_returns_pagination_url`: `"FAKEKEY"` does not appear in `json.dumps(result)`.
  - `test_bundle_check_lists_upcoming_separately`
  - `test_bundle_check_null_end_crosscheck`: one `dateTo: null` bundle present in `bundles/active/` → `"active"`, another absent → `"possibly_ended"`; `all_active()` runs once for both.
  - `test_bundle_check_no_crosscheck_when_all_dated`: no `bundles/active/` request at all.
  - `test_bundle_check_crosscheck_quota_short_is_end_unknown`
  - `test_bundle_check_owned_in_tier`
  - `test_evaluate_bundle_unowned_value`: a tier of 3 games worth 30.00 with one owned on Steam (10.00) gives `unowned_value_sum == "20.00"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_wf_bundles.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: bundle check, evaluator and ending-soon workflows`

### Task 13: Steam-backed workflows (find, editions, similar)

**Files:** Create `src/ggdeals_mcp_lobster/workflows/{discovery,editions}.py`, `tests/test_wf_discovery.py`, `tests/test_wf_editions.py`

**Interfaces:**
- Consumes: `SteamClient.search`, `.items`, `.included`, `.query_discounted` and `.appdetails`; `GGDealsClient.prices`; `pricing.*`; `ratings_for`; `resolve` and `confirm_appid`.
- Produces:
  - `find_game(ctx, title: str, limit: int = 10) -> dict` returns `{matches: [{appid, name, type, steam_price, metacritic, windows}], meta}`. On `SteamUnavailable` it raises `ToolError("STEAM_UNAVAILABLE", e.user_message("title search"))`.
  - `edition_value(ctx, ref, max_records: int = 30) -> dict` returns `{game, options: [{kind, id, name, best: {channel, price} | None, contents: [{appid, name, best | None}], contents_sum, unpriced_contents, cheaper_than_contents: bool | None}], dlc: [{appid, best}], meta}`.
    - It needs an appid; a slug without a confirmed appid, or a sub/bundle input, raises `NOT_FOUND` with that reason.
    - Prices come from `prices("sub")`, `prices("bundle")` and `prices("app")`. The record cap applies across all three, in that order.
    - `cheaper_than_contents` is `None` if any content is unpriced.
    - If any Steam call fails, raise `STEAM_UNAVAILABLE` naming the service.
  - `similar_deals(ctx, ref, channel: ChannelChoice = "either", near_pct=DEFAULT_NEAR_PCT, min_review_pct: int | None = None, min_reviews: int | None = None, max_price: Decimal | None = None, limit: int = 10, max_records: int = 50, exclude_owned: bool = True) -> dict` returns `{seed, tags_used, results: [{appid, title, url, qualifying_channels, channels, best, ratings, owned}], considered, excluded_no_rating, excluded_owned_count, meta}`.
    - Tag query (ruling 2026-11-28, Task 7 review): `query_discounted` requires ALL given tags (Steam ANDs separate tag groups). Query with the seed's top 3 tagids; if that returns fewer than `max_records + 1` candidates, re-query with the top 2, then the top 1, merging results in that order (no duplicates). Report `tags_used` as the tag set of the last query that ran. Rank candidates first by how many of the seed's top 5 tags they share (from `items` tagids), then by the sort below. Steam queries spend no GG.deals records.
    - Query `count = max_records + 1` per query, drop the seed itself and (with `exclude_owned` and Playnite configured) every `owned_on_steam` appid **before pricing**, then price at most `max_records` app IDs.
    - A `sub`/`bundle` seed raises `NOT_FOUND` ("similar_deals needs a single Steam app").
    - Filter by `qualifying_channels(…, channel)` being non-empty, `max_price` against the best qualifying channel's current price, and the ratings floors.
    - Sort by `sort_key`, then `review_pct` descending.
    - Steam unavailable → `STEAM_UNAVAILABLE`. If a rating filter is given and ratings are unavailable for a candidate, exclude it and count it in `excluded_no_rating`.

- [ ] **Step 1: Failing tests:**
  - `test_find_game_lists_matches`
  - `test_find_game_steam_down`
  - `test_edition_flags_bundle_cheaper_than_contents`: bundle 61368 priced below the sum of 1145350 and 1145360.
  - `test_edition_unpriced_content_gives_none_not_false`
  - `test_edition_respects_max_records`
  - `test_edition_slug_without_appid_not_found`
  - `test_similar_filters_by_channel_and_rating`
  - `test_similar_excludes_seed_and_caps_records`
  - `test_similar_rating_filter_without_ratings_excludes_and_counts`
  - `test_similar_steam_down_is_steam_unavailable`
  - `test_similar_relaxes_tags_visibly`: 3-tag query returns 2 candidates, 2-tag query returns more; `tags_used` shows 2 tags; candidates sharing more seed tags rank first.
  - `test_similar_excludes_owned_before_pricing`: owned candidates never appear in the `ids=` sent to GG.deals, and `excluded_owned_count` counts them.
- [ ] **Step 2: Run** `uv run pytest tests/test_wf_discovery.py tests/test_wf_editions.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: find, edition value and similar-deals workflows`

### Task 14: MCP server, status tool and entry point

**Files:** Create `src/ggdeals_mcp_lobster/server.py`, `src/ggdeals_mcp_lobster/workflows/status.py`, `tests/test_server.py`. Modify `src/ggdeals_mcp_lobster/__main__.py`.

**Interfaces:**
- Consumes: every workflow, `build_context`, `parse_game`, `ToolError` (ours, from `errors.py`; the SDK also has a `ToolError`, so import ours by module path), `OwnedSource.load` and `.status`.
- Produces:
  - `status(ctx) -> dict` returns `{key_configured: bool, key_source: KeySource | None, user_env_path, quota: QuotaSnapshot fields, cache_path, cache_size_bytes, region: "us", playnite: OwnedStatus fields, meta}`. It never includes the key or the Playnite token. It does not contact Playnite; `reachable` and `progress` reflect the current or last load.
  - `refresh_owned(ctx) -> dict` calls `ctx.owned.start_background_load(force=True)` and returns at once with `{started: bool, playnite: OwnedStatus fields, meta}`; not configured → `{playnite: {configured: false, ...}, note: "Set PLAYNITE_BRIDGE_URL and the playnite_token keyring entry to enable owned-game filtering"}`.
  - `create_server(ctx: AppContext) -> MCPServer`, named `"ggdeals-mcp-lobster"`, with `instructions` stating: prices come from GG.deals in USD; both channels are shown; keyshops are grey market; null means unknown, never free; Steam provides only ratings and discovery; never ask the user for the API key in chat.
  - `run_stdio() -> None`, which builds the context, calls `install_log_redaction([key, playnite_token])` with whichever secrets were found, calls `ctx.owned.start_background_load()` when Playnite is configured, then `create_server(ctx).run("stdio")` (transport options go on `run()` in `mcp` 2.x, not the constructor).
  - Thirteen tools. `game` is one string parsed with `parse_game` (the spec's "Game input" table); the tool description lists the accepted forms.
    - `find_game(title, limit)`
    - `deal_verdict(game, near_pct?)`
    - `bundle_check(game, channel?)`
    - `edition_value(game, max_records?)`
    - `similar_deals(game, channel?, near_pct?, min_review_pct?, min_reviews?, max_price?, limit?, max_records?, exclude_owned?=true)`
    - `evaluate_bundle(title?, page_token?, max_records?)`
    - `bundles_ending_soon(days?, max_tier_price?)`
    - `price_check_list(games: list[str], channel?, near_pct?, exclude_owned?=false)`; its description tells the agent to pass Steam app IDs when another server supplied them
    - `is_good_price(game, price, channel)`
    - `status()`
    - `refresh_owned()`
    - `lookup_prices(id_type, ids)`
    - `lookup_bundles(id_type, ids)`
  - Prices and percentages cross the boundary as strings or numbers and are converted to `Decimal` inside the server.
  - Annotations use the 2.x snake_case fields: every tool gets `ToolAnnotations(read_only_hint=True, open_world_hint=True)`; `status` gets `open_world_hint=False`. `refresh_owned` is read-only too (it only re-reads Playnite).
  - A `ToolError` becomes a returned `CallToolResult(is_error=True, content=[TextContent(text=json.dumps(err.to_dict()))])`. Do not raise `MCPError` for these: in 2.x it becomes a JSON-RPC error the model never sees. Any other exception becomes the same shape with `UPSTREAM_ERROR` and the message run through `redact_text` with both secrets (API key and Playnite token).

- [ ] **Step 1: Failing tests,** using the in-process client `async with mcp.client.Client(server) as client:` (the 1.x `create_connected_server_and_client_session` helper was removed in 2.x):
  - `test_lists_thirteen_tools_with_readonly_annotations`
  - `test_game_param_accepts_url_and_prefix_forms`: `deal_verdict(game="https://store.steampowered.com/app/620/")` and `deal_verdict(game="sub:7877")` hit the matching GG.deals endpoints.
  - `test_status_and_errors_never_contain_playnite_token`
  - `test_status_never_contains_key`: the context uses the key `"FAKEKEY"`.
  - `test_missing_key_tool_returns_structured_error`
  - `test_tool_error_is_error_result_with_json_body`: `result.is_error` is true and `json.loads(result.content[0].text)["code"]` is the code.
  - `test_unexpected_exception_is_redacted`
  - `test_deal_verdict_end_to_end` (`mock_http`)
  - `test_main_module_exposes_main`
- [ ] **Step 2: Run** `uv run pytest tests/test_server.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite with `uv run pytest -v && uv run ruff check . && uv run ruff format --check .`. Expected: all pass.
- [ ] **Step 5: Smoke-test the stdio server:**
  - `uv run python -c "from ggdeals_mcp_lobster.server import create_server"` exits 0.
  - `uv run ggdeals-mcp-lobster < /dev/null` exits cleanly at end of input, with nothing on stdout except MCP framing.
- [ ] **Step 6: Commit:** `feat: MCP server with thirteen tools and status`

### Task 15: README, CI, live checks, CLAUDE.md

**Files:** Create `README.md`, `.github/workflows/ci.yml`, `.github/workflows/steam-live.yml`, `tests/test_live.py`. Modify `CLAUDE.md`.

**Interfaces:**
- Consumes: the entire package. Produces no code interfaces.

- [ ] **Step 1: `tests/test_live.py`:**
  - `@pytest.mark.live test_live_prices_us`: skipped without `GGDEALS_API_KEY`. Prices app 1145350, asserts `currency == "USD"`, and prints `x-ratelimit-reset` to record its unit.
  - `@pytest.mark.live test_live_active_bundle_tiers`: prints, for one standard bundle, whether the tier lists are cumulative.
  - `@pytest.mark.steam_live`: one test per Steam service, running the same assertions as the contract tests against live responses.
- [ ] **Step 2: Run** `uv run pytest -m steam_live -v`. Expected: PASS. A failure here means Steam changed; fix the parser before going on.
- [ ] **Step 3: `ci.yml`:** on push and PR, a matrix of `os: [ubuntu-latest, windows-latest, macos-latest]` × `python: ["3.11", "3.15"]`.
  - Job **uv:** `uv sync --all-extras`, `uv run ruff check .`, `uv run pytest`.
  - Job **pip:** `python -m pip install .[dev]` followed by `pytest`.
  - **`steam-live.yml`:** `schedule: cron "0 6 * * 1"` plus `workflow_dispatch`, running `uv run pytest -m steam_live`.
- [ ] **Step 4: README.md.** It covers every item in the spec's "User documentation (README)" section:
  - **Install:** uvx first, then pipx and pip, with Claude Code and Claude Desktop config for each.
  - **Key setup:** the keyring command per install path, then the env var and `.env` fallbacks with their locations and the plain-text warning.
  - **The thirteen tools**, each with an example prompt.
  - **Game input:** the accepted forms (app ID, Steam store URL, `sub:`/`bundle:`/`slug:`, GG.deals game URL, title) and that every result says how the input was read.
  - **Limitations:** Steam/PC only, as a GG.deals API limit; US only, with the region-lock assumption; no wishlist filtering; owned-game filtering only through Playnite, and "owned per Playnite" is not proof of a license; keyshops are grey market; Steam endpoints are undocumented.
  - **Optional Playnite setup:** the Playnite Bridge add-on, `PLAYNITE_BRIDGE_URL`, `keyring set ggdeals-mcp-lobster playnite_token`, and a note to bind the Bridge to localhost where possible.
  - **Roadmap:** MCP Skills (once the extension leaves beta) and checking Steam ownership with Steam itself, in user terms, per the spec's "Roadmap" section.
  - **The Steam-dependency table,** in user terms.
  - **Quota and cache:** behaviour and locations.
  - **A "not affiliated with GG.deals or Valve" line.**
  - **A Documentation section** that points to `api-docs/` (the GG.deals API reference and `openapi.yaml`) and to `docs/superpowers/` (the design spec and plan).

  Run every command the README shows once before committing; for the key setup, use a dummy key and delete it afterwards.
- [ ] **Step 5: Update `CLAUDE.md`.** Replace the "Status: docs only" line with a Commands section listing the commands actually run: `uv sync`, `uv run pytest`, `uv run pytest tests/test_pricing.py::test_at_low_near_low_above -v`, `uv run pytest -m steam_live`, `uv run ruff check .`. Add a short Architecture section: clients → workflows → server, the boundary rules (redaction, quota, `Decimal`, Steam isolation), and where fixtures come from. Keep the existing Playnite and Roadmap lines.
- [ ] **Step 6: Commit:** `docs: README, CI matrix, weekly Steam contract check`

### Task 16: First live run (needs the user's key)

**Files:** Modify `README.md` (verification results) and the spec's "Key region" line if needed.

- [x] **Step 1 (done 2026-11-28, before implementation):** the key is in the keyring; a live check confirmed the reset-header unit (Unix seconds) and the tier-list form (mostly cumulative; the union rule stands). Once the code exists, run `uv run pytest -m live -s` to confirm the built client sees the same.
- [x] **Step 2 (done 2026-11-28):** region check passed; the API's US keyshop prices matched the website with the US region selected for 3 games. Keep `KEYSHOP_NOTE` and the README wording as written. Optional when the code exists: confirm whether `bundles/active/` pages count against the same quota as prices (see the spec's Quota rule) and, if they don't, relax the ledger.
- [ ] **Step 3: Playnite sanity check (the user's machine).** The field names and plugin IDs were verified on 2026-11-28, so this only confirms the built code. The user sets `PLAYNITE_BRIDGE_URL` and stores the token with `uv run keyring set ggdeals-mcp-lobster playnite_token`. Start the server, wait for `status` to show the first read finished, and check that `steam_count` is close to the number of SteamLibrary entries (2,277 visible plus hidden ones on 2026-11-28; Humble keys and family games must not be in it), and that `deal_verdict` on Portal 2 (app 620) reports `family_shared` rather than `owned_on_steam` if it is still only a Family Group entry.
- [ ] **Step 4: Commit:** `docs: record first live verification`
