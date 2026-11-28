"""status and refresh_owned: local state only; they never contact GG.deals."""

from dataclasses import asdict
from typing import Any

from ..context import AppContext
from ..ggdeals import _reset_iso
from ..models import ResultMeta
from .verdict import meta_dict

PLAYNITE_NOTE = (
    "Set PLAYNITE_BRIDGE_URL and the playnite_token keyring entry "
    "to enable owned-game filtering"
)


def _playnite(ctx: AppContext) -> dict[str, Any]:
    # Counts, progress and an already-redacted reason; never the token.
    return asdict(ctx.owned.status())


def _meta(ctx: AppContext) -> dict[str, Any]:
    snap = ctx.quota.snapshot()
    return meta_dict(
        ResultMeta(
            quota_remaining=snap.available,
            reset_at=_reset_iso(snap.header_reset_raw),
        )
    )


def status(ctx: AppContext) -> dict[str, Any]:
    snap = ctx.quota.snapshot()
    return {
        "key_configured": bool(ctx.key.key),
        "key_source": ctx.key.source if ctx.key.key else None,
        "user_env_path": str(ctx.key.user_env_path),
        "quota": {**asdict(snap), "reset_at": _reset_iso(snap.header_reset_raw)},
        "cache_path": str(ctx.cache.path),
        "cache_size_bytes": ctx.cache.size_bytes(),
        "region": "us",
        "playnite": _playnite(ctx),
        "meta": _meta(ctx),
    }


def refresh_owned(ctx: AppContext) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not ctx.owned.configured:
        out["started"] = False
        out["note"] = PLAYNITE_NOTE
    else:
        out["started"] = ctx.owned.start_background_load(force=True)
        if not out["started"]:
            out["note"] = "a load is already running"
    out["playnite"] = _playnite(ctx)
    out["meta"] = _meta(ctx)
    return out
