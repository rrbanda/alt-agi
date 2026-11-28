"""Shared fixtures for all tests — DuckDB in-memory database."""
import asyncio
import os

import pytest
import pytest_asyncio

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi.storage.duckdb_database import DuckDatabase, set_duck


@pytest_asyncio.fixture
async def db():
    """In-memory DuckDB database for testing."""
    database = DuckDatabase(":memory:")
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, database.connect)
    set_duck(database)
    yield database
    database.close()
