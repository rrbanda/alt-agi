"""Check before a decision ("I'm thinking of buying X"): the person's rules on the book as it would
be after that trade, against freshly fetched facts. Read-only — nothing is stored and nothing is
recommended. Who: the owner of the advisory pot (``pot_changes.owned_pot``)."""

from __future__ import annotations

from datetime import date
from typing import Any

from alt_agi.analytics.decision_check import book_after, changes, idea_after
from alt_agi.analytics.profile_check import CheckInputs, evaluate
from alt_agi.analytics.profile_facts import money
from alt_agi.contracts.decision_check import ConsideredAction, DecisionCheck
from alt_agi.market_calendar import session_date_et
from alt_agi.services.attention import scan_symbols
from alt_agi.services.pot_changes import owned_pot
from alt_agi.services.principals import enforce_record_access
from alt_agi.services.profile_checks import stored_book_and_ideas
from alt_agi.services.profile_facts import FactProviders, gather_facts

_SOURCE = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}


async def check_decision(
    principal: Any, strategy_id: str, action: ConsideredAction, *, providers: FactProviders | None = None
) -> dict[str, Any]:
    profile = await owned_pot(getattr(principal, "name", None) or "", strategy_id)
    enforce_record_access(principal, _SOURCE.get(profile.environment), profile.environment)
    on = date.fromisoformat(session_date_et())
    book, ideas = await stored_book_and_ideas(profile)
    ideas_after = idea_after(ideas, action, on)
    # facts for the book as it would be (the symbol included), then value the trade at the latest close
    probe = book_after(book, action, None)
    facts = await gather_facts(profile, probe, ideas_after, on, providers)
    price = facts.close(action.symbol, on)
    after_book = book_after(book, action, price)
    before = evaluate(CheckInputs(profile, on, book, ideas, facts))
    after = evaluate(CheckInputs(profile, on, after_book, ideas_after, facts))
    scan = await scan_symbols(on)
    needs_quantity = action.quantity is None and any(r.kind == "max_weight" for r in profile.rules)
    check = DecisionCheck(
        strategy_id=profile.strategy_id,
        pot_label=profile.label or profile.persona,
        session_date=on,
        action=action,
        price=None if price is None else money(price),
        changes=changes(before, after, action.symbol),
        results_after=after["results"],
        data_gaps=after["data_gaps"],
        reason_missing=not (action.reason or "").strip(),
        needs_quantity=needs_quantity,
        on_attention_list=None if scan is None else action.symbol in scan,
        # before de-risking, the person sees the plan they wrote while calm
        your_plan=profile.plan if action.side in ("sell", "buy_to_cover") else None,
    )
    return check.model_dump(mode="json")
