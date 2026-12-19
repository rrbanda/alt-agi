"""Payload trimming policy for agent reads (token cost).

Every byte a read tool returns is paid for in LLM tokens, usually several times over a
run (the conversation is re-sent each turn). Read tools therefore return compact JSON
and, by default, summaries; the full object is one get_* / include_full call away. The
evidence ledger records exactly the (trimmed) payload the agent was shown.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.agent_tier.read_evidence import parse_ts

_ET = ZoneInfo("America/New_York")


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


_SUMMARY_TEXT = 200  # max chars of a free-text field in a summary
_NEWS_TEXT = 400  # max chars of a news description
_MAX_SCALARS = 12  # max typed_output scalar fields in an intelligence summary


def _clip(value: Any, n: int = _SUMMARY_TEXT) -> Any:
    if isinstance(value, str) and len(value) > n:
        return value[: n - 1] + "…"
    return value


def summarize_typed_output(typed: Any) -> dict[str, Any]:
    """Key typed fields: top-level scalars (clipped) and list/dict sizes (``n_<field>``)."""
    if not isinstance(typed, dict):
        return {}
    out: dict[str, Any] = {}
    for key, val in typed.items():
        if len(out) >= _MAX_SCALARS:
            break
        if isinstance(val, (str, int, float, bool)) or val is None:
            if val not in (None, ""):
                out[key] = _clip(val, 120)
        elif isinstance(val, (list, dict)) and val:
            out[f"n_{key}"] = len(val)
    return out


def summarize_intelligence(rec: dict[str, Any]) -> dict[str, Any]:
    ctx = rec.get("context") or {}
    return {
        k: v
        for k, v in {
            "intelligence_id": rec.get("intelligence_id"),
            "skill_name": rec.get("skill_name"),
            "typed_output_type": rec.get("typed_output_type"),
            "status": rec.get("status"),
            "model_id": rec.get("model_id"),
            "source_type": ctx.get("source_type"),
            "session_date": ctx.get("session_date"),
            "as_of": rec.get("as_of"),
            "supersedes_id": rec.get("supersedes_id"),
            "summary": _clip(rec.get("summary")),
            "key_fields": summarize_typed_output(rec.get("typed_output")),
            "n_limitations": len(rec.get("limitations") or []),
        }.items()
        if v not in (None, "", {})
    }


def _payload_shape(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    return {k: (len(v) if isinstance(v, (list, dict)) else _clip(v, 80)) for k, v in list(payload.items())[:20]}


def summarize_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: snap.get(k)
        for k in (
            "snapshot_id",
            "snapshot_type",
            "source_type",
            "strategy_id",
            "session_date",
            "observed_at",
            "available_at",
            "quality",
        )
        if snap.get(k) not in (None, "")
    }
    ctx = snap.get("context") or {}
    for k in ("strategy_id", "session_date", "environment"):
        if ctx.get(k) and k not in out:
            out[k] = ctx[k]
    out["payload_shape"] = _payload_shape(snap.get("payload"))
    return out


def summarize_experiment(row: dict[str, Any]) -> dict[str, Any]:
    spec = _as_dict(row.get("spec"))
    variant = _as_dict(row.get("variant"))
    return {
        k: v
        for k, v in {
            "experiment_id": row.get("experiment_id"),
            "hypothesis": _clip(row.get("hypothesis")),
            "status": row.get("status"),
            "phase": row.get("phase"),
            "overrides": variant.get("overrides"),
            "playbook": variant.get("playbook"),
            "catalog_version": row.get("catalog_version"),
            "verdict": row.get("verdict"),
            "replication_verdict": row.get("replication_verdict"),
            "mode_verdicts": row.get("mode_verdicts"),
            "replication_mode_verdicts": row.get("replication_mode_verdicts"),
            "provisional": row.get("provisional") or None,
            "sensitivity": row.get("sensitivity"),
            "promoted_at": row.get("promoted_at"),
            "forward_verdict": row.get("forward_verdict"),
            "forward_days": row.get("forward_days"),
            "reversal_pr_url": row.get("reversal_pr_url"),
            "status_reasons": [_clip(r, 200) for r in row.get("status_reasons") or []][:5] or None,
            "proposed_change": _clip(spec.get("proposed_change")),
            "producer_run_id": spec.get("producer_run_id"),
            "created_at": row.get("created_at"),
        }.items()
        if v not in (None, "")
    }


def summarize_items(data: Any, fn: Callable[[dict[str, Any]], Any]) -> Any:
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return {**data, "items": [fn(i) for i in data["items"] if isinstance(i, dict)], "summarized": True}
    return data


_DAILY_EXTRA_COLUMNS = ("opens", "highs", "lows", "volumes")


def _round_str(value: Any, places: int) -> Any:
    """Round a decimal string (Yahoo returns carry ~28 significant digits)."""
    if not isinstance(value, str):
        return value
    try:
        return format(round(Decimal(value), places).normalize(), "f")
    except (InvalidOperation, ValueError):
        return value


def trim_daily_bars(data: Any, include_ohlcv: bool) -> Any:
    """Daily bars: dates/closes/returns + scalar stats; OHLV columns only on request.
    Returns are rounded to 6 dp and closes to 4 dp (the ledger records the rounded view)."""
    if not isinstance(data, dict) or not isinstance(data.get("symbols"), dict):
        return data
    syms = {}
    for sym, sd in data["symbols"].items():
        if isinstance(sd, dict):
            sd = {k: v for k, v in sd.items() if include_ohlcv or k not in _DAILY_EXTRA_COLUMNS}
            if isinstance(sd.get("returns"), list):
                sd["returns"] = [_round_str(r, 6) for r in sd["returns"]]
            if isinstance(sd.get("closes"), list):
                sd["closes"] = [_round_str(c, 4) for c in sd["closes"]]
        syms[sym] = sd
    out = {**data, "symbols": syms}
    if not include_ohlcv:
        out["omitted_columns"] = list(_DAILY_EXTRA_COLUMNS)
    return out


def _bars_by_et_day(raw: list[Any]) -> dict[str, list[dict[str, Any]]]:
    by_day: dict[str, list[dict[str, Any]]] = {}
    for bar in raw:
        ts = parse_ts(bar.get("t")) if isinstance(bar, dict) else None
        if ts is not None:
            local = ts.astimezone(_ET)
            by_day.setdefault(local.date().isoformat(), []).append({**bar, "_et": local.strftime("%H:%M")})
    return by_day


def _bar_columns(bars: list[dict[str, Any]]) -> dict[str, list[Any]]:
    return {
        "times_et": [b["_et"] for b in bars],
        "opens": [_round_str(b.get("o"), 4) for b in bars],
        "highs": [_round_str(b.get("h"), 4) for b in bars],
        "lows": [_round_str(b.get("l"), 4) for b in bars],
        "closes": [_round_str(b.get("c"), 4) for b in bars],
        "volumes": [b.get("v") for b in bars],
    }


def trim_intraday(data: Any, session_date: str | None) -> Any:
    """Intraday bars of ONE ET session as compact columns (times as ET HH:MM; prices 4 dp):
    ``session_date`` (default: the latest session in the data). calc paths look like
    ``payload.closes[0:3]``."""
    if not isinstance(data, dict) or not isinstance(data.get("bars"), list):
        return data
    by_day = _bars_by_et_day(data["bars"])
    day = session_date or (max(by_day) if by_day else None)
    bars = by_day.get(day or "", [])
    out = {k: v for k, v in data.items() if k != "bars"}
    out.update(
        {"session_date": day, "bar_count": len(bars), **_bar_columns(bars), "sessions_available": sorted(by_day)}
    )
    if not bars:
        out["limitations"] = [*out.get("limitations", []), f"NO_BARS_FOR_SESSION: {day} not in the last 5 days"]
    return out


_PIPELINE_KEEP = ("enabled", "running", "last_check", "last_run_session", "last_run_result", "last_error")
_ALERT_KEEP = ("alertname", "severity", "status", "source", "environment", "summary", "starts_at", "last_seen")


def ops_status_view(pipeline: Any, freshness: Any, alerts: Any) -> dict[str, Any]:
    """get_ops_status payload: pipeline summary (+ the last 5 runs), freshness checks and
    the firing alerts — compact (the full REST bodies carry config and history)."""
    pipe = pipeline if isinstance(pipeline, dict) else {}
    fresh = freshness if isinstance(freshness, dict) else {}
    alert_body = alerts if isinstance(alerts, dict) else {}
    raw_recent = pipe.get("recent_runs")
    recent: list[Any] = raw_recent if isinstance(raw_recent, list) else []
    firing = [
        {k: a.get(k) for k in _ALERT_KEEP if a.get(k) is not None}
        for a in alert_body.get("alerts") or []
        if isinstance(a, dict) and a.get("status") == "firing"
    ]
    return {
        "pipeline": {**{k: pipe.get(k) for k in _PIPELINE_KEEP}, "recent_runs": recent[-5:]},
        "freshness": {k: fresh.get(k) for k in ("session_date", "is_trading_day", "evaluated_at", "overall", "checks")},
        "alerts_firing": firing,
        "monitoring": alert_body.get("monitoring"),
    }


def trim_news(data: Any) -> Any:
    if not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        return data
    keep = ("title", "description", "published_at", "source", "url", "symbols", "provider", "relevance")
    arts = [
        {k: _clip(a.get(k), _NEWS_TEXT) for k in keep if a.get(k) not in (None, "", [])}
        for a in data["articles"]
        if isinstance(a, dict)
    ]
    return {**data, "articles": arts}


def _et_date(value: Any) -> str | None:
    """ET calendar date of an ISO timestamp (or the date itself for a YYYY-MM-DD string)."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    if len(value) == 10:
        return value
    ts = parse_ts(value)
    if ts is None:
        return value[:10]
    return ts.astimezone(ZoneInfo("America/New_York")).date().isoformat()


def mark_after_session(data: Any, session_date: str) -> Any:
    """Tag news / filings dated after the run's session date (ET). The providers take no
    upper date bound, so a review of an earlier session also receives later items;
    ``after_session_date: true`` marks what the pre-open pipeline could not have seen."""
    if not isinstance(data, dict):
        return data
    key = "articles" if isinstance(data.get("articles"), list) else "filings"
    items = data.get(key)
    if not isinstance(items, list):
        return data
    marked = []
    for item in items:
        if isinstance(item, dict):
            when = _et_date(item.get("published_at") or item.get("accepted_at") or item.get("filed_at"))
            item = {**item, "after_session_date": bool(when and when > session_date)}
        marked.append(item)
    return {
        **data,
        key: marked,
        "as_of_session_date": session_date,
        "as_of_note": (
            "provider has no upper date bound: items with after_session_date=true were "
            "published after the reviewed session and were not available to the pipeline"
        ),
    }


def summarize_session(data: Any) -> Any:
    """Session overview: per-skill key typed fields only (get_intelligence for detail)."""
    skills = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(skills, dict):
        return data
    return {**data, "skills": {name: _skill_overview(e) for name, e in skills.items()}}


def _skill_overview(e: Any) -> Any:
    if not (isinstance(e, dict) and e.get("has_record")):
        return e
    return {
        **{k: v for k, v in e.items() if k != "typed_output"},
        "summary": _clip(e.get("summary")),
        "key_fields": summarize_typed_output(e.get("typed_output")),
    }


def item_ids(data: Any, key: str) -> list[str]:
    items = data.get("items") if isinstance(data, dict) else None
    return [str(i[key]) for i in items or [] if isinstance(i, dict) and i.get(key)][:50]


def omit_trades(data: Any, include_trades: bool) -> Any:
    """Value-check results without their per-trade rows (count kept) unless requested."""
    if not include_trades and isinstance(data, dict):
        return {**data, "trades": [], "trades_omitted": len(data.get("trades") or [])}
    return data
