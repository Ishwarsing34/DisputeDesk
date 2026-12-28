"""Tests run against real Postgres and Redis (docker compose up -d postgres redis).

Each pytest process gets its own database, and each test its own customers, so test files can
run in parallel processes without touching each other or your local data.
"""

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import httpx
import psycopg
import pytest

from api.cache import Cache
from api.db.core import Database, must
from api.db.setup import prepare_database
from api.ids import new_id
from api.paykart import PayKart
from api.refunds.rules import Limits
from api.refunds.service import RefundService
from data.world import World, store
from mock_paykart.app import Faults, create_app

OWNER = os.environ.get(
    "TEST_DATABASE_OWNER_URL", "postgresql://disputedesk:localdev@127.0.0.1:5460/disputedesk"
)
REDIS = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6390/1")
NOW = datetime(2026, 12, 20, 6, 30, tzinfo=UTC)
KEY = "test-key"


if sys.platform == "win32":  # psycopg needs a selector loop

    def pytest_asyncio_loop_factories(config: object, item: object) -> dict[str, object]:
        return {"selector": asyncio.SelectorEventLoop}


@pytest.fixture(scope="session")
def urls() -> Iterator[dict[str, str]]:
    name = f"dd_test_{uuid.uuid4().hex[:10]}"
    base = OWNER.rsplit("/", 1)[0]
    host = base.split("@", 1)[1]
    with psycopg.connect(OWNER, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
        # Roles are shared by every test process; make them one process at a time.
        conn.execute("SELECT pg_advisory_lock(4242)")
        result = {
            "owner": f"{base}/{name}",
            "app": f"postgresql://disputedesk_app:localdev_app@{host}/{name}",
            "paykart": f"postgresql://paykart_app:localdev_paykart@{host}/{name}",
        }
        prepare_database(result["owner"], result["app"], result["paykart"])
        conn.execute("SELECT pg_advisory_unlock(4242)")
    yield result
    with psycopg.connect(OWNER, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture(scope="session")
async def db(urls: dict[str, str]) -> AsyncIterator[Database]:
    database = Database(urls["app"], max_size=10)
    await database.open()
    yield database
    await database.close()


@pytest.fixture(scope="session")
async def provider(urls: dict[str, str]) -> AsyncIterator[object]:
    app = create_app(urls["paykart"], KEY, latency_ms=0)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def cache() -> AsyncIterator[Cache]:
    value = Cache(REDIS)
    yield value
    await value.close()


@pytest.fixture
async def paykart(provider, cache) -> AsyncIterator[PayKart]:
    provider.state.faults = Faults(latency_ms=0)
    client = PayKart("http://paykart.test", KEY, cache, transport=httpx.ASGITransport(app=provider))
    yield client
    await client.close()


@pytest.fixture
def faults(provider, paykart):
    def set_faults(**kwargs: object) -> None:
        provider.state.faults = Faults(latency_ms=0, **kwargs)

    return set_faults


@pytest.fixture
def world() -> World:
    return World(seed=1, as_of=NOW, prefix=uuid.uuid4().hex[:6].upper())


@pytest.fixture
def save(db, provider):
    async def _save(world: World) -> None:
        async with provider.state.db.service() as p, db.service() as a:
            await store(world, p, a)

    return _save


@pytest.fixture
def refunds(db, cache, paykart) -> RefundService:
    return RefundService(db, cache, paykart, Limits(200_000, 3), lambda: NOW)


@pytest.fixture
def new_dispute(db):
    async def _new(customer_id: str) -> str:
        async with db.service() as conn:
            row = await must(
                conn,
                "INSERT INTO app.disputes (id, customer_id) VALUES (%s, %s) RETURNING id",
                (new_id("DSP"), customer_id),
            )
        return row["id"]

    return _new
