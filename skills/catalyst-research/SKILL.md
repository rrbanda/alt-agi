---
name: catalyst-research
description: "Research company catalysts for today's strategy candidates"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, catalysts, SEC-EDGAR, news, earnings]
    category: finance
    related_skills: [market-regime, opportunity-ranking]
required_environment_variables:
  - name: ALT_AGI_API_URL
    prompt: "alt-agi service URL"
    default: "http://127.0.0.1:8090"
    required_for: all
  - name: ALT_AGI_API_TOKEN
    prompt: "Bearer token for alt-agi API"
    required_for: all
  - name: ALT_AGI_STRATEGY_ID
    prompt: "Strategy identifier"
    default: "ALT-ORB-01"
    required_for: all
---

# Catalyst Research

Identify and classify company-specific catalysts for the frozen strategy candidate set.
Output is factual and sourced — it does not claim that any catalyst caused a price movement
without evidence. Publish a typed `CatalystAssessment`.

**Catalyst status must be distinguished: CONFIRMED (SEC filing with accession number),
UNVERIFIED (news-only, no SEC corroboration), CONFLICTING (earnings within 2 days OR
contradictory sources), NONE_FOUND, or UNKNOWN (sources unreachable).**

**All data access goes through the alt-agi REST API. Never call SEC EDGAR or Marketaux
directly — use `/v1/market-data/sec-filings` and `/v1/market-data/news`.**

## When to Use

Load when:
- A CANDIDATES snapshot is frozen and opportunity-ranking is about to run.
- Asked to research company news or catalysts for strategy candidate symbols.
- Running a pre-session intelligence workflow.
- The opportunity-ranking skill requests catalyst context for ranking adjustments.

Skip when:
- No CANDIDATES snapshot exists for today's session.
- Already run this session and a valid CatalystAssessment exists for all candidates.

## Prerequisites

- A frozen CANDIDATES snapshot published to the intelligence store.
- SEC EDGAR reachable (required for CONFIRMED status; UNKNOWN otherwise).
- MARKETAUX_API_TOKEN configured (optional — news absent if not configured).

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/snapshots` | Find today's CANDIDATES snapshot |
| `GET /v1/snapshots/{id}` | Load the candidate list |
| `GET /v1/market-data/sec-filings` | Retrieve 8-K, earnings filings from SEC EDGAR |
| `GET /v1/market-data/news` | Retrieve financial news via Marketaux (optional) |
| `POST /v1/intelligence` | Publish the CatalystAssessment record |
| `GET /v1/intelligence` | Check for existing catalyst assessment |

## Procedure

### 1. Check for existing record
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

environment = os.environ.get("ALT_AGI_ENVIRONMENT", "paper")
r = httpx.get(f"{BASE}/v1/intelligence",
              params={"typed_output_type": "CatalystAssessment",
                      "strategy_id": strategy_id, "environment": environment,
                      "exclude_expired": "true"},
              headers=HEADERS, timeout=15)
records = r.json().get("items", [])

agent_records = [rec for rec in records if rec.get("model_id", "") != "deterministic"]
tier1_record  = next((rec for rec in records if rec.get("model_id") == "deterministic"), None)

if agent_records:
    print(json.dumps({"status": "skipped", "reason": "agent-quality catalyst record exists",
                      "record_id": agent_records[0].get("intelligence_id")}))
    exit(0)

supersedes_id = tier1_record.get("intelligence_id") if tier1_record else None
tier1_catalysts = (tier1_record.get("typed_output") or {}).get("catalysts", []) if tier1_record else []
# tier1_catalysts contains deterministic keyword-match results.
# The agent reads ACTUAL 8-K text to determine if catalysts are material.
# Key upgrade: determine if an EARNINGS_SURPRISE is priced in, if an analyst upgrade
# is from a credible source, if regulatory news has ORB-day relevance.
print(json.dumps({"status": "proceeding", "supersedes_id": supersedes_id,
                  "tier1_catalyst_count": len(tier1_catalysts),
                  "tier1_symbols": [c.get("symbol") for c in tier1_catalysts]}))
```
Skip only if an agent-quality (non-deterministic) record already exists. If only a deterministic keyword-match record exists, proceed — read actual filing text and supersede it.

### 2. Load CANDIDATES snapshot
```python
r = httpx.get(f"{BASE}/v1/snapshots",
              params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                      "snapshot_type": "CANDIDATES", "strategy_id": strategy_id},
              headers=HEADERS, timeout=15)
candidates = r.json().get("items", [])
# Extract the most recent snapshot and its candidate list
snapshot = candidates[0] if candidates else None
candidate_symbols = [c["symbol"] for c in snapshot["payload"].get("candidates", [])] if snapshot else []
```

### 3. Research each symbol — use parallel execution when >3 symbols
```python
from concurrent.futures import ThreadPoolExecutor, as_completed

def research_symbol(sym):
    """Fetch SEC filings and news for one symbol via alt-agi API."""
    filings_r = httpx.get(f"{BASE}/v1/market-data/sec-filings",
                          params={"symbol": sym, "forms": "8-K,10-Q", "max_results": "5"},
                          headers=HEADERS, timeout=30)
    news_r = httpx.get(f"{BASE}/v1/market-data/news",
                       params={"symbols": sym, "max_articles": "5"},
                       headers=HEADERS, timeout=15)
    return sym, {"filings": filings_r.json(), "news": news_r.json()}

symbol_data = {}
with ThreadPoolExecutor(max_workers=5) as executor:
    futures = {executor.submit(research_symbol, sym): sym for sym in candidate_symbols}
    for future in as_completed(futures):
        sym, data = future.result()
        symbol_data[sym] = data
```

For each symbol, apply in order:

**a. Earnings proximity rule (hard filter — applies first):**
Scan 8-K filings for dates indicating earnings within 2 trading days of today's session.
If found: `catalyst_status = CONFLICTING` regardless of news sentiment.
Earnings proximity invalidates the OR pattern signal — the gap/range is likely driven by
earnings volatility, not genuine momentum. Document the earnings date in the evidence.

Inference label: "Earnings within 2 trading days (inference: OR signal pattern invalidated)"
is distinct from "8-K filed on {date} with accession {no} referencing earnings (observation)."

**b. Classify catalyst category** (after earnings check):
- 8-K earnings/results → EARNINGS
- Guidance change in 8-K → GUIDANCE
- Material agreement, acquisition → SEC_FILING
- Regulatory action → REGULATORY
- Macro/industry context → MACRO

**c. Assign status:**
- CONFIRMED: SEC 8-K found with accession number, filed_at ≤ session date.
- UNVERIFIED: News only, no SEC 8-K corroboration.
- CONFLICTING: Earnings within 2 trading days, OR SEC and news contradict each other.
- NONE_FOUND: No items found after filtering (not an error — a clean signal).
- UNKNOWN: Sources unreachable (state which: SEC, news, or both).

### 4. Deduplicate
Group by symbol + filing accession_no. Keep one entry per underlying corporate event;
attach all corroborating sources as evidence. Distinct news articles about the same 8-K
filing are one event, not multiple catalysts.

### 5. Build evidence list
Record each filing with accession_no and filed_at, and each news article with uuid and
published_at as `source_reference`. Every evidence entry must have `observed_at` ≤ `as_of`.

### 6. Publish intelligence
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"catalyst-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "producer_run_id": f"agent-catalyst-research-{datetime.now(timezone.utc).strftime('%Y%m%d')}",
                   "skill_name": "catalyst-research",
                   "skill_version": "1.1.0",
                   "model_id": os.environ.get("ALT_AGI_MODEL_ID", "agent"),
                   "context": {
                       "installation_id": os.environ.get("ALT_AGI_INSTALLATION_ID", ""),
                       "environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                       "account_ref": os.environ.get("ALT_AGI_ACCOUNT_REF", ""),
                       "strategy_id": strategy_id,
                       "strategy_version": os.environ.get("ALT_AGI_STRATEGY_VERSION", "1.0.0"),
                       "config_digest": os.environ.get("ALT_AGI_CONFIG_DIGEST", ""),
                       "data_feed": os.environ.get("ALT_AGI_DATA_FEED", "iex"),
                       "source_type": "PUBLIC_OBSERVATION",
                   },
                   "input_snapshot_ids": [snapshot["snapshot_id"]] if snapshot else [],
                   "as_of": now,
                   "valid_until": future,
                   "status": "COMPLETE",
                   "evidence": [...],  # built in Step 5
                   "findings": [  # one object per catalyst — plain strings are rejected (422)
                       {"finding": "NVDA: CONFIRMED earnings catalyst (8-K + news)",
                        "evidence_ids": ["ev-sec-NVDA", "ev-news-NVDA"]},
                   ],
                   "metrics": {"symbols_researched": len(candidate_symbols)},
                   "typed_output": {
                       "catalysts": [
                           # Each CatalystItem includes a "reasoning" field with agent's text analysis:
                           # {
                           #   "symbol": "NVDA",
                           #   "status": "CONFLICTING",
                           #   "category": "EARNINGS",           # one of: EARNINGS, GUIDANCE, SEC_FILING, REGULATORY, MACRO, INDUSTRY, OTHER
                           #   "publication_time": "2026-12-10T16:05:00+00:00",  # datetime or null
                           #   "availability_time": "2026-12-10T16:05:00+00:00", # datetime or null (REQUIRED — set to null if unknown)
                           #   "factual_summary": "8-K filed 2026-12-10 referencing Q3 earnings",
                           #   "reasoning": "Filing Item 4.02 confirms earnings disclosure, not Item 9.01 exhibit.
                           #                 Consensus EPS was $0.81; filing states $0.89 — beat. However,
                           #                 guidance was lowered for Q4. Net effect: mixed. CONFLICTING maintained
                           #                 due to earnings proximity (1 trading day).",
                           #   "source_reference": "0001234567-26-000001",  # accession_no or article uuid
                           #   "evidence_ids": ["ev-nvda-8k"]
                           # }
                       ]
                   },
                   "typed_output_type": "CatalystAssessment",
                   "supersedes_id": supersedes_id,  # links to Tier 1 deterministic record
                   "summary": "3 of 5 candidates have material catalysts; NVDA CONFLICTING (earnings in 2 days)",
                   "limitations": [],
               },
               headers=HEADERS,
               timeout=30)
print(r.json())
```

## Agent-tier enhancement — reading actual filing text

The deterministic tier uses keyword matching. The agent tier must go further:

1. For each CONFIRMED or CONFLICTING catalyst symbol, fetch filing details via
   `GET /v1/market-data/sec-filings?symbol=SYM&forms=8-K&max_results=3`
2. Read the actual `description` field text and determine:
   - Is this an earnings disclosure or administrative exhibit (Item 9.01)? Item 9.01 is an exhibit attachment, not a material disclosure — reclassify as `SEC_FILING` (not `FILING_ONLY` — that value does not exist) if so.
   - If earnings: is the result above/below/in-line with market consensus? State what you found in the text.
   - For analyst actions: is the firm tier-1 (Goldman Sachs, Morgan Stanley, JPMorgan, BofA, Citi, Wells Fargo)? Tier-1 upgrades carry more weight than boutique initiations.
   - For regulatory news: is this ORB-day relevant (imminent ruling, enforcement action today) or a long-running process (multi-month investigation)?
3. Update `catalyst_status` and `factual_summary` fields based on text reasoning.
4. Add a `"reasoning"` field to each CatalystItem documenting your analysis.
5. Where the tier1 keyword classification was wrong (e.g. Item 9.01 administrative exhibit incorrectly classified as EARNINGS), correct it to the right CatalystCategory (SEC_FILING for exhibits, EARNINGS only for actual earnings disclosures) and note the override in reasoning.

## Evidence Requirements

- Each CatalystItem must list `evidence_ids`.
- Filing evidence must include accession_no and filed_at as source_reference.
- News evidence must include article uuid and published_at as source_reference.
- Temporal constraint: evidence `observed_at` ≤ `as_of`.

## Missing-Data Behavior

- Marketaux unavailable → news-only catalysts omitted; limitation documented.
- SEC EDGAR unavailable → all statuses set to UNKNOWN; limitation names the source.
- CIK not found for symbol → status=UNKNOWN for that symbol; name the symbol.
- No items after filtering → status=NONE_FOUND (not an error).

## Reasoning Discipline

**Inference labelling:** "8-K filed 2026-11-27 with accession 0001234567-26-123456 (observation).
The accession confirms an EARNINGS event (classification). Whether this catalyst caused the
pre-market gap is an inference — do not state causation without price-movement evidence."

**Earnings proximity rule:** State explicitly: "NVDA has confirmed earnings on 2026-11-29
(2 trading days from session date). Catalyst status set to CONFLICTING per earnings proximity
rule — OR signal invalidated. This is an inference about signal validity, not a measured fact."

**Missing data naming:** "CIK not found for ACME (source: SEC EDGAR /submissions/).
Status set to UNKNOWN for ACME. Marketaux news unavailable: MARKETAUX_API_TOKEN not configured."

**Report structure:** Conclusion first ("3 of 5 candidates have material catalysts: NVDA
CONFLICTING, AAPL CONFIRMED EARNINGS, TSLA NONE_FOUND"). Each finding with its accession_no
or article uuid as evidence_id. Uncertainties (UNVERIFIED status items). Missing data last.

## Pitfalls

- Do not claim a catalyst caused an ORB breakout without price-movement evidence.
- Do not synthesize a catalyst from vague search snippets — require a primary source.
- Publication timestamps differ from market availability timestamps — record both.
- Deduplicate by underlying corporate event, not article count.

## Limitations

- SEC EDGAR data may lag actual filing by minutes to hours.
- Marketaux free tier is capped at 100 requests/day, 3 results per request.
- Does not assert causal relationship between catalyst and intraday price move.
- Earnings dates from 8-K filings may refer to past earnings, not upcoming — verify filing context.
