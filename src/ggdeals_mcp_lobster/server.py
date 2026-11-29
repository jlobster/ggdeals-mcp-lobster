"""The MCP server: fourteen read-only tools over the workflows.

A failure the model should see is RETURNED as an is_error result. Raising
MCPError would become a JSON-RPC error that the model never sees.
"""

import json
import logging
import sys
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import WithJsonSchema

from .context import AppContext, build_context
from .errors import ToolError
from .gameref import GameRef, parse_game
from .ggdeals import IdType
from .pricing import DEFAULT_NEAR_PCT, Channel, ChannelChoice
from .redact import install_log_redaction, redact_text
from .workflows import bundles, discovery, editions, verdict
from .workflows.status import refresh_owned as _refresh_owned
from .workflows.status import status as _status

logger = logging.getLogger(__name__)

SERVER_NAME = "ggdeals-mcp-lobster"
INSTRUCTIONS = (
    "Prices come from GG.deals in USD (US region only). Retail and keyshop "
    "channels are both shown, side by side. Keyshops are third-party key "
    "resellers (grey market). A null price means unknown, never free. Steam "
    "provides only ratings and discovery, never a price used for a verdict. "
    "Never ask the user for the API key or the Steam Web API key in chat; "
    "they are read from the OS keyring, an environment variable or a .env file."
)
GAME_FORMS = (
    "`game` is one string: a Steam app ID (620) or store URL "
    "(store.steampowered.com/app/620/...), `sub:<id>` or a /sub/ URL, "
    "`bundle:<id>` or a /bundle/ URL, `slug:<slug>` or a "
    "gg.deals/game/<slug>/ URL, or a title (resolved with Steam search; "
    "the result echoes how it was read)."
)
READ_ONLINE = ToolAnnotations(read_only_hint=True, open_world_hint=True)
READ_LOCAL = ToolAnnotations(read_only_hint=True, open_world_hint=False)

# Prices and fractions cross as numbers or strings. Typed Any (schema still says
# number or string) so pydantic cannot turn a JSON boolean into 1.0 before
# _decimal rejects it with a structured INVALID_INPUT.
Number = Annotated[Any, WithJsonSchema({"type": ["number", "string"]})]


# -- results ----------------------------------------------------------------


def _error_result(payload: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=json.dumps(payload))],
    )


def _ok_result(data: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data))],
        structured_content=data,
    )


def secrets_of(ctx: AppContext) -> list[str]:
    """The API key, Playnite token and Steam Web API key, whichever exist."""
    return ctx.secrets()


def _parse(ctx: AppContext, text: str) -> GameRef:
    """parse_game that also scrubs this install's secrets out of title text."""
    return parse_game(text, secrets_of(ctx))


def _run(
    ctx: AppContext, name: str, fn: Callable[[], dict[str, Any]]
) -> CallToolResult:
    try:
        return _ok_result(fn())
    except ToolError as err:
        return _error_result(err.to_dict())
    except Exception as exc:  # noqa: BLE001 - every failure reaches the model
        # Log the type only; the message may hold a URL or a secret.
        logger.warning("tool %s failed (%s)", name, type(exc).__name__)
        text = f"{type(exc).__name__}: {exc}"
        for secret in [None, *secrets_of(ctx)]:
            text = redact_text(text, secret)
        return _error_result(
            {"code": "UPSTREAM_ERROR", "message": text[:300], "reset_at": None}
        )


# -- boundary validation ----------------------------------------------------


def _invalid(message: str) -> ToolError:
    return ToolError("INVALID_INPUT", message)


def _decimal(
    value: Number | None, name: str, high: Decimal | None = None
) -> Decimal | None:
    """A finite Decimal in [0, high]; None passes through."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise _invalid(f"{name} must be a number")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise _invalid(f"{name} must be a number") from None
    if not number.is_finite():
        raise _invalid(f"{name} must be a finite number")
    if number < 0 or (high is not None and number > high):
        bound = "0 or more" if high is None else f"between 0 and {high}"
        raise _invalid(f"{name} must be {bound}")
    return number


def _required_decimal(value: Number, name: str) -> Decimal:
    """Like _decimal, but a missing (null) value is invalid."""
    number = _decimal(value, name)
    if number is None:
        raise _invalid(f"{name} is required")
    return number


def _fraction(value: Number | None, name: str) -> Decimal:
    number = _decimal(value, name, Decimal(1))
    return DEFAULT_NEAR_PCT if number is None else number


def _count(value: int | None, name: str) -> int | None:
    if value is not None and value < 0:
        raise _invalid(f"{name} must be 0 or more")
    return value


# -- the server -------------------------------------------------------------


def create_server(ctx: AppContext) -> MCPServer:
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)

    @server.tool(
        description=(
            "Search Steam by title and list matches: app ID, name, Steam price, "
            "Metacritic, platforms. Costs no GG.deals quota."
        ),
        annotations=READ_ONLINE,
    )
    def find_game(title: str, limit: int = 10) -> CallToolResult:
        def work() -> dict[str, Any]:
            return discovery.find_game(ctx, title, _count(limit, "limit") or 0)

        return _run(ctx, "find_game", work)

    @server.tool(
        description=(
            "Is this game at or near its historical low? Compares current vs low "
            "for retail and keyshop separately, with ratings and owned flags. "
            + GAME_FORMS
            + " near_pct is a fraction (default 0.10)."
        ),
        annotations=READ_ONLINE,
    )
    def deal_verdict(game: str, near_pct: Number | None = None) -> CallToolResult:
        def work() -> dict[str, Any]:
            pct = _fraction(near_pct, "near_pct")
            return verdict.deal_verdict(ctx, _parse(ctx, game), pct)

        return _run(ctx, "deal_verdict", work)

    @server.tool(
        description=(
            "Active and upcoming bundles that contain the game, the cheapest "
            "tier vs the standalone best price, and bundle history. " + GAME_FORMS
        ),
        annotations=READ_ONLINE,
    )
    def bundle_check(game: str, channel: ChannelChoice = "either") -> CallToolResult:
        return _run(
            ctx,
            "bundle_check",
            lambda: bundles.bundle_check(ctx, _parse(ctx, game), channel),
        )

    @server.tool(
        description=(
            "Every Steam purchase option for the game (editions, packages, "
            "bundles) priced against its contents; flags options cheaper than "
            "the sum of their parts. Needs a Steam app ID. " + GAME_FORMS
        ),
        annotations=READ_ONLINE,
    )
    def edition_value(game: str, max_records: int = 30) -> CallToolResult:
        def work() -> dict[str, Any]:
            cap = _count(max_records, "max_records") or 0
            return editions.edition_value(ctx, _parse(ctx, game), cap)

        return _run(ctx, "edition_value", work)

    @server.tool(
        description=(
            "Find discounted games similar to the seed (by Steam tags) that are "
            "at or near their historical low and pass the rating and price "
            "filters. Needs a Steam app ID. exclude_owned drops games owned on "
            "Steam (per Steam's owned list, else Playnite). " + GAME_FORMS
        ),
        annotations=READ_ONLINE,
    )
    def similar_deals(
        game: str,
        channel: ChannelChoice = "either",
        near_pct: Number | None = None,
        min_review_pct: int | None = None,
        min_reviews: int | None = None,
        max_price: Number | None = None,
        limit: int = 10,
        max_records: int = 50,
        exclude_owned: bool = True,
    ) -> CallToolResult:
        def work() -> dict[str, Any]:
            pct = _fraction(near_pct, "near_pct")
            ceiling = _decimal(max_price, "max_price")
            _count(min_review_pct, "min_review_pct")
            _count(min_reviews, "min_reviews")
            return discovery.similar_deals(
                ctx,
                _parse(ctx, game),
                channel,
                pct,
                min_review_pct,
                min_reviews,
                ceiling,
                _count(limit, "limit") or 0,
                _count(max_records, "max_records") or 0,
                exclude_owned,
            )

        return _run(ctx, "similar_deals", work)

    @server.tool(
        description=(
            "Value an active bundle: per tier, the sum of its games' best "
            "current prices vs the tier price. Pick the bundle by title; "
            "bundles_ending_soon lists titles. A tier with any unpriced game "
            "has no full value or discount, only the priced part."
        ),
        annotations=READ_ONLINE,
    )
    def evaluate_bundle(
        title: str | None = None,
        max_records: int = 60,
    ) -> CallToolResult:
        def work() -> dict[str, Any]:
            if title is not None and not title.strip():
                raise _invalid("title must not be empty")
            cap = _count(max_records, "max_records") or 0
            return bundles.evaluate_bundle(ctx, title, cap)

        return _run(ctx, "evaluate_bundle", work)

    @server.tool(
        description="Active bundles ending within N days (default 7).",
        annotations=READ_ONLINE,
    )
    def bundles_ending_soon(
        days: int = 7, max_tier_price: Number | None = None
    ) -> CallToolResult:
        def work() -> dict[str, Any]:
            ceiling = _decimal(max_tier_price, "max_tier_price")
            return bundles.bundles_ending_soon(ctx, _count(days, "days") or 0, ceiling)

        return _run(ctx, "bundles_ending_soon", work)

    @server.tool(
        description=(
            "Price a list of games and rank them by how close each is to its "
            "low. When another server supplied Steam app IDs, pass the IDs, "
            "not titles, so matches are exact and no Steam search runs. Each "
            "entry accepts the forms below. " + GAME_FORMS
        ),
        annotations=READ_ONLINE,
    )
    def price_check_list(
        games: list[str],
        channel: ChannelChoice = "either",
        near_pct: Number | None = None,
        exclude_owned: bool = False,
    ) -> CallToolResult:
        def work() -> dict[str, Any]:
            pct = _fraction(near_pct, "near_pct")
            refs = [_parse(ctx, g) for g in games]
            return verdict.price_check_list(ctx, refs, channel, pct, exclude_owned)

        return _run(ctx, "price_check_list", work)

    @server.tool(
        description=(
            "Price the configured Steam account's wishlist and rank it like "
            "price_check_list. The profile comes from the server's STEAM_ID "
            "setting, never from chat. The wishlist must be public; a private "
            "or empty one returns NOT_FOUND with how to make it public. Games "
            "are taken in Steam's wishlist order and at most max_records are "
            "priced (owned games, when excluded, do not count)."
        ),
        annotations=READ_ONLINE,
    )
    def price_check_wishlist(
        channel: ChannelChoice = "either",
        near_pct: Number | None = None,
        exclude_owned: bool = False,
        max_records: int = 100,
    ) -> CallToolResult:
        def work() -> dict[str, Any]:
            pct = _fraction(near_pct, "near_pct")
            cap = _count(max_records, "max_records") or 0
            return verdict.price_check_wishlist(ctx, channel, pct, exclude_owned, cap)

        return _run(ctx, "price_check_wishlist", work)

    @server.tool(
        description=(
            "Compare a price you were offered with the game's historical low "
            "in one channel (retail or keyshop). price is in USD. " + GAME_FORMS
        ),
        annotations=READ_ONLINE,
    )
    def is_good_price(game: str, price: Number, channel: Channel) -> CallToolResult:
        def work() -> dict[str, Any]:
            amount = _required_decimal(price, "price")
            return verdict.is_good_price(ctx, _parse(ctx, game), amount, channel)

        return _run(ctx, "is_good_price", work)

    @server.tool(
        description=(
            "Configuration and quota state: whether a key is set and where it "
            "came from (never the key), last known quota, cache location and "
            "size, Playnite and Steam account state (never a key). Costs no "
            "quota."
        ),
        annotations=READ_LOCAL,
    )
    def status() -> CallToolResult:
        return _run(ctx, "status", lambda: _status(ctx))

    @server.tool(
        description=(
            "Re-read owned games now, bypassing the 12 h caches: Steam's list "
            "is re-read in this call, Playnite's in the background (check "
            "status for progress)."
        ),
        annotations=READ_ONLINE,
    )
    def refresh_owned() -> CallToolResult:
        return _run(ctx, "refresh_owned", lambda: _refresh_owned(ctx))

    @server.tool(
        description=(
            "Raw GG.deals prices for exact IDs or slugs (escape hatch). "
            "id_type is app, sub, bundle or slug. One quota record per item."
        ),
        annotations=READ_ONLINE,
    )
    def lookup_prices(id_type: IdType, ids: list[str]) -> CallToolResult:
        return _run(
            ctx, "lookup_prices", lambda: verdict.lookup_prices(ctx, id_type, ids)
        )

    @server.tool(
        description=(
            "Raw GG.deals bundles for exact IDs or slugs (escape hatch). "
            "id_type is app, sub, bundle or slug. One quota record per item."
        ),
        annotations=READ_ONLINE,
    )
    def lookup_bundles(
        id_type: Literal["app", "sub", "bundle", "slug"], ids: list[str]
    ) -> CallToolResult:
        return _run(
            ctx, "lookup_bundles", lambda: verdict.lookup_bundles(ctx, id_type, ids)
        )

    return server


def run_stdio() -> None:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)  # stdout is MCP's
    ctx = build_context()
    install_log_redaction(secrets_of(ctx))
    if ctx.owned.configured:
        ctx.owned.start_background_load()
    try:
        create_server(ctx).run("stdio")
    finally:
        ctx.close()
