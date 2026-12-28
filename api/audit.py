"""Append-only record of who did what. Written in the same transaction as the change."""

import json
from contextvars import ContextVar
from typing import Any

from api.db.core import Conn

correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)


async def record(
    conn: Conn,
    actor: str,
    action: str,
    entity_id: str,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        "INSERT INTO app.audit_log (actor, action, entity_id, before, after, correlation_id) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (
            actor,
            action,
            entity_id,
            json.dumps(before, default=str) if before is not None else None,
            json.dumps(after, default=str) if after is not None else None,
            correlation_id.get(),
        ),
    )
