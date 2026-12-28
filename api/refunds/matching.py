"""Find payments that look like duplicates. SQL does the matching: exact, cheap, repeatable."""

from datetime import datetime, timedelta

from api.db.core import Conn, many
from api.refunds.rules import MATCH_WINDOW, Payment

LOOKBACK = timedelta(days=400)

PAYMENT_COLUMNS = (
    "id, customer_id, order_id, root_order_id, merchant, amount_paise, status, "
    "refunded_paise, refund_ref, chargeback_open, created_at"
)


async def load_payments(conn: Conn, customer_id: str, ids: list[str]) -> list[Payment]:
    rows = await many(
        conn,
        f"SELECT {PAYMENT_COLUMNS} FROM app.transactions "  # noqa: S608 - constant column list
        "WHERE customer_id = %s AND id = ANY(%s) ORDER BY created_at, id",
        (customer_id, ids),
    )
    return [Payment(**row) for row in rows]


async def find_groups(conn: Conn, customer_id: str, now: datetime) -> list[list[Payment]]:
    """Groups of payments with the same merchant and amount made within a day of each other."""
    pairs = await many(
        conn,
        """
        SELECT a.id AS a, b.id AS b, a.root_order_id = b.root_order_id AS same_order
        FROM app.transactions a
        JOIN app.transactions b
          ON b.customer_id = a.customer_id AND b.merchant = a.merchant
         AND b.amount_paise = a.amount_paise
         AND (b.created_at, b.id) > (a.created_at, a.id)
         AND b.created_at - a.created_at <= %s
        WHERE a.customer_id = %s AND a.created_at >= %s
        ORDER BY a.created_at, b.created_at
        """,
        (MATCH_WINDOW, customer_id, now - LOOKBACK),
    )
    # Payments that share an order belong together. Look-alikes with other orders are grouped
    # only when they do not already belong to such a group.
    groups = _connect([(p["a"], p["b"]) for p in pairs if p["same_order"]])
    taken = {member for group in groups for member in group}
    groups += _connect(
        [
            (p["a"], p["b"])
            for p in pairs
            if not p["same_order"] and p["a"] not in taken and p["b"] not in taken
        ]
    )
    payments = {p.id: p for p in await load_payments(conn, customer_id, [i for g in groups for i in g])}
    result = [sorted((payments[i] for i in g), key=lambda p: (p.created_at, p.id)) for g in groups]
    return sorted(result, key=lambda g: g[-1].created_at, reverse=True)


def _connect(pairs: list[tuple[str, str]]) -> list[set[str]]:
    groups: list[set[str]] = []
    for a, b in pairs:
        touching = [g for g in groups if a in g or b in g]
        merged = {a, b}.union(*touching)
        groups = [g for g in groups if g not in touching] + [merged]
    return groups
