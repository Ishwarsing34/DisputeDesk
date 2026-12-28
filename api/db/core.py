"""Postgres access.

Every connection is opened for a *scope*: one customer, or the service itself. Row level
security in the database uses that scope, so a query that forgets its customer filter
returns nothing instead of someone else's payments.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

Row = dict[str, Any]
Conn = AsyncConnection[Row]


class Database:
    def __init__(self, url: str, *, max_size: int = 10) -> None:
        self._pool: AsyncConnectionPool[Conn] = AsyncConnectionPool(
            url,
            min_size=1,
            max_size=max_size,
            open=False,
            timeout=10,
            # Replaces connections that died while idle, for example after a database restart.
            check=AsyncConnectionPool.check_connection,
            kwargs={"row_factory": dict_row},
        )

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=15)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def _scope(self, role: str, customer_id: str) -> AsyncIterator[Conn]:
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(
                "SELECT set_config('app.role', %s, true), set_config('app.customer_id', %s, true)",
                (role, customer_id),
            )
            yield conn

    def customer(self, customer_id: str) -> Any:
        """A transaction that can only see one customer's rows."""
        if not customer_id:
            raise ValueError("customer scope needs a customer id")
        return self._scope("customer", customer_id)

    def service(self) -> Any:
        """A transaction for trusted code paths: refund service, review desk, workers."""
        return self._scope("service", "")

    async def ping(self) -> bool:
        async with self._pool.connection() as conn:
            await conn.execute("SELECT 1")
        return True


async def one(conn: Conn, sql: str, params: Any = ()) -> Row | None:
    return await (await conn.execute(sql, params)).fetchone()


async def must(conn: Conn, sql: str, params: Any = ()) -> Row:
    row = await one(conn, sql, params)
    if row is None:
        raise LookupError("expected a row")
    return row


async def many(conn: Conn, sql: str, params: Any = ()) -> list[Row]:
    return await (await conn.execute(sql, params)).fetchall()
