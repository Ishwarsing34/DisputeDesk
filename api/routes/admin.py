from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from api import alerts, audit
from api.auth import Admin, Reviewer, Services
from api.db.core import many, must, one

router = APIRouter(tags=["operations"])


class KillSwitch(BaseModel):
    enabled: bool


@router.get("/admin/status")
async def status(_: Reviewer, services: Services) -> dict[str, Any]:
    found = await alerts.status(services.db, services.settings.daily_spend_alert_usd)
    async with services.db.service() as conn:
        flag = await must(conn, "SELECT enabled, updated_at FROM app.flags WHERE key = 'kill_switch'")
    return found | {
        "kill_switch": flag["enabled"],
        "llm_provider": services.llm.provider,
        "agent_version": services.settings.agent_version,
    }


@router.post("/admin/kill-switch")
async def kill_switch(body: KillSwitch, user: Admin, services: Services) -> dict[str, bool]:
    """When on, every new decision goes to a person. Refunds already requested still settle."""
    async with services.db.service() as conn:
        before = await must(conn, "SELECT enabled FROM app.flags WHERE key = 'kill_switch' FOR UPDATE")
        await conn.execute(
            "UPDATE app.flags SET enabled = %s, updated_by = %s, updated_at = now() WHERE key = 'kill_switch'",
            (body.enabled, user.id),
        )
        await audit.record(
            conn, user.id, "kill_switch.set", "kill_switch", before=before, after=body.model_dump()
        )
    return {"enabled": body.enabled}


@router.get("/scorecard")
async def scorecard(services: Services) -> dict[str, Any]:
    """Public on purpose. Latest saved report per suite, agent version and provider."""
    async with services.db.service() as conn:
        reports = await many(
            conn,
            "SELECT DISTINCT ON (suite, agent_version, provider) id, suite, agent_version, provider, model, "
            "repeats, git_sha, created_at FROM app.eval_reports "
            "ORDER BY suite, agent_version, provider, created_at DESC",
        )
        metrics = await many(
            conn,
            "SELECT report_id, metric, score, sample_size FROM app.eval_runs WHERE report_id = ANY(%s)",
            ([r["id"] for r in reports],),
        )
    by_report: dict[str, dict[str, Any]] = {}
    for m in metrics:
        by_report.setdefault(m["report_id"], {})[m["metric"]] = {
            "score": m["score"], "sample_size": m["sample_size"],
        }  # fmt: skip
    return {"reports": [r | {"metrics": by_report.get(r["id"], {})} for r in reports]}


@router.get("/scorecard/reports/{report_id}")
async def report(report_id: str, services: Services) -> dict[str, Any]:
    async with services.db.service() as conn:
        row = await one(conn, "SELECT * FROM app.eval_reports WHERE id = %s", (report_id,))
    if row is None:
        raise HTTPException(404, "That report does not exist.")
    return row
