"""POST /v1/analytics/portfolio accepts a position value and refuses a position that has none."""

from alt_agi.analytics.portfolio import gross_exposure
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.services.analytics import portfolio_metrics


def test_market_value_is_the_position_value():
    out = portfolio_metrics(
        {"positions": [{"symbol": "HOOD", "market_value": "1000"}], "equity": "5000", "sectors": {"HOOD": "Financials"}}
    )
    assert out["gross_exposure"] == "1000"
    assert out["position_weights"] == {"HOOD": "0.2"}
    assert out["sector_weights"] == {"Financials": "0.2"}


def test_notional_zero_is_kept():
    assert gross_exposure([{"symbol": "HOOD", "notional": "0"}]) == 0


def test_a_position_with_no_value_is_a_validation_error():
    try:
        portfolio_metrics({"positions": [{"symbol": "HOOD"}], "equity": "5000"})
    except ValidationFailed as exc:
        assert exc.status_code == 422
        assert "price" in str(exc.detail)
    else:
        raise AssertionError("expected ValidationFailed")
