"""Case records: opening, reading and changing them. Every change is audited."""

from typing import Any

from psycopg.types.json import Jsonb

from api import audit
from api.db.core import Conn, Database, Row, many, must, one
from api.ids import new_id

LIVE = ("open", "awaiting_customer", "in_review", "refund_pending")


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    """The case changed since it was read, or is not in a state that allows this."""


async def open_case(db: Database, customer_id: str) -> Row:
    """Open a case, or return the customer's unused one so repeated clicks make no clutter."""
    async with db.service() as conn:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))", (customer_id,))
        unused = await one(
            conn,
            "SELECT * FROM app.disputes d WHERE customer_id = %s AND state = 'open' AND NOT EXISTS "
            "(SELECT 1 FROM app.messages m WHERE m.dispute_id = d.id) LIMIT 1",
            (customer_id,),
        )
        if unused:
            return unused
        row = await must(
            conn,
            "INSERT INTO app.disputes (id, customer_id) VALUES (%s, %s) RETURNING *",
            (new_id("DSP"), customer_id),
        )
        await audit.record(conn, customer_id, "case.opened", row["id"])
        return row


async def get_case(conn: Conn, dispute_id: str) -> Row:
    """Uses the connection's scope: a customer asking for someone else's case gets NotFound."""
    row = await one(conn, "SELECT * FROM app.disputes WHERE id = %s", (dispute_id,))
    if row is None:
        raise NotFound(dispute_id)
    return row


async def messages(conn: Conn, dispute_id: str) -> list[Row]:
    return await many(
        conn,
        "SELECT id, author, body, meta, created_at FROM app.messages WHERE dispute_id = %s ORDER BY id",
        (dispute_id,),
    )


async def add_message(
    conn: Conn,
    dispute: Row,
    author: str,
    body: str,
    *,
    meta: dict[str, Any] | None = None,
    key: str | None = None,
) -> Row | None:
    """Returns None if a message with this key was already stored."""
    return await one(
        conn,
        "INSERT INTO app.messages (dispute_id, customer_id, author, body, meta, client_message_id) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (dispute_id, client_message_id) DO NOTHING "
        "RETURNING id, author, body, meta, created_at",
        (dispute["id"], dispute["customer_id"], author, body, Jsonb(meta or {}), key),
    )


_CHANGEABLE = {
    "state", "group_id", "transaction_ids", "risk", "assigned_to", "language", "decision", "reason_code",
    "clause_id", "clause_version", "clarifications", "duplicate_of",
}  # fmt: skip


async def change_case(
    conn: Conn, dispute_id: str, actor: str, *, expected_version: int | None = None, **changes: Any
) -> Row:
    """Update a case and record it. The database refuses state changes that are not allowed."""
    if unknown := changes.keys() - _CHANGEABLE:
        raise ValueError(f"not a case field: {unknown}")
    before = await must(conn, "SELECT * FROM app.disputes WHERE id = %s FOR UPDATE", (dispute_id,))
    if expected_version is not None and before["version"] != expected_version:
        raise Conflict("This case was changed by someone else. Reload it and try again.")
    changed = {k: v for k, v in changes.items() if before[k] != v}
    if not changed:
        return before
    assignments = ", ".join(f"{name} = %s" for name in changed)
    after = await must(
        conn,
        f"UPDATE app.disputes SET {assignments} WHERE id = %s RETURNING *",  # noqa: S608 - checked names
        (*changed.values(), dispute_id),
    )
    await audit.record(
        conn, actor, "case.changed", dispute_id, before={k: before[k] for k in changed}, after=changed
    )
    return after
