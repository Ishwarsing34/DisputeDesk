"""The review desk: what a person sees, and how their decision is applied."""

from typing import Any, Literal

from api import audit, cases
from api.agent.runner import AgentRunner
from api.db.core import Database, Row, many, must, one
from api.paykart import IncompleteRecord, PayKart, SourceUnavailable, sync_payments
from api.refunds.rules import assess

Choice = Literal["approve", "reject", "ask_proof"]


class NotAllowed(ValueError):
    """The rules do not allow this decision, whoever makes it."""


class ReviewDesk:
    def __init__(self, db: Database, paykart: PayKart, runner: AgentRunner, clock: Any) -> None:
        self._db, self._paykart, self._runner, self._clock = db, paykart, runner, clock

    async def queue(self) -> list[Row]:
        """Oldest first, then largest: nobody waits forever, and big cases break ties."""
        async with self._db.service() as conn:
            return await many(
                conn,
                """
                SELECT v.id, v.dispute_id, v.reasons, v.created_at, d.risk, d.version, d.language,
                       d.assigned_to, u.display_name AS assigned_name, c.name AS customer_name,
                       t.merchant, t.amount_paise, cardinality(d.transaction_ids) AS payment_count
                FROM app.reviews v
                JOIN app.disputes d ON d.id = v.dispute_id
                JOIN app.customers c ON c.id = d.customer_id
                LEFT JOIN app.users u ON u.id = d.assigned_to
                LEFT JOIN app.transactions t ON t.id = d.transaction_ids[1]
                WHERE v.status = 'pending'
                ORDER BY date_trunc('hour', v.created_at), t.amount_paise DESC NULLS LAST, v.created_at
                LIMIT 100
                """,
            )

    async def _reassess(self, customer_id: str, ids: list[str]) -> tuple[list[Any], Any, str | None]:
        """Look at PayKart now, not at what the agent saw earlier."""
        try:
            loaded = [await self._paykart.fresh_payment(i) for i in ids]
        except SourceUnavailable:
            return [], None, "PayKart is not answering, so nothing can be approved right now."
        except IncompleteRecord:
            return [], None, "PayKart's record is incomplete, so this payment cannot be approved."
        payments = [p for p in loaded if p is not None and p.customer_id == customer_id]
        async with self._db.service() as conn:
            await sync_payments(conn, payments)
        if len(payments) < 2:
            return payments, None, "There are no matching payments to refund."
        verdict = assess(payments, self._clock())
        return (
            payments,
            verdict,
            None if verdict.reviewer_can_approve else BLOCKS.get(verdict.reason, verdict.reason),
        )

    async def detail(self, review_id: str) -> dict[str, Any]:
        async with self._db.service() as conn:
            review = await one(conn, "SELECT * FROM app.reviews WHERE id = %s", (review_id,))
            if review is None:
                raise cases.NotFound(review_id)
            case = await cases.get_case(conn, review["dispute_id"])
            thread = await cases.messages(conn, case["id"])
            customer = await must(conn, "SELECT * FROM app.customers WHERE id = %s", (case["customer_id"],))
            run = await must(conn, "SELECT * FROM app.agent_runs WHERE id = %s", (review["run_id"],))
            # An appeal starts a new run; show the reasoning that led to the first decision too.
            earlier = await one(
                conn,
                "SELECT detail FROM app.agent_runs WHERE dispute_id = %s AND detail->'proposal' <> 'null' "
                "ORDER BY started_at DESC LIMIT 1",
                (case["id"],),
            )
            files = await many(
                conn,
                "SELECT id, filename, media_type, status, extracted_text FROM app.dispute_files "
                "WHERE dispute_id = %s ORDER BY created_at",
                (case["id"],),
            )
            history = await many(
                conn, "SELECT at, actor, action, before, after FROM app.audit_log WHERE entity_id = %s ORDER BY id",
                (case["id"],),
            )  # fmt: skip
        payments, verdict, blocked = await self._reassess(case["customer_id"], case["transaction_ids"])
        found = (earlier or run)["detail"]
        return {
            "review": review,
            "case": case,
            "customer": customer,
            "messages": thread,
            "files": files,
            "history": history,
            "payments": payments,
            "rules": verdict,
            "approve_blocked": blocked,
            "proposal": found.get("proposal"),
            "clauses": found.get("clauses") or [],
            "signals": run["detail"].get("input_signals") or [],
            "run": {k: run[k] for k in ("id", "agent_version", "provider", "model", "trace_id")},
        }

    async def assign(self, review_id: str, reviewer_id: str) -> None:
        async with self._db.service() as conn:
            review = await one(
                conn, "SELECT dispute_id FROM app.reviews WHERE id = %s AND status = 'pending'", (review_id,)
            )
            if review is None:
                raise cases.NotFound(review_id)
            await cases.change_case(conn, review["dispute_id"], reviewer_id, assigned_to=reviewer_id)

    async def decide(
        self, review_id: str, reviewer_id: str, choice: Choice, note: str, expected_version: int
    ) -> Row:
        async with self._db.service() as conn:
            review = await one(conn, "SELECT * FROM app.reviews WHERE id = %s", (review_id,))
            if review is None:
                raise cases.NotFound(review_id)
            if review["status"] != "pending":
                raise cases.Conflict("Someone else has already decided this case.")
            case = await cases.get_case(conn, review["dispute_id"])
        if choice == "approve":
            _, _, blocked = await self._reassess(case["customer_id"], case["transaction_ids"])
            if blocked:
                raise NotAllowed(blocked)
        async with self._db.service() as conn:
            await cases.change_case(
                conn, case["id"], reviewer_id, expected_version=expected_version, assigned_to=reviewer_id
            )
            decided = await one(
                conn,
                "UPDATE app.reviews SET status = 'decided', decision = %s, note = %s, reviewer_id = %s, "
                "decided_at = now() WHERE id = %s AND status = 'pending' RETURNING *",
                (choice, note, reviewer_id, review_id),
            )
            if decided is None:
                raise cases.Conflict("Someone else has already decided this case.")
            await audit.record(
                conn, reviewer_id, f"review.{choice}", case["id"], after={"review": review_id, "note": note}
            )
        await self._runner.resume_review(decided)
        async with self._db.service() as conn:
            return await cases.get_case(conn, case["id"])


BLOCKS = {
    "separate_orders": "Clause 2.2: these are two separate orders, so nobody can refund them as a duplicate.",
    "not_captured": "Clause 2.3: one payment was never collected, so there is nothing to refund.",
    "already_refunded": "Clause 3.2: this duplicate was already refunded.",
    "partial_refund": "Clause 3.3: part of this payment was refunded. Settle the rest directly in PayKart.",
    "chargeback_open": "Clause 3.4: a bank chargeback is open. Refunding could return the money twice.",
    "outside_claim_window": "Clause 4.1: the claim came after the time limit.",
    "no_policy": "No policy covers the payment date.",
}
