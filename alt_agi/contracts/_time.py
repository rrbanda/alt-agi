"""Timestamp normalisation shared by the contract models."""

from __future__ import annotations

from datetime import UTC, datetime


def aware_utc(v: datetime | None) -> datetime | None:
    """A timezone-aware timestamp in UTC (None passes); a naive timestamp is refused."""
    if v is None:
        return v
    if v.tzinfo is None:
        msg = "timestamps must be timezone-aware"
        raise ValueError(msg)
    return v.astimezone(UTC)
