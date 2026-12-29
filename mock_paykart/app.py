"""Mock PayKart: a slow legacy payment API with switchable faults.

It is deliberately awkward. Field names are terse, amounts are rupee strings, status codes and
timestamps come in two styles, and some records have fields missing. All payments are synthetic.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from api.db.core import Database, Row, many, one
from api.money import rupees_to_paise
from data.world import World, store

IST = timezone(timedelta(hours=5, minutes=30))


class Faults(BaseModel):
    latency_ms: int = Field(default=60, ge=0, le=30_000)
    down: bool = False
    fail_next_reads: int = 0
    # The dangerous one: the refund is paid, but the caller never hears back.
    pay_without_reply_next: int = 0
    hang_ms: int = Field(default=0, ge=0, le=30_000)
    decline_next_refunds: int = 0


def visitor_world() -> World:
    """One new customer, charged twice yesterday. Letters only: a long run of digits reads as a card number."""
    letters = "".join(secrets.choice("ABCDEFGHJKMNPQRSTVWXYZ") for _ in range(8))
    world = World(secrets.randbits(32), datetime.now(UTC).replace(microsecond=0), prefix=f"V{letters}")
    customer_id = world.customer()
    world.plant_duplicate(customer_id, "Chai Point", 500, days_ago=1)
    world.noise(customer_id, 7)
    return world


class RefundRequest(BaseModel):
    txnId: str
    amt: str


def legacy_record(row: Row) -> dict[str, Any]:
    """Two house styles, chosen by payment so that the same record always looks the same."""
    modern = sum(row["id"].encode()) % 3 != 0
    codes = {"captured": "CAP", "pending": "PND", "failed": "FLD"}
    local = row["created_at"].astimezone(IST)
    record = {
        "txnId": row["id"],
        "custId": row["customer_id"],
        "ordRef": row["order_id"],
        "retryOf": row["retry_of_order_id"],
        "mrch": row["merchant"] if modern else f"  {row['merchant'].upper()} ",
        "amt": f"{row['amount_paise'] / 100:.2f}" if modern else f"{row['amount_paise'] / 100:,.2f}",
        "st": row["status"] if modern else codes.get(row["status"], row["status"]),
        "ts": row["created_at"].isoformat() if modern else local.strftime("%d-%m-%Y %H:%M:%S"),
        "cbk": "Y" if row["chargeback_open"] else "N",
        "refundedAmt": f"{(row['refunded'] or 0) / 100:.2f}",
        "refundRef": row["refund_ref"],
    }
    return {k: v for k, v in record.items() if k not in row["hidden_fields"]}


PAYMENT_SQL = """
SELECT p.*, r.refunded, r.refund_ref FROM paykart.payments p
LEFT JOIN LATERAL (SELECT sum(amount_paise)::bigint AS refunded, max(id) AS refund_ref
                   FROM paykart.refunds WHERE payment_id = p.id) r ON true
"""


def create_app(database_url: str, api_key: str, *, latency_ms: int = 60) -> FastAPI:
    db = Database(database_url, max_size=10)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await db.open()
        yield
        await db.close()

    app = FastAPI(title="Mock PayKart", lifespan=lifespan)
    app.state.db = db
    app.state.faults = Faults(latency_ms=latency_ms)

    async def guard(request: Request, x_api_key: Annotated[str, Header()] = "") -> None:
        if not secrets.compare_digest(x_api_key, api_key):
            raise HTTPException(401, "bad key")
        faults: Faults = app.state.faults
        await asyncio.sleep(faults.latency_ms / 1000)
        if faults.down:
            raise HTTPException(503, "maintenance")
        if request.method == "GET" and faults.fail_next_reads > 0:
            faults.fail_next_reads -= 1
            raise HTTPException(502, "upstream reset")

    @app.put("/_faults")
    async def set_faults(faults: Faults, x_api_key: Annotated[str, Header()] = "") -> Faults:
        if not secrets.compare_digest(x_api_key, api_key):
            raise HTTPException(401, "bad key")
        app.state.faults = faults
        return faults

    @app.post("/_demo/customers", dependencies=[Depends(guard)])
    async def open_demo_account() -> dict[str, str]:
        world = visitor_world()
        async with db.service() as conn:
            await store(world, conn)
        customer = world.customers[0]
        return {"custId": customer.id, "nm": customer.name, "ph": customer.phone_masked}

    @app.get("/v1/customers/{customer_id}/payments", dependencies=[Depends(guard)])
    async def customer_payments(customer_id: str) -> dict[str, Any]:
        async with db.service() as conn:
            rows = await many(
                conn,
                PAYMENT_SQL + " WHERE p.customer_id = %s ORDER BY p.created_at",
                (customer_id,),
            )
        return {"cnt": len(rows), "rows": [legacy_record(r) for r in rows]}

    @app.get("/v1/payments/{payment_id}", dependencies=[Depends(guard)])
    async def payment(payment_id: str) -> dict[str, Any]:
        async with db.service() as conn:
            row = await one(conn, PAYMENT_SQL + " WHERE p.id = %s", (payment_id,))
        if row is None:
            raise HTTPException(404, "no such txn")
        return legacy_record(row)

    @app.get("/v1/refunds", dependencies=[Depends(guard)])
    async def refund_by_key(key: str) -> dict[str, Any]:
        async with db.service() as conn:
            row = await one(conn, "SELECT * FROM paykart.refunds WHERE idempotency_key = %s", (key,))
        if row is None:
            raise HTTPException(404, "no such refund")
        return {"refundRef": row["id"], "st": "PAID"}

    @app.post("/v1/refunds", dependencies=[Depends(guard)])
    async def refund(body: RefundRequest, idempotency_key: Annotated[str, Header()]) -> Any:
        faults: Faults = app.state.faults
        if faults.decline_next_refunds > 0:
            faults.decline_next_refunds -= 1
            return JSONResponse({"err": "DECLINED"}, status_code=422)
        paise = rupees_to_paise(body.amt)
        async with db.service() as conn:
            pay = await one(conn, "SELECT * FROM paykart.payments WHERE id = %s FOR UPDATE", (body.txnId,))
            if pay is None:
                raise HTTPException(404, "no such txn")
            done = await one(
                conn, "SELECT * FROM paykart.refunds WHERE idempotency_key = %s", (idempotency_key,)
            )
            if done is None:
                total = await one(
                    conn,
                    "SELECT coalesce(sum(amount_paise), 0)::bigint AS n FROM paykart.refunds "
                    "WHERE payment_id = %s",
                    (body.txnId,),
                )
                already = total["n"] if total else 0
                if pay["status"] != "captured" or already + paise > pay["amount_paise"]:
                    return JSONResponse({"err": "NOT_REFUNDABLE"}, status_code=422)
                try:
                    done = await one(
                        conn,
                        "INSERT INTO paykart.refunds (id, payment_id, amount_paise, idempotency_key) "
                        "VALUES (%s, %s, %s, %s) RETURNING *",
                        (
                            f"PKR{secrets.randbelow(10**10):010d}",
                            body.txnId,
                            paise,
                            idempotency_key,
                        ),
                    )
                except UniqueViolation as exc:
                    raise HTTPException(409, "key reused") from exc
        if faults.pay_without_reply_next > 0:
            faults.pay_without_reply_next -= 1
            await asyncio.sleep(faults.hang_ms / 1000)
            raise HTTPException(504, "gateway timeout")
        assert done is not None  # noqa: S101
        return {"refundRef": done["id"], "st": "PAID"}

    return app
