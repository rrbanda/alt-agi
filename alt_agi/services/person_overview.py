"""All of a person's advisory pots together (owner only, read-only): combined holdings and stated vs
revealed risk, valued at freshly fetched closes. Never a recommendation."""

from __future__ import annotations

from datetime import date
from typing import Any

from alt_agi.analytics.person_overview import overview
from alt_agi.analytics.profile_facts import Facts
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.errors import NotFound
from alt_agi.contracts.profile import PersonaProfile
from alt_agi.market_calendar import session_date_et
from alt_agi.services.persons import person_for_principal
from alt_agi.services.profile_checks import stored_book_and_ideas
from alt_agi.services.profile_facts import FactProviders, fetch_closes
from alt_agi.services.profiles import advisory_profiles

_LOOKBACK = 63


async def _owned(principal: Any, person_id: str) -> list[PersonaProfile]:
    allowed = getattr(principal, "can_access_record", None)
    return [
        p
        for p in await advisory_profiles()
        if p.owner == person_id and (allowed is None or allowed("PAPER_ACTUAL", p.environment))
    ]


def _symbols(pots: list[tuple[PersonaProfile, EquityBook | None]]) -> set[str]:
    return {pos.symbol for _, book in pots if book for pos in book.positions if pos.contract is None}


async def person_overview(principal: Any, *, providers: FactProviders | None = None) -> dict[str, Any]:
    person = await person_for_principal(getattr(principal, "name", None))
    if person is None:
        raise NotFound(detail="no person is mapped to this principal")
    owned = await _owned(principal, person.person_id)
    pots = [(p, (await stored_book_and_ideas(p))[0]) for p in owned]
    symbols = _symbols(pots)
    window = max([p.plan.drawdown_window_sessions for p in owned if p.plan] or [_LOOKBACK])
    on = date.fromisoformat(session_date_et())
    facts = await fetch_closes(symbols, window, on, providers) if symbols else Facts()
    result = overview(pots, facts, on)
    notice = "Your own pots and fetched closes — what you hold, not what to do."
    return {"person_id": person.person_id, "session_date": on.isoformat(), **result, "notice": notice}
