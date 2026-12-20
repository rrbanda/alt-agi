"""Value-check use cases behind ``GET /v1/analytics/{intelligence-gate,levers}``.

Loads the account-scoped evidence (TRADE_OUTCOME / DECISION snapshots, CandidateRanking
records, SIGNALS / SKIP_REPLAY snapshots) under the caller's environment isolation and
hands it to the pure computations in ``analytics.intel_gate_value`` /
``analytics.lever_value``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from alt_agi.analytics import intel_gate_value as gate
from alt_agi.analytics import lever_value as levers
from alt_agi.services.profiles import ORB_GATE_ONLY, is_orb_gate
from alt_agi.services.provenance import trusted_evidence_sql
from alt_agi.storage.duckdb_repositories import AccountEvidenceQueries, EvidenceWindow, isolation_clause


@dataclass
class GateInputs:
    trade_snapshots: list[dict[str, Any]] = field(default_factory=list)
    decision_snapshots: list[dict[str, Any]] = field(default_factory=list)
    ranking_records: list[dict[str, Any]] = field(default_factory=list)


async def load_inputs(
    db, *, environment: str | None, strategy_id: str | None, start: str | None = None, end: str | None = None
) -> GateInputs:
    """Read the three inputs under ``isolation_clause(environment)`` (fail closed: no
    environment → PUBLIC_OBSERVATION only, which carries no account-scoped trades)."""
    iso_sql, iso_params = isolation_clause(environment, True)
    # defense in depth: account-sourced rows from trusted producers only (a PUBLIC_OBSERVATION
    # or untrusted-producer TRADE_OUTCOME / DECISION must never move a verdict)
    trusted = {st: trusted_evidence_sql(st) for st in ("TRADE_OUTCOME", "DECISION")}

    trades, decisions, ranks = await AccountEvidenceQueries(db).gate_inputs(
        isolation=(iso_sql, iso_params), trusted=trusted, window=EvidenceWindow(strategy_id, start, end)
    )
    return GateInputs(trades, decisions, ranks)


async def load_signal_snapshots(
    db,
    *,
    environment: str | None,
    strategy_id: str | None,
    start: str | None = None,
    end: str | None = None,
    snapshot_type: str = "SIGNALS",
) -> list[dict[str, Any]]:
    """SIGNALS (or SKIP_REPLAY) snapshots under the caller's environment isolation (fail
    closed). SKIP_REPLAY rows are research (SHADOW_SIMULATION) and are read only for an
    explicit account environment, scoped to it."""
    research = snapshot_type == "SKIP_REPLAY"
    if research and environment not in ("paper", "live"):
        return []
    iso_sql, iso_params = isolation_clause(environment, not research)
    # replays: only the drift monitor's SHADOW_SIMULATION rows (never fixtures)
    # SIGNALS: account-sourced rows from trusted producers; SKIP_REPLAY: the runner's
    # SHADOW_SIMULATION rows only (never fixtures / PUBLIC_OBSERVATION / other principals)
    return await AccountEvidenceQueries(db).typed_snapshots(
        snapshot_type,
        isolation=(iso_sql, iso_params),
        trusted=trusted_evidence_sql(snapshot_type),
        window=EvidenceWindow(strategy_id, start, end),
    )


async def intelligence_gate_value(
    db,
    *,
    environment: str | None = "paper",
    strategy_id: str | None = "ALT-ORB-01",
    start: str | None = None,
    end: str | None = None,
    cfg: gate.GateValueConfig | None = None,
) -> dict[str, Any]:
    if not await is_orb_gate(db, strategy_id):
        report = gate.evaluate((), (), (), cfg, environment=environment, strategy_id=strategy_id, start=start, end=end)
        report["verdict"]["verdict"] = "COLLECTING"
        report["verdict"]["reason"] = ORB_GATE_ONLY
        return report
    inputs = await load_inputs(db, environment=environment, strategy_id=strategy_id, start=start, end=end)
    return gate.evaluate(
        inputs.trade_snapshots,
        inputs.decision_snapshots,
        inputs.ranking_records,
        cfg,
        environment=environment,
        strategy_id=strategy_id,
        start=start,
        end=end,
    )


async def lever_registry(
    db,
    *,
    environment: str | None = "paper",
    strategy_id: str | None = "ALT-ORB-01",
    start: str | None = None,
    end: str | None = None,
    lever_id: str | None = None,
    cfg: levers.LeverValueConfig | None = None,
) -> dict[str, Any]:
    if not await is_orb_gate(db, strategy_id):
        report = levers.evaluate(
            (), (), cfg, environment=environment, strategy_id=strategy_id, start=start, end=end, lever_id=lever_id
        )
        report["levers"] = []
        report["trades"] = []
        report["missing"] = [ORB_GATE_ONLY]
        report["caveats"] = [ORB_GATE_ONLY, *report["caveats"]]
        return report
    inputs = await load_inputs(db, environment=environment, strategy_id=strategy_id, start=start, end=end)
    signals = await load_signal_snapshots(db, environment=environment, strategy_id=strategy_id, start=start, end=end)
    replays = await load_signal_snapshots(
        db, environment=environment, strategy_id=strategy_id, start=start, end=end, snapshot_type="SKIP_REPLAY"
    )
    return levers.evaluate(
        inputs.trade_snapshots,
        inputs.decision_snapshots,
        cfg,
        environment=environment,
        strategy_id=strategy_id,
        start=start,
        end=end,
        lever_id=lever_id,
        signal_snapshots=signals,
        replay_snapshots=replays,
    )
