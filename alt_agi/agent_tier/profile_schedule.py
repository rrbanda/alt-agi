"""The review skill of each advise profile, which may run only once its 16:05 check is stored.

Reviews are started on demand (POST /v1/agent/runs, or a Hermes job's begin_run). alt-agi does
not start them itself: they would take the single run slot the ALT-ORB-01 jobs, alert
investigations and copilot requests use. begin_run refuses a review whose check is missing.
"""

from __future__ import annotations

# (skill, strategy_id)
PROFILE_REVIEWS: tuple[tuple[str, str], ...] = (
    ("session-review", "ALT-DISC-01"),
    ("book-review", "ALT-SWING-01"),
    ("event-brief", "ALT-EVENT-01"),
    ("cover-review", "ALT-SHORT-01"),
    ("futures-session-review", "ALT-FUT-01"),
    ("structure-review", "ALT-OPT-01"),
    ("cycle-review", "ALT-PREM-01"),
    ("thesis-review", "ALT-FUND-01"),
    ("income-review", "ALT-INC-01"),
    ("rebalance-note", "ALT-ALLOC-01"),
    ("allocation-review", "ALT-TACT-01"),
    ("plan-check", "ALT-RET-01"),
    ("household-review", "ALT-ADV-01"),
)


def is_profile_review(skill: str, strategy_id: str) -> bool:
    """True when this skill is the scheduled review for this profile."""
    return any(item[0] == skill and item[1] == strategy_id for item in PROFILE_REVIEWS)
