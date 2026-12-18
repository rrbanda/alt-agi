"""GET /v1/market-data/catalyst-vetoes (EDGAR stubbed; synthetic symbols)."""
from __future__ import annotations

from tests.integration.test_agent_tier import READ_TOK, H, auth_on, client, db  # noqa: F401

PATH = "/v1/market-data/catalyst-vetoes"


async def test_endpoint_validates_and_delegates(client, monkeypatch):
    from alt_agi.pipeline import catalyst_veto as cv

    seen = {}

    async def fake(session_date, symbols, **kw):
        seen["args"] = (session_date.isoformat(), symbols)
        return {"vetoed": ["AAAA"], "symbols": {}, "session_date": session_date.isoformat()}

    monkeypatch.setattr(cv, "check_symbols", fake)
    r = await client.get(PATH, params={"symbols": "aaaa,BBBB", "session_date": "2030-01-03"},
                         headers=H(READ_TOK))
    assert r.status_code == 200, r.text
    assert r.json()["vetoed"] == ["AAAA"] and seen["args"] == ("2030-01-03", ["AAAA", "BBBB"])
    assert (await client.get(PATH, params={"symbols": ""}, headers=H(READ_TOK))).status_code == 422
    assert (await client.get(PATH, headers=H(READ_TOK))).status_code == 422
    many = ",".join(f"S{i:03d}" for i in range(31))
    assert (await client.get(PATH, params={"symbols": many}, headers=H(READ_TOK))).status_code == 422
    bad = await client.get(PATH, params={"symbols": "AAAA", "session_date": "x"}, headers=H(READ_TOK))
    assert bad.status_code == 422
    assert (await client.get(PATH, params={"symbols": "AAAA"})).status_code == 401
