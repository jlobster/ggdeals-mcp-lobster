"""Shared application state handed to every tool."""

from dataclasses import dataclass

from .cache import Cache
from .credentials import ENV_VAR, SERVICE, KeyLookup, find_api_key
from .errors import ToolError
from .ggdeals import GGDealsClient
from .quota import QuotaLedger
from .steam import SteamClient


@dataclass
class AppContext:
    steam: SteamClient
    cache: Cache
    quota: QuotaLedger
    key: KeyLookup
    _gg: GGDealsClient | None = None

    @property
    def gg(self) -> GGDealsClient:
        if self._gg is None:
            if not self.key.key:
                raise ToolError(
                    "MISSING_API_KEY",
                    "no GG.deals API key found. Store it in the OS keyring with "
                    f"`keyring set {SERVICE} api_key`, or set the {ENV_VAR} "
                    f"environment variable, or put {ENV_VAR}=... in "
                    f"{self.key.user_env_path}",
                )
            self._gg = GGDealsClient(self.key.key, self.cache, self.quota)
        return self._gg


def build_context() -> AppContext:
    """Assemble the context. Makes no network calls."""
    cache = Cache()
    return AppContext(
        steam=SteamClient(cache),
        cache=cache,
        quota=QuotaLedger(cache.path),
        key=find_api_key(),
    )
