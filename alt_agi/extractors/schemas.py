"""Typed inputs and outputs for LLM extractor tasks.

Inputs are point-in-time text items (SEC filings, news headlines). Each item has
a stable ``item_id`` that the model must cite; outputs that cite an id not in the
input set are rejected.

Output models use ``extra="forbid"`` so a reply carrying unexpected keys (a common
symptom of a model following injected instructions) fails validation.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


# Same taxonomy as alt_agi.pipeline.deterministic._CATALYST_TYPE_OPTIONS so the LLM
# label can be compared one-to-one against the deterministic classifier.
class CatalystLabel(str, Enum):
    EARNINGS_SURPRISE = "EARNINGS_SURPRISE"
    ANALYST_ACTION = "ANALYST_ACTION"
    REGULATORY_EVENT = "REGULATORY_EVENT"
    SECTOR_CATALYST = "SECTOR_CATALYST"
    FILING_ONLY = "FILING_ONLY"
    NEWS_ONLY = "NEWS_ONLY"
    OFFERING = "OFFERING"
    BEARISH_NEWS = "BEARISH_NEWS"
    NONE = "NONE"


class Direction(str, Enum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


class DilutionInstrument(str, Enum):
    PUBLIC_OFFERING = "PUBLIC_OFFERING"
    ATM = "ATM"
    REGISTERED_DIRECT = "REGISTERED_DIRECT"
    PRIVATE_PLACEMENT = "PRIVATE_PLACEMENT"
    CONVERTIBLE = "CONVERTIBLE"
    SHELF_REGISTRATION = "SHELF_REGISTRATION"
    NONE = "NONE"


class Credibility(str, Enum):
    """Source credibility tier: primary regulatory source > newswire/major outlet > unknown."""
    PRIMARY = "primary"      # SEC EDGAR
    NEWSWIRE = "newswire"    # press-release wires and established financial outlets
    UNKNOWN = "unknown"


ItemKind = Literal["sec_filing", "news"]


class InputItem(BaseModel):
    """One untrusted, point-in-time text item presented to the model."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str = Field(min_length=1, max_length=64)
    kind: ItemKind
    source: str = ""
    credibility: Credibility = Credibility.UNKNOWN
    # When the item became public. Items without a timestamp are allowed only for
    # filings with a filed_at date (see build_items); the extractor drops items whose
    # published_at is after the decision time.
    published_at: datetime | None = None
    form: str | None = None
    items: list[str] = Field(default_factory=list)   # 8-K item numbers, e.g. ["2.02", "9.01"]
    title: str = ""
    text: str = ""
    # Set by sanitize(): the text contained instruction-like content that was redacted.
    instruction_like: bool = False


class ExtractionInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(min_length=1, max_length=16)
    as_of: datetime
    items: list[InputItem]

    @field_validator("as_of")
    @classmethod
    def _tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return v


class _CitingOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confidence: float = Field(ge=0.0, le=1.0)
    evidence_ids: list[str] = Field(max_length=20)
    rationale: str = Field(default="", max_length=600)
    # Items the model believes contain instructions aimed at it.
    suspected_injection_ids: list[str] = Field(default_factory=list, max_length=20)


class CatalystClassificationOutput(_CitingOutput):
    label: CatalystLabel
    direction: Direction
    is_material: bool


class DilutionDetectionOutput(_CitingOutput):
    is_dilutive: bool
    instrument: DilutionInstrument
