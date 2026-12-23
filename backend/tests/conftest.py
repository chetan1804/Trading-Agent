"""Shared test setup.

Tests run without PostgreSQL or Redis. Tests marked ``db`` need PostgreSQL and use
the database named by TEST_DATABASE_URL: it is created and migrated once, and every
table is emptied before each ``db`` test, so tests cannot see each other's rows.
Without TEST_DATABASE_URL the ``db`` tests are skipped; ``pytest -m db`` (or
``make test-db``) requires it.
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

# Set before any app module is imported: app.main builds an app at import time, and
# tests that build Settings() without app_env must get the test environment. The
# addresses point at a closed local port, so a test that reaches for PostgreSQL or
# Redis without the db marker fails at once instead of using a real database.
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = "postgresql+asyncpg://unused:unused@127.0.0.1:9/unused"
os.environ["REDIS_URL"] = "redis://127.0.0.1:9/0"

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


def pytest_configure(config: pytest.Config) -> None:
    if TEST_DATABASE_URL:
        _check_test_database_url()
    elif config.getoption("markexpr") == "db":
        raise pytest.UsageError(
            "pytest -m db needs TEST_DATABASE_URL, for example "
            "postgresql+asyncpg://trading:trading@localhost:55432/trading_test"
        )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if TEST_DATABASE_URL:
        return
    skip = pytest.mark.skip(reason="needs PostgreSQL: set TEST_DATABASE_URL or run make test-db")
    for item in items:
        if item.get_closest_marker("db") is not None:
            item.add_marker(skip)


def _check_test_database_url() -> None:
    url = make_url(TEST_DATABASE_URL)
    # Every table is emptied before each db test, so never point at a real database.
    if not url.database or "test" not in url.database.lower():
        raise pytest.UsageError(
            f"TEST_DATABASE_URL must name a database with 'test' in its name, "
            f"got {url.database!r}: the db tests empty every table in it"
        )


async def _create_database_if_missing(database_url: str) -> None:
    url = make_url(database_url)
    server = create_async_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_size=1
    )
    try:
        async with server.connect() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": url.database},
            )
            if not exists:
                quoted = url.database.replace('"', '""')
                await connection.execute(text(f'CREATE DATABASE "{quoted}"'))
    finally:
        await server.dispose()


async def _empty_all_tables(database_url: str) -> None:
    engine = create_async_engine(database_url, pool_size=1)
    try:
        async with engine.begin() as connection:
            tables = (
                await connection.scalars(
                    text(
                        "SELECT quote_ident(tablename) FROM pg_tables "
                        "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                    )
                )
            ).all()
            if tables:
                await connection.execute(
                    text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
                )
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def migrated_test_database() -> str:
    database_url = TEST_DATABASE_URL
    asyncio.run(_create_database_if_missing(database_url))
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": database_url},
        check=True,
    )
    return database_url


@pytest.fixture(autouse=True)
def _database_for_db_tests(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.node.get_closest_marker("db") is None:
        yield
        return
    from app.config import get_settings

    database_url = request.getfixturevalue("migrated_test_database")
    asyncio.run(_empty_all_tables(database_url))
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
