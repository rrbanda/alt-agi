"""Drift uses stored targets. A sleeve with no target is outside the band."""

from __future__ import annotations

from decimal import Decimal

from alt_agi.analytics.allocation import build_allocation_drift
from alt_agi.contracts.allocation import AllocationPolicy
from alt_agi.contracts.book import EquityBook

_POLICY = AllocationPolicy.model_validate(
    {
        "sleeves": [
            {"sleeve": "equity", "target": "0.60", "band": "0.05"},
            {"sleeve": "bond", "target": "0.30", "band": "0.05"},
            {"sleeve": "cash", "target": "0.10", "band": "0.05"},
        ]
    }
)


def test_an_etf_stays_an_etf_and_a_missing_target_is_outside_the_band():
    # 6 * 100 = 600 etf, 30 * 100 = 3000 bond, cash 1000, gross 4600.
    # Those weights are not 60/30/10. Use marks that make 6000, 3000, 1000.
    book = EquityBook.model_validate(
        {
            "cash": "1000",
            "positions": [
                {"symbol": "VTI", "quantity": "60", "side": "long", "instrument_class": "etf"},
                {"symbol": "BND", "quantity": "30", "side": "long", "instrument_class": "bond"},
            ],
            "fills": [],
        }
    )
    drift = build_allocation_drift(
        policy=_POLICY,
        book=book,
        marks={"VTI": Decimal("100"), "BND": Decimal("100")},
    )
    # 6000 etf + 3000 bond + 1000 cash = 10000. etf 0.6, bond 0.3, cash 0.1.
    # The policy names the equity sleeve, not etf, so the etf weight has no target.
    by_name = {row["sleeve"]: row for row in drift["sleeves"]}
    assert by_name["etf"]["actual"] == "0.6"
    assert by_name["etf"]["target"] is None
    assert by_name["etf"]["inside_band"] is False
    assert drift["clean"] is False


def test_matching_sleeves_inside_the_band_are_a_complete_result():
    policy = AllocationPolicy.model_validate(
        {
            "sleeves": [
                {"sleeve": "etf", "target": "0.60", "band": "0.05"},
                {"sleeve": "bond", "target": "0.30", "band": "0.05"},
                {"sleeve": "cash", "target": "0.10", "band": "0.05"},
            ]
        }
    )
    book = EquityBook.model_validate(
        {
            "cash": "1000",
            "positions": [
                {"symbol": "VTI", "quantity": "60", "side": "long", "instrument_class": "etf"},
                {"symbol": "BND", "quantity": "30", "side": "long", "instrument_class": "bond"},
            ],
            "fills": [],
        }
    )
    drift = build_allocation_drift(policy=policy, book=book, marks={"VTI": Decimal("100"), "BND": Decimal("100")})
    assert drift["inside_band"] is True
    assert drift["clean"] is True
    assert all(row["inside_band"] for row in drift["sleeves"])
