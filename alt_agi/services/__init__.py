"""Use cases (refactoring plan Phase 3).

Each module takes typed inputs plus an explicit principal and raises domain errors
(``alt_agi.contracts.errors``). Services import contracts, storage, adapters and
analytics — never ``alt_agi.api`` (import-linter contract ``services-below-interfaces``).
Routers in ``alt_agi.api`` are thin adapters: parse → call a service → serialize.
"""
