# Provenance — vendored `tradingview-screener`

| Field | Value |
|---|---|
| Upstream project | tradingview-screener (PyPI), https://github.com/shner-elmo/TradingView-Screener |
| Version | 3.2.2 (wheel `tradingview_screener-3.2.2-py3-none-any.whl`) |
| Author | Shneor Elmaleh (shner-elmo) |
| License | MIT — see `LICENSE` in this directory (copied verbatim from the wheel's `dist-info/licenses/LICENSE`) |
| Why vendored | The package is no longer installable from PyPI; vendoring keeps builds reproducible |
| Local modifications | None. Every file below is byte-identical to the 3.2.2 wheel contents (verified 2026-12-16) |
| Runtime dependencies | `requests>=2,<3` (imported by `query.py`; declared directly in alt-agi `pyproject.toml`), `pandas>=2,<4` (optional, only for `get_scanner_data` DataFrame output; pulled in by yfinance) |

To update: replace the files with a newer upstream release, re-verify the license,
update this table and the SHA-256 list below, and run the TradingView adapter tests
(`tests/unit/test_tradingview_filters.py`, `tests/unit/test_premarket_scanner.py`).

## SHA-256 of vendored files

```
80e4fa12fc9495dbf18ea2bfdabc3706fd5160e4155e24db60eaae1195870253  __init__.py
3db903161403b07fb2ffff98f9f62c98eba25ea8aa1ba503b71fe93454d45ce7  column.py
246e4fa5d3e8f8828d070041a5ea35e8b2bfecc581f76fda6f161ea08a4c7efb  models.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  py.typed
0567dfff6ccc29833bd84b1aadf403c0b76e4b34a58742420189561453844e4f  query.py
649fe3f5b4c31e4aa2e0e314ec5825c19fed571a471d0af89380a4acba473a89  screeners.py
0e23ab4e4e1d97f6c128b75d090eeca4a759d9d8e4e19afecd7cbca7806d88ae  util.py
```
