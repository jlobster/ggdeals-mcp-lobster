from typing import Literal

ErrorCode = Literal[
    "MISSING_API_KEY",
    "AUTH_ERROR",
    "RATE_LIMITED",
    "QUOTA_INSUFFICIENT",
    "NOT_FOUND",
    "UPSTREAM_ERROR",
    "STEAM_UNAVAILABLE",
    "INVALID_INPUT",
    "MISSING_STEAM_ID",
]

SteamService = Literal["storesearch", "getitems", "query", "appdetails"]


class ToolError(Exception):
    """An error reported to the MCP client as a structured tool result."""

    def __init__(
        self, code: ErrorCode, message: str, reset_at: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.reset_at = reset_at

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "reset_at": self.reset_at}


class SteamUnavailable(Exception):
    """A Steam endpoint failed or returned something unusable."""

    def __init__(self, service: SteamService, reason: str) -> None:
        super().__init__(f"Steam {service} unavailable: {reason}")
        self.service = service
        self.reason = reason

    def user_message(self, feature: str) -> str:
        return f"{feature} is unavailable right now because Steam did not respond usefully."


class SteamNoDetails(SteamUnavailable):
    """Steam answered, but has no store details for this app (delisted or unknown)."""
