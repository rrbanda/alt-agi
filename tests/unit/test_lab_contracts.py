"""Strategy Lab idea states (spec 0017): fixed edges only."""

from __future__ import annotations

import itertools

from alt_agi.contracts.lab import ALLOWED, TERMINAL, IdeaState, can_move

S = IdeaState


def test_idea_states_only_move_forward_or_back_to_feedback():
    order = list(S)
    for old, new in itertools.product(S, S):
        if can_move(old, new):
            # forward along the lifecycle, or back to FEEDBACK / RESEARCHING (the owner refines)
            back = (old, new) in {(S.FEEDBACK, S.RESEARCHING), (S.SPEC_READY, S.FEEDBACK)}
            assert order.index(new) > order.index(old) or back, (old, new)
    assert not can_move(S.APPROVED, S.FEEDBACK)  # an approved spec never goes back
    assert not can_move(S.FAILED, S.RESEARCHING) and not can_move(S.PASSED, S.TESTING)
    assert all(not ALLOWED[t] for t in TERMINAL)


def test_idea_states_follow_the_full_lifecycle():
    path = [S.DRAFT, S.RESEARCHING, S.FEEDBACK, S.RESEARCHING, S.FEEDBACK, S.SPEC_READY, S.APPROVED,
            S.BUILDING, S.TESTING, S.PASSED]
    assert all(can_move(a, b) for a, b in itertools.pairwise(path))
    assert can_move(S.TESTING, S.FAILED) and can_move(S.BUILDING, S.FAILED)
    reachable, frontier = {S.DRAFT}, [S.DRAFT]
    while frontier:
        for nxt in ALLOWED[frontier.pop()]:
            if nxt not in reachable:
                reachable.add(nxt)
                frontier.append(nxt)
    assert reachable == set(S)
