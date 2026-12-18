"""Experiment-loop v1.7 forward confirmation (storage side): which promoted experiment's
forward window is due, the claim handed to the runner, and failed / expired forward claims.

``ForwardClaims`` is a mixin of ``storage.experiment_loop.ExperimentLoopRepo``; every
method runs inside the repo's transactions (``db`` = the DuckDB connection)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from alt_agi.contracts.experiments import effective_fidelity, param_fidelity
from alt_agi.market_calendar import ET, next_trading_day, previous_trading_day, session_close_et
from alt_agi.storage.experiment_loop_support import ExperimentRules, _dump, _j


def initial_forward_state(overrides: dict[str, Any], catalog: dict[str, Any] | None) -> dict[str, Any]:
    """Forward state at the merge: ``new_values`` = the overrides; ``old_values`` = the
    catalog ``current`` of each overridden parameter — only parameters the catalog actually
    lists (a missing one leaves the baseline unknown; the forward claim then refuses)."""
    params = {p["name"]: p for p in (catalog or {}).get("params") or []}
    return {
        "old_values": {n: params[n].get("current") for n in sorted(overrides) if n in params},
        "new_values": dict(overrides),
        "checked_through": None,
        "attempts": 0,
        "history": [],
        "reversal_prs": [],
    }


def forward_baseline_problem(fstate: dict[str, Any], new_values: dict[str, Any]) -> str | None:
    """None when the forward baseline (old values) covers every promoted parameter."""
    old = fstate.get("old_values")
    if not new_values:
        return "forward baseline unknown: no promoted values recorded"
    if not isinstance(old, dict):
        return "forward baseline unknown: old values were not captured at promotion"
    missing = sorted(set(new_values) - set(old))
    if missing:
        return f"forward baseline unknown: no old value for {missing}"
    return None


# Runner error code for a playbook window with no regime session (backtest/experiment_runner)
NO_REGIME_SESSIONS = "NO_REGIME_SESSIONS"


def last_completed_session(now: datetime) -> date:
    """The latest NYSE trading day whose regular session has closed at ``now``."""
    today = now.astimezone(ET).date()
    close = session_close_et(today)
    if close is not None and now >= close:
        return today
    return previous_trading_day(today)


def _set_forward_state(db, exp_id: str, fstate: dict[str, Any], now: datetime) -> None:
    db.execute(
        "UPDATE experiment_lifecycle SET forward_state=?, updated_at=? WHERE experiment_id=?",
        [_dump(fstate), now, exp_id],
    )


@dataclass(frozen=True)
class _ForwardScan:
    """One forward-claim scan: the transaction's connection, the current catalog, the last
    completed session, the scan instant and the forward config."""

    db: Any
    latest: dict[str, Any]
    last: date
    now: datetime
    cfg: dict[str, Any]


def _skip_missing_params(
    scan: _ForwardScan, exp_id: str, fstate: dict[str, Any], new_values: dict[str, Any], start: date
) -> bool:
    """True (window skipped, reason kept visible) when a promoted parameter is not in the
    current catalog — the forward run cannot run against it this cycle."""
    params = {p["name"] for p in scan.latest["catalog"].get("params") or []}
    missing = sorted(n for n in new_values if n not in params)
    if not missing:
        return False
    fstate.update(
        checked_through=scan.last.isoformat(),
        last_error=f"forward window {start}..{scan.last} skipped: {missing} not in catalog "
        f"{scan.latest['catalog_version']!r}",
    )
    _set_forward_state(scan.db, exp_id, fstate, scan.now)
    return True


def _park_unknown_baseline(scan: _ForwardScan, exp_id: str, fstate: dict[str, Any], problem: str) -> None:
    # Never default the baseline to {}: the current preset already holds the promoted
    # value, so baseline == variant would produce a false FORWARD_CONFIRMED.
    if fstate.get("baseline_unknown") == problem:
        return
    fstate.update(baseline_unknown=problem, last_error=problem)
    scan.db.execute(
        "UPDATE experiment_lifecycle SET forward_state=?, status_reasons=?, updated_at=? WHERE experiment_id=?",
        [
            _dump(fstate),
            _dump([problem + " — not forward-claimed; record the old values (operator) to resume monitoring"]),
            scan.now,
            exp_id,
        ],
    )


class ForwardClaims:
    """Forward-window claims (mixin; ``_rules`` is provided by the repo)."""

    @property
    def _rules(self) -> ExperimentRules:
        raise NotImplementedError

    def _new_values(self, fstate: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any]:
        """The promoted parameter values (captured at promotion, else the variant's)."""
        return dict(fstate.get("new_values") or self._rules.changed_params(variant))

    def _forward_due_window(
        self, scan: _ForwardScan, status: str, promoted_at: datetime, fstate: dict[str, Any]
    ) -> date | None:
        """The forward window start (first trading day after the promotion) when enough NYSE
        trading days completed since the last checked window end, else None."""
        start = next_trading_day(promoted_at.astimezone(ET).date())
        if start > scan.last:
            return None
        every = scan.cfg["confirmed_every_days"] if status == "FORWARD_CONFIRMED" else scan.cfg["every_days"]
        checked = fstate.get("checked_through")
        since = date.fromisoformat(checked) if checked else start - timedelta(days=1)
        new_days = self._rules.trading_days(since + timedelta(days=1), scan.last)
        return start if len(new_days) >= max(2, int(every)) else None

    def _forward_claim(
        self,
        scan: _ForwardScan,
        window: dict[str, Any],
        plan: dict[str, Any],
        fstate: dict[str, Any],
        variant: dict[str, Any],
    ) -> dict[str, Any]:
        """The claim a forward run is handed: window, current catalog / engine, thresholds
        with the forward trade-count minimums, baseline = old values, variant = promoted."""
        catalog, cfg = scan.latest["catalog"], scan.cfg
        params = {p["name"]: p for p in catalog.get("params") or []}
        new_values = self._new_values(fstate, variant)
        playbook = variant.get("playbook") if isinstance(variant.get("playbook"), dict) else None
        thresholds = {
            **(plan.get("thresholds") or {}),
            "min_trades": int(cfg["min_trades"]),
            "min_oos_trades": int(cfg["min_oos_trades"]),
        }
        pf = param_fidelity(catalog)
        return {
            "window": {k: v.isoformat() if isinstance(v, date) else v for k, v in window.items()},
            "catalog_version": scan.latest["catalog_version"],
            "engine_ref": catalog.get("engine_ref"),
            "fidelity": effective_fidelity(catalog),
            "param_fidelity": {n: pf.get(n, False) for n in sorted(new_values)},
            "required_corners": catalog.get("required_corners"),
            "thresholds": thresholds,
            "min_days": int(cfg["min_days"]),
            # a playbook's forward run: baseline = production, variant = the playbook
            "baseline_overrides": {} if playbook else dict(fstate.get("old_values") or {}),
            "variant_overrides": {} if playbook else new_values,
            "playbook": playbook,
            "catalog_current": {n: params[n].get("current") for n in sorted(new_values)},
        }

    def _forward_window_for(self, scan: _ForwardScan, row: tuple) -> dict[str, Any] | None:
        """The forward_state (with the claim) for one promoted experiment when its forward
        window is due and runnable against the current catalog; None otherwise (recording
        why in its forward_state when an operator must act or the window is skipped)."""
        exp_id, status, promoted_at, fstate, variant, plan = row
        fstate, variant, plan = _j(fstate) or {}, _j(variant) or {}, _j(plan) or {}
        start = self._forward_due_window(scan, status, promoted_at, fstate)
        if start is None:
            return None
        new_values = self._new_values(fstate, variant)
        problem = forward_baseline_problem(fstate, new_values)
        if problem:
            _park_unknown_baseline(scan, exp_id, fstate, problem)
            return None
        if _skip_missing_params(scan, exp_id, fstate, new_values, start):
            return None
        window = self._rules.split_window(
            self._rules.trading_days(start, scan.last), float(plan.get("split_fraction") or 0.7)
        )
        if window is None:
            return None
        fstate["claim"] = self._forward_claim(scan, window, plan, fstate, variant)
        return fstate

    def _claim_forward_sync(
        self, db, latest: dict[str, Any], principal: str, now: datetime, ttl: timedelta, cfg: dict[str, Any]
    ) -> str | None:
        """Claim the first due MONITORING / FORWARD_CONFIRMED experiment (oldest promoted).

        Due: at least ``every_days`` (``confirmed_every_days`` once FORWARD_CONFIRMED) NYSE
        trading days completed since the last checked forward window end (or since the
        promotion). Window = every trading day after the ET date of ``promoted_at`` up to the
        last completed session; split like the plan (in-sample / out-of-sample) so the result
        has the usual shape. Baseline = the old values, variant = the promoted values, run with
        the CURRENT catalog / engine."""
        scan = _ForwardScan(db, latest, last_completed_session(now), now, cfg)
        rows = db.execute(
            "SELECT experiment_id, status, promoted_at, forward_state, variant, evaluation_plan "
            "FROM experiment_lifecycle WHERE status IN ('MONITORING','FORWARD_CONFIRMED') "
            "AND promoted_at IS NOT NULL AND claim_id IS NULL ORDER BY promoted_at, experiment_id"
        ).fetchall()
        for row in rows:
            fstate = self._forward_window_for(scan, row)
            if fstate is None:
                continue
            exp_id = row[0]
            claim_id = f"clm_{uuid.uuid4().hex}"
            db.execute(
                "UPDATE experiment_lifecycle SET phase='forward', claim_id=?, claimed_by=?, claimed_at=?, "
                "claim_expires_at=?, forward_state=?, updated_at=? WHERE experiment_id=?",
                [claim_id, principal, now, now + ttl, _dump(fstate), now, exp_id],
            )
            return exp_id
        return None

    @staticmethod
    def _forward_fail_sync(db, exp_id: str, error: str, now: datetime, max_attempts: int) -> str:
        """A forward claim failed / expired: the experiment keeps its status; after
        ``max_attempts`` the window is skipped (checked_through = its end) until the next cycle."""
        r = db.execute(
            "SELECT status, forward_state FROM experiment_lifecycle WHERE experiment_id=?", [exp_id]
        ).fetchone()
        fstate = _j(r[1]) or {}
        claim = fstate.pop("claim", None) or {}
        if error.startswith(NO_REGIME_SESSIONS) or f": {NO_REGIME_SESSIONS}" in error[:200]:
            # A regime playbook's forward window held no regime session: nothing to measure
            # yet. Not a failure — mark the window checked, consume no attempt.
            fstate["checked_through"] = (claim.get("window") or {}).get("end") or fstate.get("checked_through")
            fstate["attempts"] = 0
            fstate["last_error"] = None
            fstate["last_note"] = error[:500]
            db.execute(
                "UPDATE experiment_lifecycle SET forward_state=?, claim_id=NULL, claimed_by=NULL, "
                "claimed_at=NULL, claim_expires_at=NULL, updated_at=? WHERE experiment_id=?",
                [_dump(fstate), now, exp_id],
            )
            return r[0]
        attempts = int(fstate.get("attempts") or 0) + 1
        fstate["last_error"] = error[:1000]
        if attempts >= max_attempts:
            fstate["checked_through"] = (claim.get("window") or {}).get("end") or fstate.get("checked_through")
            fstate["attempts"] = 0
            fstate["last_error"] = (
                f"forward attempts exhausted ({attempts}/{max_attempts}), window skipped: " + error[:900]
            )
        else:
            fstate["attempts"] = attempts
        db.execute(
            "UPDATE experiment_lifecycle SET forward_state=?, claim_id=NULL, claimed_by=NULL, "
            "claimed_at=NULL, claim_expires_at=NULL, last_error=?, updated_at=? WHERE experiment_id=?",
            [_dump(fstate), error[:4000], now, exp_id],
        )
        return r[0]
