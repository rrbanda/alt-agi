---
name: catalyst-research
description: "Research company-specific catalysts (earnings, SEC filings, guidance, regulatory events) for ALT-ORB-01 strategy candidates. Load when asked to find catalysts, research company news, or identify material events for today's candidate symbols."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, catalysts, SEC-EDGAR, news, earnings, ALT-ORB-01]
    category: finance
    related_skills: [market-regime, opportunity-ranking]
---

# Catalyst Research

Identify and classify company-specific catalysts for the frozen ALT-ORB-01
strategy candidate set. Output is factual and sourced — it does not claim that
any catalyst caused a price movement without evidence. Publish a typed
`CatalystAssessment` per symbol.

**Catalyst status must be distinguished: CONFIRMED (SEC filing), UNVERIFIED
(news-only), CONFLICTING (contradictory sources), NONE_FOUND, or UNKNOWN.**

## When to Use

Load this skill when:
- A CANDIDATES snapshot is frozen and opportunity-ranking is about to run.
- Asked to research company news or catalysts for ORB candidate symbols.
- Running a pre-session intelligence workflow for ALT-ORB-01.
- The opportunity-ranking skill requests catalyst context for ranking adjustments.

Skip when:
- No CANDIDATES snapshot exists for today's session.
- Already run this session and a valid CatalystAssessment exists for all candidates.

## Prerequisites

- A frozen CANDIDATES snapshot published to the intelligence store.
- `httpx call to /v1/get_sec_filings` requires SEC EDGAR to be reachable.
- `httpx call to /v1/get_financial_news` is optional (requires MARKETAUX_API_TOKEN).

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `httpx call to /v1/list_snapshots` | Find today's CANDIDATES snapshot |
| `httpx call to /v1/get_snapshot` | Load the candidate list |
| `httpx call to /v1/get_sec_filings` | Retrieve 8-K, earnings filings from SEC EDGAR |
| `httpx call to /v1/get_financial_news` | Retrieve financial news via Marketaux (optional) |
| `httpx call to /v1/publish_intelligence` | Publish the CatalystAssessment record |
| `httpx call to /v1/list_intelligence` | Check for existing catalyst assessment |

## Procedure

1. **Check for existing record** — call `httpx call to /v1/list_intelligence` with
   `typed_output_type=CatalystAssessment` and `session_date=<today>`.
   If valid, report it and stop.

2. **Load CANDIDATES snapshot** — call `httpx call to /v1/list_snapshots` with
   `snapshot_type=CANDIDATES`. Extract the list of candidate symbols.

3. **For each symbol** (use `web_search` and `httpx call to /v1/get_sec_filings`):
   a. Look up the company's CIK via SEC EDGAR.
   b. Retrieve 8-K, 10-Q, earnings, and guidance filings from the past 5 trading days.
   c. Apply temporal filter: only filings with `filed_at` ≤ session date.
   d. Optionally retrieve news via `httpx call to /v1/get_financial_news` with
      `published_after` = 5 trading days ago.
   e. Classify catalyst category:
      - 8-K earnings → EARNINGS
      - Guidance change in 8-K → GUIDANCE
      - Material agreement, acquisition → SEC_FILING
      - Regulatory action → REGULATORY
      - Macro/industry context → MACRO
   f. Assign status:
      - CONFIRMED: SEC filing found with accession number.
      - UNVERIFIED: News only, no SEC corroboration.
      - CONFLICTING: SEC and news contradict each other (describe both).
      - NONE_FOUND: No items after filtering.
      - UNKNOWN: Sources unreachable.

4. **Deduplicate** — group by symbol + filing accession_no. Keep one entry per
   underlying event; attach all corroborating sources.

5. **Build evidence list** — record each filing with accession_no, filed_at,
   and each news article with uuid and published_at as `source_reference`.

6. **Publish intelligence** — call `httpx call to /v1/publish_intelligence` with:
   - `skill_name`: `catalyst-research`
   - `typed_output_type`: `CatalystAssessment`
   - All catalyst items with evidence IDs and limitations.

## Evidence Requirements

- Each CatalystItem must list `evidence_ids`.
- Filing evidence must include accession_no and filed_at.
- News evidence must include article uuid and published_at.
- Temporal constraint: evidence `observed_at` ≤ `as_of`.

## Missing-Data Behavior

- Marketaux unavailable → news-only catalysts omitted; limitation documented.
- SEC EDGAR unavailable → all statuses set to UNKNOWN; limitation documented.
- CIK not found for symbol → status=UNKNOWN for that symbol.
- No items after filtering → status=NONE_FOUND (not an error).

## Pitfalls

- Do not claim a catalyst caused an ORB breakout without price-movement evidence.
- Do not synthesize a catalyst from vague search snippets — require a primary source.
- Publication timestamps differ from market availability timestamps — record both.
- Deduplicate by underlying corporate event, not article count.

## Limitations

- SEC EDGAR data may lag actual filing by minutes to hours.
- Marketaux free tier is capped at 100 requests/day, 3 results per request.
- Does not assert causal relationship between catalyst and intraday price move.
