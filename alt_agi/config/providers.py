"""Providers group: outbound data sources (alt-backend reader, public market data)."""

from __future__ import annotations

from pydantic import AliasChoices, BaseModel, Field, SecretStr

from alt_agi.config._types import OptionalUrl


class ProviderSettings(BaseModel):
    BACKEND_BASE_URL: OptionalUrl = ""
    BACKEND_READ_TOKEN: SecretStr = SecretStr("")
    # Canonical names carry the ALT_AGI_ prefix; the unprefixed names are accepted for
    # backwards compatibility with older compose files.
    MARKETAUX_API_TOKEN: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("ALT_AGI_MARKETAUX_API_TOKEN", "MARKETAUX_API_TOKEN"),
    )
    SEC_EDGAR_USER_AGENT: str = Field(
        default="",
        validation_alias=AliasChoices("ALT_AGI_SEC_EDGAR_USER_AGENT", "SEC_EDGAR_USER_AGENT"),
    )
    # BLS rejects anonymous scripted clients; its policy asks for a User-Agent with contact
    # details. Used for the BLS release-schedule iCal (CPI/PPI/NFP dates in EventCalendar).
    # Falls back to SEC_EDGAR_USER_AGENT; when both are empty the BLS source is skipped.
    BLS_USER_AGENT: str = ""
    # Polymarket macro odds for the EventCalendar — LOG-ONLY (no decision reads them).
    # JSON list of FIXED markets: [{"event_type": "FOMC_DECISION"|"CPI", "date": "YYYY-MM-DD",
    # "slug": "<gamma market slug>"}]. Empty (default) = disabled; no free-text search.
    POLYMARKET_MARKETS: str = ""
    YAHOO_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0)  # per-request timeout for yfinance history() calls
    # News fallback (services/news.py): when Marketaux is not configured or fails, read the
    # free Yahoo headline RSS per symbol (relevance-filtered). false = Marketaux only. The
    # deterministic catalyst classification keeps using Marketaux only; Yahoo-derived
    # catalysts are recorded as news_shadow_* features until promoted.
    NEWS_FALLBACK_ENABLED: bool = True

    # GET /v1/market-data/catalyst-vetoes: per-principal budget of symbols (not requests)
    # checked per rolling window — each uncached symbol costs up to two SEC EDGAR requests.
    CATALYST_VETO_SYMBOL_BUDGET: int = Field(default=300, ge=1)
    CATALYST_VETO_BUDGET_WINDOW_SECONDS: int = Field(default=60, ge=1)
    # Read-only paper account for one advise profile. Empty strategy id disables the 16:02 import.
    # The host must be the Alpaca paper API. This client never submits an order.
    PAPER_ACCOUNT_STRATEGY_ID: str = ""
    ALPACA_API_KEY: SecretStr = SecretStr("")
    ALPACA_API_SECRET: SecretStr = SecretStr("")
    ALPACA_BASE_URL: str = "https://paper-api.alpaca.markets"
    # The paper account number this import is allowed to read. Unset disables the import,
    # so it cannot silently read the account the opening-range worker trades.
    ALPACA_EXPECTED_ACCOUNT_NUMBER: str = ""
