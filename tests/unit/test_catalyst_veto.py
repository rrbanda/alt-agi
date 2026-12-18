"""Intraday catalyst veto rules (pipeline/catalyst_veto) — synthetic filings only."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from alt_agi.pipeline import catalyst_veto as cv

SD = date(2030, 1, 3)                       # Thursday; previous session 2030-01-02
SINCE = cv.window_start(SD)                 # 2030-01-02 16:00 ET = 21:00 UTC
NOW = datetime(2030, 1, 3, 16, 0, tzinfo=timezone.utc)   # 11:00 ET


def _f(form, accepted="2030-01-03T10:15:00.000Z", items=()):
    return {"form": form, "accepted_at": accepted, "items": list(items), "accession_no": "0000000000-30-000001"}


def test_window_start_is_previous_close():
    assert SINCE == datetime(2030, 1, 2, 21, 0, tzinfo=timezone.utc)
    # Monday looks back to Friday's close
    assert cv.window_start(date(2030, 1, 7)) == datetime(2030, 1, 4, 21, 0, tzinfo=timezone.utc)


def test_accepted_time_read_as_eastern():
    assert cv.accepted_utc("2030-01-03T10:15:00.000Z") == datetime(2030, 1, 3, 15, 15, tzinfo=timezone.utc)
    assert cv.accepted_utc(None) is None and cv.accepted_utc("garbage") is None


@pytest.mark.parametrize("filing,reason", [
    (_f("424B5"), "OFFERING_PRICED"),
    (_f("424B4"), "OFFERING_PRICED"),
    (_f("25-NSE"), "DELISTING_FORM25"),
])
def test_debt_ambiguous_filings_are_observed_not_vetoed(filing, reason):
    """424B5 takedowns / Form 25 can be debt series (EDGAR does not say): reported only."""
    out = cv.assess([filing], sic="2834", since=SINCE, until=NOW)
    assert out["veto"] is False and out["reasons"] == [] and out["observed"] == [reason]


@pytest.mark.parametrize("filing,reason", [
    (_f("S-1"), "OFFERING_REGISTERED"),
    (_f("F-1"), "OFFERING_REGISTERED"),
    (_f("8-K", items=["3.02", "9.01"]), "UNREGISTERED_EQUITY_SALE"),
    (_f("8-K", items=["3.01"]), "DELISTING"),
    (_f("8-K", items=["4.02"]), "NON_RELIANCE"),
    (_f("8-K/A", items=["1.03"]), "BANKRUPTCY"),
    (_f("NT 10-Q"), "LATE_FILING"),
])
def test_negative_catalysts_veto(filing, reason):
    out = cv.assess([filing], sic="2834", since=SINCE, until=NOW)
    assert out["veto"] and out["reasons"] == [reason]
    assert out["matched"][0]["form"] == filing["form"].upper()


@pytest.mark.parametrize("filing", [
    _f("424B2"),                              # bank structured notes, daily
    _f("424B3"),
    _f("S-3"), _f("S-3ASR"), _f("S-1/A"),     # shelves / amendments
    _f("8-K", items=["2.02", "9.01"]),        # earnings
    _f("8-K", items=["7.01"]),
    _f("4"), _f("10-Q"), _f("SC 13G"),
])
def test_routine_filings_do_not_veto(filing):
    assert not cv.assess([filing], sic="2834", since=SINCE, until=NOW)["veto"]


def test_financial_issuer_prospectus_ignored_but_8k_items_count():
    assert cv.assess([_f("424B5")], sic="6021", since=SINCE, until=NOW)["observed"] == []
    assert cv.assess([_f("8-K", items=["4.02"])], sic="6021", since=SINCE, until=NOW)["veto"]
    assert cv.assess([_f("424B5")], sic="6798", since=SINCE, until=NOW)["observed"] == ["OFFERING_PRICED"]


def test_time_window():
    before = _f("424B5", accepted="2030-01-02T15:30:00.000Z")     # during the prior session
    after_close = _f("424B5", accepted="2030-01-02T16:30:00.000Z")
    future = _f("424B5", accepted="2030-01-03T12:00:00.000Z")     # after `until` (11:00 ET)
    def hit(f):
        o = cv.assess([f], sic=None, since=SINCE, until=NOW)
        return bool(o["reasons"] or o["observed"])
    assert not hit(before)
    assert hit(after_close)
    assert not hit(future)
    assert not hit(_f("424B5", accepted=None))


class FakeEdgar:
    def __init__(self, filings=None, *, missing=(), broken=(), sic="2834"):
        self.filings, self.missing, self.broken, self.sic = filings or {}, set(missing), set(broken), sic
        self.calls = 0

    async def lookup_cik(self, symbol):
        if symbol in self.missing:
            return None, None
        if symbol == "LOOKUPFAIL":
            return None, {"provider": "sec-edgar", "kind": "unavailable", "message": "x"}
        return f"00000{abs(hash(symbol)) % 99999:05d}", None

    async def fetch_submissions(self, cik):
        self.calls += 1
        sym = next((s for s in self.filings if f"00000{abs(hash(s)) % 99999:05d}" == cik), None)
        if sym in self.broken:
            return [], {}, {"provider": "sec-edgar", "kind": "unavailable", "message": "boom"}
        return self.filings.get(sym, []), {"sic": self.sic}, None


async def test_check_symbols_statuses_and_cache():
    cv._clear_cache()
    edgar = FakeEdgar({"AAAA": [_f("S-1")], "BBBB": [_f("10-Q")], "CCCC": []},
                      missing={"ETFX"}, broken={"CCCC"})
    out = await cv.check_symbols(SD, ["aaaa", "BBBB", "CCCC", "ETFX", "LOOKUPFAIL", "AAAA"],
                                 adapter=edgar, now=NOW)
    s = out["symbols"]
    assert list(s) == ["AAAA", "BBBB", "CCCC", "ETFX", "LOOKUPFAIL"]
    assert out["vetoed"] == ["AAAA"] and s["AAAA"]["reasons"] == ["OFFERING_REGISTERED"]
    assert s["BBBB"]["status"] == "CHECKED" and not s["BBBB"]["veto"]
    assert s["CCCC"]["status"] == "UNAVAILABLE" and not s["CCCC"]["veto"]
    assert s["CCCC"]["error"] == "sec-edgar unavailable"
    assert s["ETFX"]["status"] == "NOT_FOUND"
    assert s["LOOKUPFAIL"]["status"] == "UNAVAILABLE"
    assert any("EDGAR_UNAVAILABLE: 2" in m for m in out["limitations"])
    n = edgar.calls
    await cv.check_symbols(SD, ["AAAA"], adapter=edgar, now=NOW)
    assert edgar.calls == n                       # cached
    cv._clear_cache()


async def test_adapter_caches_all_tickers_and_returns_sic(monkeypatch):
    from alt_agi.adapters.sec_edgar import SecEdgarAdapter

    calls: list[str] = []

    async def fake_get(self, url, params=None):
        calls.append(url)
        if url.endswith("company_tickers.json"):
            return {"0": {"ticker": "AAAA", "cik_str": 1}, "1": {"ticker": "BBBB", "cik_str": 22}}
        return {"sic": "2834", "name": "Synthetic Co",
                "filings": {"recent": {"form": ["424B5"], "filingDate": ["2030-01-03"],
                                       "accessionNumber": ["a"], "primaryDocDescription": [""],
                                       "items": [""], "acceptanceDateTime": ["2030-01-03T10:15:00.000Z"]}}}

    monkeypatch.setattr(SecEdgarAdapter, "_get", fake_get)
    monkeypatch.setattr(SecEdgarAdapter, "_cik_cache", {})
    a = SecEdgarAdapter()
    assert await a.lookup_cik("AAAA") == ("0000000001", None)
    assert await a.lookup_cik("BBBB") == ("0000000022", None)
    assert sum(u.endswith("company_tickers.json") for u in calls) == 1
    filings, meta, err = await a.fetch_submissions("0000000001")
    assert err is None and meta["sic"] == "2834" and filings[0]["form"] == "424B5"


async def test_time_budget_marks_remaining_unavailable(monkeypatch):
    cv._clear_cache()
    monkeypatch.setattr(cv, "CHECK_BUDGET_SECONDS", 0.3)
    monkeypatch.setattr(cv, "PER_SYMBOL_TIMEOUT_SECONDS", 0.2)

    class Slow(FakeEdgar):
        async def lookup_cik(self, symbol):
            import asyncio
            await asyncio.sleep(0.25)
            return "0000000001", None
    out = await cv.check_symbols(SD, ["AAAA", "BBBB", "CCCC"], adapter=Slow(), now=NOW)
    assert all(r["status"] == "UNAVAILABLE" and not r["veto"] for r in out["symbols"].values())
    assert any(r["error"] == "time budget exhausted" for r in out["symbols"].values())
    cv._clear_cache()


async def test_past_session_is_point_in_time():
    cv._clear_cache()
    late = _f("S-1", accepted="2030-01-03T17:30:00.000Z")   # after that session's close
    edgar = FakeEdgar({"AAAA": [late]})
    later = datetime(2030, 1, 10, 15, 0, tzinfo=timezone.utc)
    out = await cv.check_symbols(SD, ["AAAA"], adapter=edgar, now=later)
    assert out["vetoed"] == []
    cv._clear_cache()
