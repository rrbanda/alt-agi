"""The one afternoon review each advise profile may run after its 16:05 check is stored.

alt-agi starts the run (``profile_reviews``). These are not Hermes cron jobs, so a
profile with no stored check does not fire a model turn.
"""

from __future__ import annotations

# skill, strategy_id, cron (US/Eastern, weekdays). Sixteen minutes apart, after the
# systematic day trader's last weekday job and after Friday's weekly review.
PROFILE_REVIEWS: tuple[tuple[str, str, str], ...] = (
    ("session-review", "ALT-DISC-01", "5 18 * * 1-5"),
    ("book-review", "ALT-SWING-01", "21 18 * * 1-5"),
    ("event-brief", "ALT-EVENT-01", "37 18 * * 1-5"),
    ("cover-review", "ALT-SHORT-01", "53 18 * * 1-5"),
    ("futures-session-review", "ALT-FUT-01", "9 19 * * 1-5"),
    ("structure-review", "ALT-OPT-01", "25 19 * * 1-5"),
    ("cycle-review", "ALT-PREM-01", "41 19 * * 1-5"),
    ("thesis-review", "ALT-FUND-01", "57 19 * * 1-5"),
    ("income-review", "ALT-INC-01", "13 20 * * 1-5"),
    ("rebalance-note", "ALT-ALLOC-01", "29 20 * * 1-5"),
    ("allocation-review", "ALT-TACT-01", "45 20 * * 1-5"),
    ("plan-check", "ALT-RET-01", "1 21 * * 1-5"),
    ("household-review", "ALT-ADV-01", "17 21 * * 1-5"),
)


def is_profile_review(skill: str, strategy_id: str) -> bool:
    """True when this skill is the scheduled review for this profile."""
    return any(item[0] == skill and item[1] == strategy_id for item in PROFILE_REVIEWS)
