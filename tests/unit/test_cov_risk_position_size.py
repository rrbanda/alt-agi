"""Behaviour pinning for GET /v1/risk/position-size (alt_agi.api.risk.position_size)."""
from __future__ import annotations

import pytest
from alt_agi.contracts.errors import ValidationFailed

from alt_agi.api.risk import position_size


async def _ps(**kw):
    args = {"symbol": "NVDA", "account_equity": "50000", "entry_price": "510", "stop_loss": "497.50",
            "risk_pct": "0.01", "max_fraction": "0.10", "_auth": None}
    args.update(kw)
    return await position_size(**args)


async def test_docstring_example_is_capped_at_max_fraction():
    # NB: the endpoint docstring example claims capped=false / kelly_fraction=0.0408;
    # the actual behaviour (pinned here) is capped=true and kelly_fraction=0.4080.
    out = await _ps()
    assert out["symbol"] == "NVDA"
    assert out["stop_distance"] == "12.50" and out["risk_dollars"] == "500.00"
    assert out["methodology_id"] == "position-size-v1"
    assert out["capped"] is True                       # 40 sh x 510 = 20400 > 10% of 50000
    assert out["max_shares"] == 9 and out["max_notional"] == "4590.00"
    assert out["kelly_fraction"] == "0.4080"


async def test_uncapped_when_fraction_allows():
    out = await _ps(max_fraction="1")
    assert out["capped"] is False and out["max_shares"] == 40 and out["max_notional"] == "20400.00"


async def test_zero_stop_distance_returns_error_body():
    out = await _ps(stop_loss="510")
    assert out["max_shares"] == 0 and out["error"].startswith("stop_distance is zero")


@pytest.mark.parametrize("kw,detail", [
    ({"account_equity": "abc"}, "Invalid decimal parameter"),
    ({"account_equity": "0"}, "account_equity must be positive"),
    ({"entry_price": "-1"}, "entry_price must be positive"),
    ({"risk_pct": "0"}, "risk_pct must be between 0 and 0.25"),
    ({"risk_pct": "0.5"}, "risk_pct must be between 0 and 0.25"),
    ({"max_fraction": "0"}, "max_fraction must be between 0 and 1"),
    ({"max_fraction": "1.5"}, "max_fraction must be between 0 and 1"),
])
async def test_invalid_parameters_are_422(kw, detail):
    with pytest.raises(ValidationFailed) as exc:
        await _ps(**kw)
    assert exc.value.status_code == 422 and str(exc.value.detail).startswith(detail)
