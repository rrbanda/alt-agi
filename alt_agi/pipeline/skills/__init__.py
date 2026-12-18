"""Deterministic pipeline skills, one module per skill (refactoring plan step 17).

Each skill is ``fetch → compute (pure) → publish``. The skill functions take the
``DeterministicSkillRunner`` (``alt_agi.pipeline.deterministic``) as ``rt`` — the runtime
that owns the scope (context, session date), the transport (``rt._get`` / ``rt._post``),
the clock (``rt.now()``), the circuit breaker and the optional Nemotron / extractor — and
call back into it for every side effect, so tests that patch the runner keep working.
"""
