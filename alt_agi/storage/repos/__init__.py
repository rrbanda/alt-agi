"""Repositories — every SQL statement of alt-agi lives under ``alt_agi.storage``.

Each module owns the queries for one area; all of them run on the DuckDatabase
single-writer executor (``db.run_async``). Callers outside ``storage`` never touch the
connection (``DuckDatabase._db``) — enforced by tests/unit/test_storage_boundary.py.
"""
