"""Skip-lever counterfactuals: POST /v1/analytics/levers/skip-replays (runner role) →
SKIP_REPLAY snapshot → catalyst_veto / eligibility_exclusion value verdicts. Synthetic."""
from __future__ import annotations

from datetime import date, timedelta

from tests.integration.test_experiment_loop import (  # noqa: F401 — fixtures / tokens
    READ_TOK,
    RESEARCH_TOK,
    RUNNER_TOK,
    H,
    auth_on,
)
from tests.integration.test_agent_tier import client, db  # noqa: F401

PATH = "/v1/analytics/levers/skip-replays"


def _body(sd: str, pnl: float, lever: str = "catalyst_veto", filled: bool = True) -> dict:
    return {"session_date": sd, "engine_ref": "a" * 40, "engine_digest": "e" * 64,
            "items": [{"symbol": "AAAA", "lever_id": lever, "decision": "CATALYST_VETO:S-1",
                       "sim_filled": filled, "sim_quantity": 10, "sim_pnl_gross": pnl,
                       "sim_pnl_optimistic": pnl}]}


async def test_runner_posts_replays_and_registry_scores_skip_lever(client):
    for i in range(25):
        sd = (date(2030, 2, 1) + timedelta(days=i)).isoformat()
        r = await client.post(PATH, json=_body(sd, -50.0 - i), headers=H(RUNNER_TOK))
        assert r.status_code == 201, r.text
    again = await client.post(PATH, json=_body("2030-02-01", -50.0), headers=H(RUNNER_TOK))
    assert again.json()["result"] in ("exists", "duplicate", "created")
    body = (await client.get("/v1/analytics/levers", params={"lever_id": "catalyst_veto"},
                             headers=H(READ_TOK))).json()
    cv = body["levers"][0]
    assert cv["value_source"] == "replay"
    assert cv["value"]["verdict"] == "HELPS", cv["value"]          # vetoed simulated losers
    assert cv["total_effect"] > 0
    ex = (await client.get("/v1/analytics/levers", params={"lever_id": "eligibility_exclusion"},
                           headers=H(READ_TOK))).json()["levers"][0]
    assert ex["value"]["verdict"] == "NOT_MEASURABLE" and ex["value_source"] == "none"


async def test_skip_replay_endpoint_is_runner_only_and_validated(client):
    assert (await client.post(PATH, json=_body("2030-02-01", 1.0), headers=H(RESEARCH_TOK))).status_code == 403
    bad = _body("2030-02-01", 1.0)
    bad["items"][0]["lever_id"] = "regime_sizing"
    assert (await client.post(PATH, json=bad, headers=H(RUNNER_TOK))).status_code == 422
    assert (await client.post(PATH, json=_body("2030-02-01", 1.0), headers=H(READ_TOK))).status_code == 403
    # replays are invisible to public / non-account reads
    body = (await client.get("/v1/analytics/levers", params={"environment": "public"},
                             headers=H(READ_TOK))).json()
    assert all(x["value_source"] != "replay" for x in body["levers"])
