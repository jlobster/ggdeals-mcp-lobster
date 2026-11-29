import pytest

from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.gameref import GameRef, parse_game


@pytest.mark.parametrize(
    ("raw", "kind", "value"),
    [
        ("620", "app", "620"),
        ("sub:7877", "sub", "7877"),
        ("BUNDLE:234", "bundle", "234"),
        ("slug:portal-2", "slug", "portal-2"),
        ("https://store.steampowered.com/app/620/Portal_2/?snr=1_7", "app", "620"),
        ("store.steampowered.com/sub/7877", "sub", "7877"),
        ("http://www.store.steampowered.com/bundle/234/", "bundle", "234"),
        ("https://store.steampowered.com/agecheck/app/620/", "app", "620"),
        (
            "https://store.steampowered.com/ap/620/",
            "title",
            "https://store.steampowered.com/ap/620/",
        ),
        ("https://gg.deals/game/portal-2/", "slug", "portal-2"),
        (
            "https://gg.deals/pack/portal-bundle/",
            "title",
            "https://gg.deals/pack/portal-bundle/",
        ),
        (
            "https://store.steampowered.com.evil.com/app/620/",
            "title",
            "https://store.steampowered.com.evil.com/app/620/",
        ),
        (
            "https://evilgg.deals/game/portal-2/",
            "title",
            "https://evilgg.deals/game/portal-2/",
        ),
        ("007", "app", "7"),
        ("sub:0007877", "sub", "7877"),
        ("slug:Portal-2", "slug", "portal-2"),
        ("slug:a,b", "title", "slug:a,b"),
        ("slug:a b", "title", "slug:a b"),
        ("slug:../x", "title", "slug:../x"),
        ("12345678901234567890", "title", "12345678901234567890"),
        ("sub:12345678901234567890", "title", "sub:12345678901234567890"),
        (
            "https://store.steampowered.com/app/12345678901234567890/",
            "title",
            "https://store.steampowered.com/app/12345678901234567890/",
        ),
        (
            "https://evilstore.steampowered.com/app/1/",
            "title",
            "https://evilstore.steampowered.com/app/1/",
        ),
        (
            "https://gg.deals.evil.com/game/x/",
            "title",
            "https://gg.deals.evil.com/game/x/",
        ),
        (
            "https://gg.deals@evil.com/game/x/",
            "title",
            "https://gg.deals@evil.com/game/x/",
        ),
        ("https://gg.deals:443/game/x/", "title", "https://gg.deals:443/game/x/"),
        (
            "https://store.steampowered.com@evil.com/app/1/",
            "title",
            "https://store.steampowered.com@evil.com/app/1/",
        ),
        ("sub:abc", "title", "sub:abc"),
        ("  Portal 2 ", "title", "Portal 2"),
        ("Portal 2", "title", "Portal 2"),
    ],
)
def test_parse_game_table(raw, kind, value):
    ref = parse_game(raw)
    assert (ref.kind, ref.value) == (kind, value)
    assert isinstance(ref, GameRef)
    assert ref.raw == raw.strip()


@pytest.mark.parametrize("raw", ["", "   "])
def test_parse_game_empty_is_invalid_input(raw):
    with pytest.raises(ToolError) as exc:
        parse_game(raw)
    assert exc.value.code == "INVALID_INPUT"
    assert "give a game" in exc.value.message


def test_title_with_api_key_is_redacted():
    ref = parse_game("https://api.gg.deals/v1/prices/by-slug/?slugs=a&key=s3cr3t")
    assert ref.kind == "title"
    assert "s3cr3t" not in ref.value
    assert "s3cr3t" not in ref.raw
