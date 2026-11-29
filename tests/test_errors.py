from ggdeals_mcp_lobster.errors import SteamUnavailable, ToolError


def test_tool_error_to_dict():
    assert ToolError("RATE_LIMITED", "slow down", "1700000000").to_dict() == {
        "code": "RATE_LIMITED",
        "message": "slow down",
        "reset_at": "1700000000",
    }


def test_tool_error_reset_at_defaults_to_none():
    assert ToolError("NOT_FOUND", "x").to_dict()["reset_at"] is None


def test_steam_unavailable_message_names_feature_not_url():
    m = SteamUnavailable("getitems", "unexpected response format").user_message(
        "review data"
    )
    assert "review data" in m and "http" not in m
