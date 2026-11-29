from decimal import Decimal

from ggdeals_mcp_lobster.models import GamePrices
from ggdeals_mcp_lobster.pricing import (
    DEFAULT_NEAR_PCT,
    best_price,
    channel_verdict,
    qualifying_channels,
    sort_key,
    verdicts,
)

D = Decimal


def gp(cr=None, ck=None, hr=None, hk=None) -> GamePrices:
    return GamePrices(
        title="T",
        url="https://gg.deals/game/t/",
        current_retail=cr,
        current_keyshops=ck,
        historical_retail=hr,
        historical_keyshops=hk,
        currency="USD",
    )


def test_default_near_pct() -> None:
    assert DEFAULT_NEAR_PCT == D("0.10")


def test_at_low_near_low_above() -> None:
    low = D("10.00")
    at = channel_verdict("retail", D("10.00"), low, D("0.10"))
    near = channel_verdict("retail", D("10.50"), low, D("0.10"))
    above = channel_verdict("retail", D("12.00"), low, D("0.10"))
    assert (at.verdict, near.verdict, above.verdict) == ("at_low", "near_low", "above")
    assert at.pct_above_low == D("0.0")
    assert near.pct_above_low == D("5.0")
    assert above.pct_above_low == D("20.0")


def test_zero_historical_low_has_no_percentage() -> None:
    free = channel_verdict("retail", D("0"), D("0"), D("0.10"))
    paid = channel_verdict("retail", D("1.00"), D("0"), D("0.10"))
    assert free.pct_above_low is None and free.verdict == "at_low"
    assert paid.pct_above_low is None and paid.verdict == "above"


def test_all_null_prices_are_no_data() -> None:
    vs = verdicts(gp(), D("0.10"))
    assert vs["retail"].verdict == "no_data"
    assert vs["keyshop"].verdict == "no_data"
    assert vs["retail"].pct_above_low is None
    assert channel_verdict("retail", None, D("5"), D("0.1")).verdict == "no_data"
    assert channel_verdict("retail", D("5"), None, D("0.1")).verdict == "no_data"


def test_best_price_picks_lower_channel_and_labels_it() -> None:
    assert best_price(gp(cr=D("15.35"), ck=D("11.20"))) == ("keyshop", D("11.20"))
    assert best_price(gp(cr=D("5.00"), ck=D("11.20"))) == ("retail", D("5.00"))
    assert best_price(gp(cr=D("5.00"))) == ("retail", D("5.00"))
    assert best_price(gp()) is None


def test_qualifying_channels_respects_choice() -> None:
    p = gp(cr=D("20"), hr=D("10"), ck=D("5"), hk=D("5"))
    vs = verdicts(p, D("0.10"))
    assert qualifying_channels(vs, "retail") == []
    assert qualifying_channels(vs, "keyshop") == ["keyshop"]
    assert qualifying_channels(vs, "either") == ["keyshop"]


def test_sort_key_orders_by_best_qualifying_pct() -> None:
    near = verdicts(gp(cr=D("10.50"), hr=D("10")), D("0.10"))
    at = verdicts(gp(cr=D("10"), hr=D("10")), D("0.10"))
    none = verdicts(gp(cr=D("20"), hr=D("10")), D("0.10"))
    ordered = sorted([none, near, at], key=lambda v: sort_key(v, "either"))
    assert ordered == [at, near, none]
