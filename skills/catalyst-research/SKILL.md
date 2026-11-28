---
name: catalyst-research
version: 1.0.0
skill_id: ALT-AGI-SKILL-02
output_type: CatalystAssessment
---

# Skill: catalyst-research

## Purpose

Identify and classify company-specific catalysts for strategy candidates. Output is factual
and sourced — it does not claim that any catalyst caused a price movement without evidence.

## Invocation conditions

- Run after CANDIDATES snapshot is frozen and before opportunity-ranking.
- Requires CANDIDATES and NEWS snapshots with available_at ≤ as_of.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| candidate_symbols | CANDIDATES snapshot | List of symbols to research |
| news_articles | NEWS snapshot or Marketaux | Filtered by symbol and session date |
| sec_filings | SEC EDGAR adapter | 8-K, earnings, material events |
| session_date | SESSION snapshot | Date boundary for temporal filtering |

## Available tools (implemented)

- `adapters.sec_edgar.SecEdgarAdapter.recent_filings` — 8-K, earnings filings
- `adapters.sec_edgar.SecEdgarAdapter.cik_for_ticker` — symbol → CIK lookup
- `adapters.marketaux.MarketauxAdapter.news_for_symbols` — financial news (optional)
- `API: POST /v1/analytics/market` — for market context

## Deterministic analytical procedure

1. For each candidate symbol:
   a. Look up CIK using SEC EDGAR.
   b. Retrieve recent 8-K, earnings, proxy filings (filed in last 5 trading days).
   c. Apply temporal filter: only filings with filed_at ≤ session_date.
   d. Retrieve news via Marketaux (if configured and within rate limit).
   e. Apply temporal filter: only articles with published_at ≤ as_of.
   f. Classify: 8-K earnings → EARNINGS; guidance change → GUIDANCE;
      material agreement → SEC_FILING; regulatory → REGULATORY; other → OTHER.
   g. Deduplicate: group by symbol and filing accession_no.
   h. Assign status: CONFIRMED if SEC filing found; UNVERIFIED if news-only;
      CONFLICTING if SEC and news contradict; NONE_FOUND if no items.
2. Build EvidenceEntry for each filing/article used.
3. Publish CatalystAssessment.

## Evidence requirements

- Each CatalystItem must reference evidence_ids.
- Filing evidence must include accession_no and filed_at as source_reference.
- News evidence must include article uuid and published_at.
- Temporal constraint: evidence observed_at ≤ as_of.

## Structured output contract

```json
{
  "catalysts": [
    {
      "symbol": "AAPL",
      "status": "CONFIRMED",
      "category": "EARNINGS",
      "publication_time": "2026-01-01T06:00:00+00:00",
      "availability_time": "2026-01-01T06:05:00+00:00",
      "source_reference": "0000320193-26-000001",
      "factual_summary": "Apple Inc. filed 8-K reporting Q1 FY26 earnings.",
      "evidence_ids": ["ev-sec-001"]
    }
  ]
}
```

## Missing-data handling

- Marketaux unavailable → news_only catalysts omitted; limitation documented.
- SEC EDGAR unavailable → all statuses → UNKNOWN; limitation documented.
- CIK not found → status=UNKNOWN for that symbol.
- No items found after filtering → status=NONE_FOUND (not an error).

## Limitations

- SEC EDGAR data may lag actual filing by minutes to hours.
- Marketaux free tier is capped at 100 requests/day, 3 results/request.
- Does not claim catalyst caused the ORB signal — correlation is unverified.
- News source accuracy is not independently verified by this skill.
