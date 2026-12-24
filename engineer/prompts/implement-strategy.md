You are implementing ONE approved trading strategy as a pure Strategy SDK package in the alt-backend
repository (branch `{branch}`, issue #{number}). The owner approved this StrategySpec; implement exactly
it, nothing more:

```json
{spec}
```

Write only these files (anything else is refused and no PR is opened):

- `app/strategies/{package}/__init__.py`: one docstring line.
- `app/strategies/{package}/strategy.py`: a class with `manifest: StrategyManifest` and a pure
  `decide(self, view: MarketView, book: BookView) -> Decisions`, plus a module-level `def build() -> Strategy`
  returning an instance. Put every parameter in the manifest's `params`. Read
  `app/strategies/d2_balanced_trend/strategy.py` (target weights) and `app/strategies/alt_swing_01/strategy.py`
  (entries, stops, exits) for the patterns, and `docs/adr/ADR-010-strategy-sdk-and-trial-sandbox.md`.
- `app/strategies/{package}/spec.json`: the spec above, verbatim.
- `app/strategies/{package}/test_vectors.json`: `{"vectors": <the spec's test_vectors>}`, verbatim.
- optionally `tests/strategies/{package}/test_{package}.py` with focused unit tests.

Hard rules (the conformance kit and the PR gate check every one):

- Import only `app.strategy_sdk` (and its submodules), `math`, `decimal`, `dataclasses`, `enum`, `typing`,
  `statistics`, `collections.abc`, `__future__`. No I/O, clock, randomness, network, `getattr`/`setattr`,
  dunder attributes, private attributes of other objects, `global`.
- Reuse the SDK building blocks the spec names (`app.strategy_sdk.indicators`, `screens`, `sizing`); never
  re-derive an indicator. Never look ahead: use only what `view` returns for its day.
- Same inputs, same decisions. Each `decide` must be fast (well under 50 ms).
- `mypy --strict` and `ruff` clean (line length 100, complexity at most 15).
- Do not edit `app/strategies/registry.py`, the SDK, the simulator, CI or anything outside the files above.

If the spec can't be implemented with the SDK as it is, write nothing and reply with a line starting
`DECLINE:` and the reason. Otherwise end with a short summary: `## What`, `## Rules`, `## Notes`.
