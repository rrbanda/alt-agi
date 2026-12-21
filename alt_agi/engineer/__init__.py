"""alt-agi engineer: a Pi coding agent that opens human-gated PRs on this install's alt-agi repository (ENGINEER_REPO).

Stdlib only (the engineer image ships Node + Pi + python3, not alt-agi's server dependencies).
Deterministic code owns every GitHub-facing decision; Pi only edits code inside a fresh clone:

* ``fix-pr``          — one PR for the oldest open issue labelled BOTH ``agent-finding`` and
                         ``agent-fix`` (a human's decision), never more than 2 open agent PRs.
* ``skill-graduation`` — one PR proposing a skill the PUBLIC trading Hermes profile wrote for
                         itself (read-only mount); account-profile skills are never read.

Hard rules enforced here, not by the model: the GitHub client only lists issues/PRs, creates a
PR and adds labels (merge / review / anything else raises :class:`~alt_agi.engineer.github.SafetyError`);
pushes go only to ``agent/...`` branches; Pi runs with a scrubbed environment and a git config
without the credential helper, so only this runner can push. GitHub enforces the rest: the
``altoguarda-engineer`` App is installed on alt-agi only and is not an admin, and ``protect-main``
requires a human approval, so nothing this code does can reach ``main``.
"""
