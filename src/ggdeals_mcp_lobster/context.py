"""Shared application state handed to every tool."""

import logging
import threading
from dataclasses import dataclass, field

from .cache import Cache
from .credentials import (
    ENV_VAR,
    PLAYNITE_URL_ENV,
    SERVICE,
    KeyLookup,
    find_api_key,
    find_playnite_token,
    find_setting,
)
from .errors import ToolError
from .ggdeals import GGDealsClient
from .owned import OwnedSource
from .quota import QuotaLedger
from .steam import SteamClient

logger = logging.getLogger(__name__)


@dataclass
class AppContext:
    steam: SteamClient
    cache: Cache
    quota: QuotaLedger
    key: KeyLookup
    owned: OwnedSource | None = None
    _gg: GGDealsClient | None = None
    _gg_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if self.owned is None:  # unconfigured: never contacts anything
            self.owned = OwnedSource(
                None, KeyLookup(None, None, self.key.user_env_path), self.cache
            )

    def close(self) -> None:
        """Close every HTTP client this context created."""
        for closer in (
            self._gg.close if self._gg is not None else None,
            self.steam.close,
            self.owned.close,
        ):
            if closer is None:
                continue
            try:
                closer()
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                logger.warning("closing a client failed (%s)", type(exc).__name__)

    @property
    def gg(self) -> GGDealsClient:
        client = self._gg
        if client is not None:
            return client
        with self._gg_lock:  # tools run in worker threads: build one client
            if self._gg is None:
                if not self.key.key:
                    raise ToolError(
                        "MISSING_API_KEY",
                        "no GG.deals API key found. Store it in the OS keyring "
                        f"with `keyring set {SERVICE} api_key`, or set the "
                        f"{ENV_VAR} environment variable, or put {ENV_VAR}=... "
                        f"in {self.key.user_env_path}",
                    )
                self._gg = GGDealsClient(self.key.key, self.cache, self.quota)
            return self._gg


def build_context() -> AppContext:
    """Assemble the context. Makes no network calls."""
    cache = Cache()
    key = find_api_key()
    url = find_setting(PLAYNITE_URL_ENV)
    # Only look the token up when a URL is set, so an unconfigured install
    # never touches the keyring for it.
    token = find_playnite_token() if url else KeyLookup(None, None, key.user_env_path)
    return AppContext(
        steam=SteamClient(cache),
        cache=cache,
        quota=QuotaLedger(cache.path),
        key=key,
        owned=OwnedSource(url, token, cache),
    )
