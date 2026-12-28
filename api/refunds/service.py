"""The only code that can move money.

It never trusts its caller. Whether the request comes from the agent or a reviewer, it reloads
both payments from PayKart, runs the rules again, and relies on database constraints for the
final word. The model has no reference to this class.
"""

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from psycopg.errors import CheckViolation, UniqueViolation

from api import audit, texts
from api.cache import Cache, LockBusy, LockUnavailable
from api.db.core import Conn, Database, Row, many, must, one
from api.ids import new_id
from api.paykart import (
    IncompleteRecord,
    PayKart,
    RefundReply,
    SourceUnavailable,
    sync_payments,
)
from api.refunds.rules import Assessment, Limits, Payment, assess, limit_blocks, refund_target

log = logging.getLogger(__name__)

LOCK_WAIT_S = 5.0
IN_FLIGHT_GRACE = timedelta(seconds=60)


@dataclass(frozen=True)
class RefundOutcome:
    """`blocked` means nothing was attempted and `blocks` says why."""

    status: Literal["succeeded", "pending", "failed", "blocked"]
    refund: Row | None = None
    blocks: list[str] = field(default_factory=list)
    assessment: Assessment | None = None


def group_id_for(customer_id: str, root_order_id: str) -> str:
    digest = hashlib.sha256(f"{customer_id}|{root_order_id}".encode()).hexdigest()
    return f"GRP-{digest[:12].upper()}"


def _outcome_for(refund: Row) -> RefundOutcome:
    state = refund["state"]
    return RefundOutcome(
        "succeeded" if state == "succeeded" else "failed" if state == "failed" else "pending",
        refund,
    )


async def _lock_customer(conn: Conn, customer_id: str) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (customer_id,))


class RefundService:
    def __init__(
        self,
        db: Database,
        cache: Cache,
        paykart: PayKart,
        limits: Limits,
        clock: Callable[[], datetime],
    ) -> None:
        self._db, self._cache, self._paykart = db, cache, paykart
        self._limits, self._clock = limits, clock

    async def request(
        self,
        *,
        dispute_id: str,
        customer_id: str,
        transaction_ids: list[str],
        approver_id: str | None = None,
    ) -> RefundOutcome:
        """Refund the duplicate in this group once. `approver_id` is set only for human approval."""
        try:
            payments = await self._reload(customer_id, transaction_ids)
        except SourceUnavailable:
            return RefundOutcome("blocked", blocks=["source_unavailable"])
        except IncompleteRecord:
            return RefundOutcome("blocked", blocks=["incomplete_record"])
        if payments is None or len(payments) < 2:
            return RefundOutcome("blocked", blocks=["payments_not_found"])

        group_id = group_id_for(customer_id, payments[0].root_order_id)
        try:
            async with self._locked(group_id):
                return await self._refund(dispute_id, customer_id, group_id, transaction_ids, approver_id)
        except LockBusy:
            return RefundOutcome("blocked", blocks=["refund_in_progress"])
        except LockUnavailable:
            if approver_id is None:
                return RefundOutcome("blocked", blocks=["redis_unavailable"])
            # A person has approved, and the database constraints still allow only one refund.
            return await self._refund(dispute_id, customer_id, group_id, transaction_ids, approver_id)

    def _locked(self, group_id: str) -> "_WaitingLock":
        return _WaitingLock(self._cache, f"refund:{group_id}")

    async def _reload(self, customer_id: str, ids: list[str]) -> list[Payment] | None:
        loaded = await asyncio.gather(*(self._paykart.fresh_payment(i) for i in dict.fromkeys(ids)))
        payments = [p for p in loaded if p is not None]
        if len(payments) != len(loaded) or any(p.customer_id != customer_id for p in payments):
            return None
        return payments

    async def _refund(
        self,
        dispute_id: str,
        customer_id: str,
        group_id: str,
        transaction_ids: list[str],
        approver_id: str | None,
    ) -> RefundOutcome:
        async with self._db.service() as conn:
            existing = await one(conn, "SELECT * FROM app.refunds WHERE group_id = %s", (group_id,))
        if existing and not (existing["state"] == "failed" and approver_id):
            return _outcome_for(existing)

        # Read again now that we hold the lock: the facts may have changed while we waited.
        try:
            payments = await self._reload(customer_id, transaction_ids)
        except (SourceUnavailable, IncompleteRecord):
            return RefundOutcome("blocked", blocks=["source_unavailable"])
        if payments is None:
            return RefundOutcome("blocked", blocks=["payments_not_found"])

        verdict = assess(payments, self._clock())
        allowed = verdict.decision == "refund" or (approver_id and verdict.reviewer_can_approve)
        if not allowed:
            return RefundOutcome("blocked", blocks=[verdict.reason], assessment=verdict)

        try:
            async with self._db.service() as conn:
                claimed = await self._claim(conn, dispute_id, customer_id, group_id, payments, approver_id)
        except UniqueViolation as exc:
            log.warning("refund stopped by constraint", extra={"constraint": exc.diag.constraint_name})
            async with self._db.service() as conn:
                existing = await one(conn, "SELECT * FROM app.refunds WHERE group_id = %s", (group_id,))
            if existing:
                return _outcome_for(existing)
            return RefundOutcome("blocked", blocks=["another_case_open"])
        except CheckViolation as exc:
            log.error("refund refused by database rule", extra={"reason": exc.diag.message_primary})
            return RefundOutcome("blocked", blocks=["database_rule"], assessment=verdict)
        if isinstance(claimed, RefundOutcome):
            return claimed

        # No transaction is open while we wait for the payment system.
        _, extra = refund_target(payments)
        reply = await self._paykart.refund(extra, claimed["idempotency_key"])
        refund = await self.settle(claimed["id"], reply)
        await self._paykart.forget(customer_id)
        return _outcome_for(refund)

    async def _claim(
        self,
        conn: Conn,
        dispute_id: str,
        customer_id: str,
        group_id: str,
        payments: list[Payment],
        approver_id: str | None,
    ) -> Row | RefundOutcome:
        """Reserve the refund in the database, or say why it was not reserved."""
        # Serialise per customer so parallel requests cannot all pass the 30-day count.
        await _lock_customer(conn, customer_id)
        existing = await one(conn, "SELECT * FROM app.refunds WHERE group_id = %s", (group_id,))
        if existing and not (existing["state"] == "failed" and approver_id):
            return _outcome_for(existing)
        keep, extra = refund_target(payments)

        if approver_id is None:
            blocks = limit_blocks(
                extra.amount_paise, await self._recent_auto_refunds(conn, customer_id), self._limits
            )
            flag = await must(conn, "SELECT enabled FROM app.flags WHERE key = 'kill_switch'")
            if flag["enabled"]:
                blocks.append("kill_switch")
            if blocks:
                return RefundOutcome("blocked", blocks=blocks)

        await sync_payments(conn, payments)
        await conn.execute(
            "INSERT INTO app.duplicate_groups (id, customer_id, order_id, kept_transaction_id, "
            "refund_transaction_id) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (customer_id, order_id) DO NOTHING",
            (group_id, customer_id, extra.root_order_id, keep.id, extra.id),
        )
        await conn.execute(
            "UPDATE app.disputes SET group_id = %s, state = 'refund_pending', decision = 'refund' "
            "WHERE id = %s AND customer_id = %s",
            (group_id, dispute_id, customer_id),
        )
        approval = "human" if approver_id else "auto"
        refund = await one(
            conn,
            "UPDATE app.refunds SET state = 'requested', approval = %s, approved_by = %s, "
            "attempts = attempts + 1 WHERE group_id = %s AND state = 'failed' RETURNING *",
            (approval, approver_id, group_id),
        )
        if refund is None:
            refund = await must(
                conn,
                "INSERT INTO app.refunds (id, group_id, transaction_id, idempotency_key, customer_id, "
                "dispute_id, amount_paise, approval, approved_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
                (new_id("RFD"), group_id, extra.id, f"dd-{group_id}", customer_id, dispute_id,
                 extra.amount_paise, approval, approver_id),
            )  # fmt: skip
        await audit.record(
            conn,
            approver_id or "refund-service",
            "refund.requested",
            refund["id"],
            after={"dispute": dispute_id, "payment": extra.id, "amount_paise": extra.amount_paise,
                   "approval": approval},
        )  # fmt: skip
        return refund

    async def _recent_auto_refunds(self, conn: Conn, customer_id: str) -> int:
        row = await must(
            conn,
            "SELECT count(*) AS n FROM app.refunds WHERE customer_id = %s AND approval = 'auto' "
            "AND state <> 'failed' AND requested_at >= %s",
            (customer_id, self._clock() - timedelta(days=30)),
        )
        return int(row["n"])

    async def settle(self, refund_id: str, reply: RefundReply, *, announce: bool = False) -> Row:
        """Save what PayKart told us. Safe to call twice: a settled refund does not change."""
        async with self._db.service() as conn:
            refund = await must(conn, "SELECT * FROM app.refunds WHERE id = %s FOR UPDATE", (refund_id,))
            if refund["state"] not in ("requested", "unknown") or reply.state == "not_found":
                return refund
            if reply.state == "unknown" and refund["state"] == "unknown":
                return refund
            updated = await must(
                conn,
                "UPDATE app.refunds SET state = %s, provider_ref = %s, last_error = %s "
                "WHERE id = %s RETURNING *",
                (reply.state, reply.reference, reply.error, refund_id),
            )
            await audit.record(
                conn,
                "refund-service",
                f"refund.{reply.state}",
                refund_id,
                before={"state": refund["state"]},
                after={"state": reply.state, "provider_ref": reply.reference, "error": reply.error},
            )
            if reply.state == "succeeded":
                await self._mark_refunded(conn, updated, announce)
            return updated

    async def _mark_refunded(self, conn: Conn, refund: Row, announce: bool) -> None:
        await conn.execute(
            "UPDATE app.transactions SET refunded_paise = amount_paise, refund_ref = %s WHERE id = %s",
            (refund["provider_ref"], refund["transaction_id"]),
        )
        dispute = await one(
            conn,
            "UPDATE app.disputes SET state = 'refunded' WHERE id = %s AND state = 'refund_pending' "
            "RETURNING *",
            (refund["dispute_id"],),
        )
        if announce and dispute:
            await conn.execute(
                "INSERT INTO app.messages (dispute_id, customer_id, author, body) "
                "VALUES (%s, %s, 'agent', %s)",
                (
                    dispute["id"],
                    dispute["customer_id"],
                    texts.refund_confirmed(
                        dispute["language"], refund["amount_paise"], refund["provider_ref"]
                    ),
                ),
            )

    async def reconcile(self, *, grace: timedelta = IN_FLIGHT_GRACE) -> list[Row]:
        """Settle refunds whose result we never learned, including after a crash mid-refund.

        PayKart is asked what happened first. Only if it has no record do we ask again, with the
        same idempotency key, so a request that arrives late still pays once.
        """
        async with self._db.service() as conn:
            waiting = await many(
                conn,
                "SELECT * FROM app.refunds WHERE state = 'unknown' "
                "OR (state = 'requested' AND updated_at < now() - %s) ORDER BY requested_at LIMIT 50",
                (grace,),
            )
        settled = []
        for refund in waiting:
            try:
                reply = await self._paykart.find_refund(refund["idempotency_key"])
                if reply.state == "not_found":
                    payment = await self._paykart.fresh_payment(refund["transaction_id"])
                    if payment is None or payment.amount_paise != refund["amount_paise"]:
                        reply = RefundReply("failed", error="payment changed")
                    else:
                        reply = await self._paykart.refund(payment, refund["idempotency_key"])
            except (SourceUnavailable, IncompleteRecord):
                continue  # still unknown; the next run tries again
            result = await self.settle(refund["id"], reply, announce=True)
            if result["state"] in ("succeeded", "failed"):
                await self._paykart.forget(refund["customer_id"])
                settled.append(result)
        return settled


class _WaitingLock:
    """Take the refund lock, waiting a few seconds for a parallel request to finish."""

    def __init__(self, cache: Cache, name: str) -> None:
        self._cache, self._name = cache, name

    async def __aenter__(self) -> None:
        deadline = asyncio.get_running_loop().time() + LOCK_WAIT_S
        while True:
            self._held = self._cache.lock(self._name)
            try:
                await self._held.__aenter__()
                return
            except LockBusy:
                if asyncio.get_running_loop().time() >= deadline:
                    raise
                await asyncio.sleep(0.1)

    async def __aexit__(self, *exc_info: object) -> None:
        await self._held.__aexit__(None, None, None)
