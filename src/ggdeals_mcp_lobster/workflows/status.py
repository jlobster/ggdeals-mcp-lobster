"""status and refresh_owned: local state only; they never contact GG.deals."""

from dataclasses import asdict
from typing import Any

from ..context import AppContext
from ..ggdeals import reset_iso
from ..models import ResultMeta
from .verdict import meta_dict

PLAYNITE_NOTE = (
    "Set PLAYNITE_BRIDGE_URL and the playnite_token keyring entry "
    "to enable owned-game filtering"
)
STEAM_NOTE = (
    "Set STEAM_ID and store a Steam Web API key (keyring entry "
    "steam_web_api_key, or STEAM_WEB_API_KEY) to read owned games from Steam"
)


def _playnite(ctx: AppContext) -> dict[str, Any]:
    # Counts, progress and an already-redacted reason; never the token.
    return asdict(ctx.owned.status())


def _meta(ctx: AppContext) -> dict[str, Any]:
    snap = ctx.quota.snapshot()
    return meta_dict(
        ResultMeta(
            quota_remaining=snap.available,
            reset_at=reset_iso(snap.header_reset_raw),
        )
    )


def status(ctx: AppContext) -> dict[str, Any]:
    snap = ctx.quota.snapshot()
    return {
        "key_configured": bool(ctx.key.key),
        "key_source": ctx.key.source if ctx.key.key else None,
        "user_env_path": str(ctx.key.user_env_path),
        "quota": {**asdict(snap), "reset_at": reset_iso(snap.header_reset_raw)},
        "cache_path": str(ctx.cache.path),
        "cache_size_bytes": ctx.cache.size_bytes(),
        "region": "us",
        "playnite": _playnite(ctx),
        "steam_account": ctx.steam_account.status(),
        "meta": _meta(ctx),
    }


def refresh_owned(ctx: AppContext) -> dict[str, Any]:
    """Re-read Steam's owned list now (one call) and start a Playnite re-read."""
    out: dict[str, Any] = {}
    account = ctx.steam_account
    if account.owned_configured:
        out["steam_refreshed"] = account.refresh_owned()
    else:
        out["steam_refreshed"] = False
        out["steam_note"] = STEAM_NOTE
    if not ctx.owned.configured:
        out["started"] = False
        out["note"] = PLAYNITE_NOTE
    else:
        out["started"] = ctx.owned.start_background_load(force=True)
        if not out["started"]:
            out["note"] = "a load is already running"
    out["playnite"] = _playnite(ctx)
    out["steam_account"] = account.status()
    out["meta"] = _meta(ctx)
    return out
