import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api import cases
from api.agent.runner import MAX_MESSAGE
from api.auth import Customer, Services
from api.db.core import many, must, one
from api.guards.files import MAX_BYTES, FileRejected
from api.paykart import SourceUnavailable
from api.receipts import store_receipt
from api.refunds.matching import load_payments

router = APIRouter(tags=["customer"])
MAX_FILES = 5
HIDDEN = ("active_run_id", "active_run_at", "assigned_to", "risk", "group_id")


class NewMessage(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_MESSAGE)
    client_message_id: str = Field(min_length=8, max_length=64)
    transaction_ids: list[Annotated[str, Field(max_length=40)]] = Field(default=[], max_length=10)


@router.get("/me/payments")
async def my_payments(user: Customer, services: Services) -> dict[str, Any]:
    customer_id = user.customer_id or ""
    try:
        found = await services.paykart.customer_payments(customer_id)
    except SourceUnavailable as exc:
        raise HTTPException(503, "Payments are not loading right now. Try again in a minute.") from exc
    newest = sorted(found.payments, key=lambda p: p.created_at, reverse=True)
    return {"payments": [asdict(p) for p in newest[:50]], "total": len(newest)}


@router.get("/disputes")
async def list_cases(user: Customer, services: Services) -> list[dict[str, Any]]:
    async with services.db.customer(user.customer_id or "") as conn:
        return await many(
            conn,
            """
            SELECT d.id, d.state, d.reason_code, d.created_at, d.updated_at, t.merchant, t.amount_paise,
                   (SELECT left(body, 80) FROM app.messages m WHERE m.dispute_id = d.id
                    AND m.author = 'customer' ORDER BY m.id LIMIT 1) AS first_message
            FROM app.disputes d LEFT JOIN app.transactions t ON t.id = d.transaction_ids[1]
            WHERE EXISTS (SELECT 1 FROM app.messages m WHERE m.dispute_id = d.id)
            ORDER BY d.updated_at DESC LIMIT 50
            """,
        )


@router.post("/disputes", status_code=201)
async def open_case(user: Customer, services: Services) -> dict[str, Any]:
    if not await services.cache.allow(f"open:{user.id}", 10):
        raise HTTPException(429, "You have opened several cases just now. Wait a minute and try again.")
    case = await cases.open_case(services.db, user.customer_id or "")
    return {"id": case["id"], "state": case["state"]}


@router.get("/disputes/{dispute_id}")
async def case_detail(dispute_id: str, user: Customer, services: Services) -> dict[str, Any]:
    async with services.db.customer(user.customer_id or "") as conn:
        case = await cases.get_case(conn, dispute_id)
        thread = await cases.messages(conn, dispute_id)
        payments = await load_payments(conn, user.customer_id or "", case["transaction_ids"])
        refund = await one(
            conn,
            "SELECT id, state, amount_paise, provider_ref, transaction_id, requested_at, updated_at "
            "FROM app.refunds WHERE dispute_id = %s",
            (dispute_id,),
        )
        files = await many(
            conn,
            "SELECT id, filename, size_bytes, status, created_at FROM app.dispute_files "
            "WHERE dispute_id = %s ORDER BY created_at",
            (dispute_id,),
        )
    clause = None
    if case["clause_id"]:
        async with services.db.service() as conn:
            clause = await one(
                conn,
                "SELECT clause_id, version, heading, body, valid_from, valid_to FROM app.policy_chunks "
                "WHERE source = 'paykart' AND clause_id = %s AND version = %s",
                (case["clause_id"], case["clause_version"]),
            )
    return {
        "case": {k: v for k, v in case.items() if k not in HIDDEN} | {"busy": bool(case["active_run_id"])},
        "messages": thread,
        "payments": [asdict(p) for p in payments],
        "refund": refund,
        "files": files,
        "clause": clause,
    }


@router.post("/disputes/{dispute_id}/messages")
async def send_message(
    dispute_id: str, body: NewMessage, user: Customer, services: Services
) -> StreamingResponse:
    """Streams progress as server-sent events. The last event carries the case state."""
    if not await services.cache.allow(f"message:{user.id}", services.settings.rate_limit_messages_per_minute):
        raise HTTPException(429, "You are sending messages very quickly. Wait a minute and try again.")
    events = await services.runner.handle_message(
        user.customer_id or "", dispute_id, body.text,
        client_message_id=body.client_message_id, chosen_ids=body.transaction_ids,
    )  # fmt: skip

    async def stream() -> AsyncIterator[str]:
        async for event in events:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    headers = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
    return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)


@router.post("/disputes/{dispute_id}/files", status_code=201)
async def upload_receipt(
    dispute_id: str, user: Customer, services: Services, file: Annotated[UploadFile, File()]
) -> dict[str, Any]:
    async with services.db.customer(user.customer_id or "") as conn:
        case = await cases.get_case(conn, dispute_id)
        count = await must(
            conn, "SELECT count(*) AS n FROM app.dispute_files WHERE dispute_id = %s", (dispute_id,)
        )
    if case["state"] not in cases.LIVE:
        raise HTTPException(409, "This case is finished, so files can no longer be added.")
    if count["n"] >= MAX_FILES:
        raise HTTPException(409, f"A case can have up to {MAX_FILES} files.")
    if not await services.cache.allow(f"upload:{user.id}", 5):
        raise HTTPException(429, "You are uploading files very quickly. Wait a minute and try again.")
    content = await file.read(MAX_BYTES + 1)
    try:
        return await store_receipt(
            services.db, services.llm, services.settings.agent_version, case, file.filename, content
        )
    except FileRejected as exc:
        raise HTTPException(422, str(exc)) from exc
