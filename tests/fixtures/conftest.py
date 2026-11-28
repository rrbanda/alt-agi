"""Shared fixtures for all tests."""
import os
import tempfile
import pytest
import pytest_asyncio

from alt_agi.storage.database import Database, set_db


@pytest_asyncio.fixture
async def db():
    """In-memory SQLite database for testing."""
    database = Database(":memory:")
    await database.connect()
    set_db(database)
    yield database
    await database.close()
