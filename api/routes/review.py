from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from api.auth import Reviewer, Services
from api.db.core import one
from api.reviews import NotAllowed

router = APIRouter(prefix="/review", tags=["review"])


class ReviewDecision(BaseModel):
    decision: Literal["approve", "reject", "ask_proof"]
    reason: str = Field(min_length=5, max_length=500)
    version: int


@router.get("/queue")
async def queue(_: Reviewer, services: Services) -> list[dict[str, Any]]:
    return await services.desk.queue()


@router.get("/{review_id}")
async def detail(review_id: str, _: Reviewer, services: Services) -> dict[str, Any]:
    found = await services.desk.detail(review_id)
    found["payments"] = [asdict(p) for p in found["payments"]]
    found["rules"] = asdict(found["rules"]) if found["rules"] else None
    return found


@router.post("/{review_id}/assign", status_code=204)
async def assign(review_id: str, user: Reviewer, services: Services) -> None:
    await services.desk.assign(review_id, user.id)


@router.post("/{review_id}/decision")
async def decide(review_id: str, body: ReviewDecision, user: Reviewer, services: Services) -> dict[str, Any]:
    try:
        case = await services.desk.decide(
            review_id, user.id, body.decision, body.reason.strip(), body.version
        )
    except NotAllowed as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": case["id"], "state": case["state"]}


@router.get("/files/{file_id}")
async def download(file_id: str, _: Reviewer, services: Services) -> Response:
    async with services.db.service() as conn:
        row = await one(conn, "SELECT * FROM app.dispute_files WHERE id = %s", (file_id,))
    if row is None:
        raise HTTPException(404, "That file does not exist.")
    # Always a download, never rendered on our own origin.
    return Response(
        bytes(row["content"]),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{row["filename"]}"'.encode(
                "ascii", "ignore"
            ).decode()
        },
    )
