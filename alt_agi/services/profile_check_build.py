"""Build one advise-profile check from the research snapshot and the book.

The publisher in ``profile_checks`` stores the result. This module does not
decide whether the opening-range gate is skipped.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from alt_agi.analytics.allocation import build_allocation_drift
from alt_agi.analytics.cover_note import build_cover_note
from alt_agi.analytics.event_exposure import build_event_exposure
from alt_agi.analytics.fundamental import build_fundamental_review
from alt_agi.analytics.futures_session import build_futures_session
from alt_agi.analytics.hold_calendar import build_hold_calendar
from alt_agi.analytics.household import build_household_review
from alt_agi.analytics.income import build_income_review
from alt_agi.analytics.option_book import build_option_exposure, build_premium_cycle
from alt_agi.analytics.retirement import build_plan_check
from alt_agi.analytics.session_hazard import build_session_hazard
from alt_agi.analytics.tactical import build_tactical_signal
from alt_agi.contracts.allocation import AllocationPolicy
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.event_exposure import EventCard
from alt_agi.contracts.fundamental import FundamentalThesis
from alt_agi.contracts.futures_session import FuturesPlan
from alt_agi.contracts.hazard import SessionSheet
from alt_agi.contracts.household import Household
from alt_agi.contracts.income import IncomePolicy
from alt_agi.contracts.option_book import OptionCalendar
from alt_agi.contracts.retirement import RetirementPlan
from alt_agi.contracts.short_thesis import ShortThesis
from alt_agi.contracts.swing import SwingIdea
from alt_agi.contracts.tactical import TacticalRule
from alt_agi.services.profiles import get_profile
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.intelligence import IntelligenceRepo
from alt_agi.storage.repos.snapshots import SnapshotRepo

logger = logging.getLogger(__name__)


async def _latest(strategy_id: str, environment: str, snapshot_type: str) -> dict[str, Any] | None:
    rows = await SnapshotRepo(get_duck()).list(
        snapshot_type=snapshot_type,
        strategy_id=strategy_id,
        environment=environment,
        exclude_fixtures=True,
        limit=1,
    )
    return rows[0] if rows else None


def _book(row: dict[str, Any] | None) -> EquityBook | None:
    if row is None or not isinstance(row.get("payload"), dict):
        return None
    return EquityBook.model_validate(row["payload"])


def _position_marks(book: EquityBook) -> dict[str, Decimal] | None:
    """Marks recorded on long holdings. One missing mark leaves the set unpublished."""
    marks: dict[str, Decimal] = {}
    for row in book.positions:
        if row.contract is not None or row.side != "long":
            continue
        if row.mark is None:
            return None
        marks[row.symbol] = row.mark
    return marks


def _context(research: dict[str, Any], on: date) -> dict[str, Any]:
    ctx = dict(research["context"])
    ctx["session_date"] = on.isoformat()
    return ctx


def _ids(research: dict[str, Any], book: dict[str, Any] | None) -> list[str]:
    ids = [str(research["snapshot_id"])]
    if book is not None:
        ids.append(str(book["snapshot_id"]))
    return ids


def _account_checks(
    evidence: str,
    payload: dict[str, Any],
    book: dict[str, Any] | None,
    research: dict[str, Any],
    on: date,
) -> dict[str, Any] | None:
    if evidence == "PlanCheck":
        return _plan(payload, book, research, on)
    if evidence == "CoverNote":
        return _cover(payload, book, research, on)
    if evidence == "AllocationDrift":
        return _allocation(payload, book, research, on)
    if evidence == "FundamentalReview":
        return _fundamental(payload, book, research, on)
    if evidence == "IncomeReview":
        return _income(payload, research, on)
    if evidence == "HoldCalendar":
        return _hold(payload, book, research, on)
    return None


async def _trader_checks(
    strategy_id: str,
    evidence: str,
    environment: str,
    on: date,
    bars: list[dict[str, Any]] | None,
    payload: dict[str, Any],
    book: dict[str, Any] | None,
    research: dict[str, Any],
) -> dict[str, Any]:
    if evidence == "TacticalSignal":
        return await _tactical(payload, research, on, bars)
    if evidence == "HouseholdReview":
        return await _household(payload, research, environment, on)
    if evidence == "SessionHazard":
        return await _hazard(strategy_id, payload, book, research, on)
    if evidence == "EventExposure":
        return await _event(strategy_id, payload, book, research, on)
    if evidence == "FuturesSession":
        return await _futures(strategy_id, payload, book, research, on)
    if evidence in {"OptionExposure", "PremiumCycle"}:
        return await _options(strategy_id, evidence, payload, book, research, on)
    return {"reason": "not_published_here"}


async def _dispatch(
    strategy_id: str,
    evidence: str,
    environment: str,
    on: date,
    bars: list[dict[str, Any]] | None,
    research: dict[str, Any],
    book: dict[str, Any] | None,
) -> dict[str, Any]:
    payload = research["payload"]
    built = _account_checks(evidence, payload, book, research, on)
    if built is not None:
        return built
    return await _trader_checks(strategy_id, evidence, environment, on, bars, payload, book, research)


def _plan(payload: dict[str, Any], book: dict[str, Any] | None, research: dict[str, Any], on: date) -> dict[str, Any]:
    plan = RetirementPlan.model_validate(payload)
    typed = build_plan_check(plan=plan, book=_book(book), as_of=on)
    return {"typed": typed, "context": _context(research, on), "snapshots": _ids(research, book)}


def _cover(payload: dict[str, Any], book: dict[str, Any] | None, research: dict[str, Any], on: date) -> dict[str, Any]:
    thesis = ShortThesis.model_validate(payload)
    typed = build_cover_note(symbol=thesis.symbol, book=_book(book))
    return {"typed": typed, "context": _context(research, on), "snapshots": _ids(research, book)}


def _stored(
    book: dict[str, Any] | None,
    research: dict[str, Any],
    on: date,
    typed: dict[str, Any],
) -> dict[str, Any]:
    return {"typed": typed, "context": _context(research, on), "snapshots": _ids(research, book)}


def _allocation(payload: dict[str, Any], book: dict[str, Any] | None, research: dict[str, Any], on: date) -> dict:
    parsed = _book(book)
    if parsed is None:
        return {"reason": "book_required"}
    marks = _position_marks(parsed)
    if marks is None:
        return {"reason": "marks_required"}
    policy = AllocationPolicy.model_validate(payload)
    typed = build_allocation_drift(policy=policy, book=parsed, marks=marks)
    return _stored(book, research, on, typed)


def _fundamental(payload: dict[str, Any], book: dict[str, Any] | None, research: dict[str, Any], on: date) -> dict:
    thesis = FundamentalThesis.model_validate(payload)
    if thesis.facts is None:
        return {"reason": "facts_required"}
    parsed = _book(book)
    if parsed is None:
        return {"reason": "book_required"}
    marks = _position_marks(parsed)
    if marks is None:
        return {"reason": "marks_required"}
    recorded = thesis.facts
    facts = {
        key: value.isoformat()
        for key, value in (
            ("filing", recorded.filing),
            ("guidance", recorded.guidance),
            ("earnings", recorded.earnings),
        )
        if value is not None
    }
    typed = build_fundamental_review(
        thesis=thesis,
        book=parsed,
        marks=marks,
        facts=facts,
        holding_result=thesis.holding_result,
        benchmark_result=thesis.benchmark_result,
    )
    return _stored(book, research, on, typed)


def _income(payload: dict[str, Any], research: dict[str, Any], on: date) -> dict[str, Any]:
    policy = IncomePolicy.model_validate(payload)
    if policy.payouts is None:
        return {"reason": "payouts_required"}
    rows = [{"ex_date": row.ex_date.isoformat(), "amount": format(row.amount, "f")} for row in policy.payouts]
    typed = build_income_review(policy=policy, as_of=on, payouts=rows)
    return _stored(None, research, on, typed)


async def _hazard(
    strategy_id: str,
    payload: dict[str, Any],
    book: dict[str, Any] | None,
    research: dict[str, Any],
    on: date,
) -> dict[str, Any]:
    sheet = SessionSheet.model_validate(payload)
    profile = await get_profile(strategy_id)
    if profile is None:
        return {"reason": "no_profile"}
    facts = [row.model_dump() for row in sheet.facts]
    typed = build_session_hazard(
        session_date=on,
        book=_book(book),
        loss_limit=profile.loss_limit,
        hard_stops=profile.hard_stop_symbols,
        facts=facts,
    )
    return _stored(book, research, on, typed)


def _hold(payload: dict[str, Any], book: dict[str, Any] | None, research: dict[str, Any], on: date) -> dict[str, Any]:
    idea = SwingIdea.model_validate(payload)
    recorded = idea.events
    trend = idea.trend
    overlap = idea.sector_overlap
    strength = idea.relative_strength
    if recorded is None or trend is None or overlap is None or strength is None:
        return {"reason": "facts_required"}
    parsed = _book(book)
    if parsed is None:
        return {"reason": "book_required"}
    events = [{"label": row.label, "date": row.event_date.isoformat()} for row in recorded]
    open_position = any(
        row.symbol == idea.symbol and row.side == "long" and row.contract is None for row in parsed.positions
    )
    typed = build_hold_calendar(
        idea=idea,
        events=events,
        sector_overlap=overlap,
        trend=trend,
        relative_strength=strength,
        position_open=open_position,
        prior_close=idea.prior_close,
        session_open=idea.session_open,
    )
    return _stored(book, research, on, typed)


async def _event(
    strategy_id: str,
    payload: dict[str, Any],
    book: dict[str, Any] | None,
    research: dict[str, Any],
    on: date,
) -> dict[str, Any]:
    card = EventCard.model_validate(payload)
    profile = await get_profile(strategy_id)
    parsed = _book(book)
    if profile is None or parsed is None:
        return {"reason": "book_required"}
    open_position = any(row.symbol == card.symbol and row.contract is None for row in parsed.positions)
    moves = [row.model_dump(mode="json") for row in card.past_moves]
    typed = build_event_exposure(
        symbol=card.symbol,
        event_class=card.event_class,
        event_date=card.event_date,
        flat_required=profile.always_flat,
        position_open=open_position,
        past_moves=moves,
    )
    return _stored(book, research, on, typed)


async def _futures(
    strategy_id: str,
    payload: dict[str, Any],
    book: dict[str, Any] | None,
    research: dict[str, Any],
    on: date,
) -> dict[str, Any]:
    plan = FuturesPlan.model_validate(payload)
    parsed = _book(book)
    profile = await get_profile(strategy_id)
    if parsed is None or profile is None:
        return {"reason": "book_required"}
    prints = [{"label": row.label, "at": row.at.isoformat()} for row in plan.prints]
    typed = build_futures_session(
        root=plan.root,
        session_date=on,
        blackout_minutes=profile.macro_blackout_minutes,
        prints=prints,
        book=parsed,
    )
    return _stored(book, research, on, typed)


async def _options(
    strategy_id: str,
    evidence: str,
    payload: dict[str, Any],
    book: dict[str, Any] | None,
    research: dict[str, Any],
    on: date,
) -> dict[str, Any]:
    calendar = OptionCalendar.model_validate(payload)
    parsed = _book(book)
    profile = await get_profile(strategy_id)
    if parsed is None or profile is None:
        return {"reason": "book_required"}
    events = [{"label": row.label, "date": row.event_date.isoformat()} for row in calendar.events]
    if evidence == "OptionExposure":
        typed = build_option_exposure(book=parsed, as_of=on, premium_limit=profile.loss_limit, events=events)
    else:
        typed = build_premium_cycle(book=parsed, as_of=on, events=events)
    return _stored(book, research, on, typed)


async def _tactical(
    payload: dict[str, Any],
    research: dict[str, Any],
    on: date,
    bars: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    series = bars or await _load_closes(payload, on)
    if not series:
        return {"reason": "bars_required"}
    rule = TacticalRule.model_validate(payload)
    typed = build_tactical_signal(rule=rule, bars=series)
    return {"typed": typed, "context": _context(research, on), "snapshots": _ids(research, None)}


async def _load_closes(payload: dict[str, Any], on: date) -> list[dict[str, Any]] | None:
    """Daily closes for the risk ETF through ``on``. No closes leaves the signal unpublished."""
    rule = TacticalRule.model_validate(payload)
    from alt_agi.services import market_data  # noqa: PLC0415

    try:
        fetched = await market_data.daily_bars(rule.risk_symbol, rule.lookback_sessions + 1, on + timedelta(days=1))
    except Exception:
        logger.warning("profile check: daily closes for %s unavailable", rule.risk_symbol)
        return None
    return _bars_from_daily(fetched, rule.risk_symbol)


def _bars_from_daily(payload: dict[str, Any], symbol: str) -> list[dict[str, Any]] | None:
    symbols = payload.get("symbols") if isinstance(payload, dict) else None
    row = symbols.get(symbol) if isinstance(symbols, dict) else None
    if not isinstance(row, dict) or row.get("available") is not True:
        return None
    dates = row.get("dates") or []
    closes = row.get("closes") or []
    if not dates or len(dates) != len(closes):
        return None
    return [{"session_date": day, "close": close, "symbol": symbol} for day, close in zip(dates, closes, strict=True)]


async def _household(
    payload: dict[str, Any],
    research: dict[str, Any],
    environment: str,
    on: date,
) -> dict[str, Any]:
    household = Household.model_validate(payload)
    clean: dict[str, bool] = {}
    for account in household.accounts:
        flag = await _member_clean(account.strategy_id, environment)
        if flag is not None:
            clean[account.strategy_id] = flag
    typed = build_household_review(household=household, clean=clean)
    return {"typed": typed, "context": _context(research, on), "snapshots": _ids(research, None)}


async def _member_clean(strategy_id: str, environment: str) -> bool | None:
    from alt_agi.services.profile_checks import _check_name  # noqa: PLC0415

    profile = await get_profile(strategy_id)
    if profile is None or not profile.evidence_types:
        return None
    check = _check_name(profile.evidence_types)
    if not check:
        return None
    rows = await IntelligenceRepo(get_duck()).list(
        strategy_id=strategy_id,
        environment=environment,
        typed_output_type=check,
        exclude_fixtures=True,
        limit=1,
    )
    if not rows:
        return None
    typed = rows[0].get("typed_output")
    if isinstance(typed, dict) and isinstance(typed.get("clean"), bool):
        return typed["clean"]
    return None



async def build_check(
    strategy_id: str,
    evidence: str,
    environment: str,
    on: date,
    bars: list[dict[str, Any]] | None,
    research: dict[str, Any],
    book: dict[str, Any] | None,
) -> dict[str, Any]:
    return await _dispatch(strategy_id, evidence, environment, on, bars, research, book)
