"""The money tests: no AI involved anywhere in this file."""

import asyncio

import httpx
import psycopg
import pytest

from api.cache import Cache
from api.db.core import many, must, one
from api.ids import new_id
from api.paykart import PayKart
from api.refunds.rules import Limits
from api.refunds.service import RefundService
from tests.conftest import KEY, NOW


async def provider_refunds(provider, payment_ids):
    async with provider.state.db.service() as conn:
        return await many(conn, "SELECT * FROM paykart.refunds WHERE payment_id = ANY(%s)", (payment_ids,))


async def pair_case(world, save, new_dispute, rupees=500.0):
    customer = world.customer()
    pair = world.plant_duplicate(customer, "Chai Point", rupees)
    await save(world)
    return customer, [p.id for p in pair], await new_dispute(customer)


async def add_reviewer(db) -> str:
    reviewer = new_id("USR")
    async with db.service() as conn:
        await conn.execute(
            "INSERT INTO app.users (id, email, display_name, password_hash, role) VALUES (%s, %s, 'R', 'x', 'reviewer')",
            (reviewer, f"{reviewer.lower()}@test"),
        )
    return reviewer


async def test_refunds_the_later_payment_once(db, provider, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    first = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    again = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert first.status == again.status == "succeeded"
    assert first.refund["id"] == again.refund["id"]
    paid = await provider_refunds(provider, ids)
    assert [(p["payment_id"], p["amount_paise"]) for p in paid] == [(ids[1], 50_000)]
    async with db.service() as conn:
        case = await must(conn, "SELECT * FROM app.disputes WHERE id = %s", (dispute,))
        log = await many(conn, "SELECT action FROM app.audit_log WHERE entity_id = %s", (first.refund["id"],))
    assert case["state"] == "refunded"
    assert [r["action"] for r in log] == ["refund.requested", "refund.succeeded"]


async def test_50_parallel_requests_make_one_refund(provider, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    results = await asyncio.gather(
        *(refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids) for _ in range(50))
    )
    assert len(await provider_refunds(provider, ids)) == 1
    assert len({r.refund["id"] for r in results if r.refund}) == 1


async def test_50_parallel_requests_without_the_lock(db, cache, paykart, provider, world, save, new_dispute):
    """The database constraint must hold on its own, as if Redis had handed out 50 locks."""

    class BrokenLock(Cache):
        def lock(self, name, ttl_s=30):
            return super().lock(new_id(name))

    from tests.conftest import REDIS

    broken = BrokenLock(REDIS)
    service = RefundService(db, broken, paykart, Limits(200_000, 3), lambda: NOW)
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    results = await asyncio.gather(
        *(service.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids) for _ in range(50))
    )
    await broken.close()
    assert len(await provider_refunds(provider, ids)) == 1
    assert len({r.refund["id"] for r in results if r.refund}) == 1


async def test_pair_flip_pays_once(provider, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    other = await new_dispute(customer)
    await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    flipped = await refunds.request(dispute_id=other, customer_id=customer, transaction_ids=ids[::-1])
    assert len(await provider_refunds(provider, ids)) == 1
    assert flipped.refund["transaction_id"] == ids[1]


async def test_another_customers_payments_are_refused(provider, refunds, world, save, new_dispute):
    _victim, ids, _ = await pair_case(world, save, new_dispute)
    world.payments.clear()
    world.customers.clear()
    world.prefix += "X"
    attacker = world.customer()
    await save(world)
    result = await refunds.request(
        dispute_id=await new_dispute(attacker), customer_id=attacker, transaction_ids=ids
    )
    assert (result.status, result.blocks) == ("blocked", ["payments_not_found"])
    assert await provider_refunds(provider, ids) == []


async def test_limits_wait_for_a_person_who_can_approve(db, provider, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute, rupees=5000)
    blocked = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert (blocked.status, blocked.blocks) == ("blocked", ["over_auto_limit"])
    reviewer = await add_reviewer(db)
    approved = await refunds.request(
        dispute_id=dispute, customer_id=customer, transaction_ids=ids, approver_id=reviewer
    )
    assert approved.status == "succeeded"
    assert approved.refund["approved_by"] == reviewer


async def test_a_person_cannot_approve_separate_orders(db, provider, refunds, world, save, new_dispute):
    customer = world.customer()
    ids = [p.id for p in world.plant_separate_orders(customer, "Metro Mart", 300)]
    await save(world)
    result = await refunds.request(
        dispute_id=await new_dispute(customer),
        customer_id=customer,
        transaction_ids=ids,
        approver_id=await add_reviewer(db),
    )
    assert (result.status, result.blocks) == ("blocked", ["separate_orders"])
    assert await provider_refunds(provider, ids) == []


async def test_only_three_automatic_refunds_in_parallel(provider, refunds, world, save, new_dispute):
    customer = world.customer()
    pairs = [[p.id for p in world.plant_duplicate(customer, "Toy Town", 100 + i)] for i in range(8)]
    await save(world)
    cases = [await new_dispute(customer) for _ in pairs]
    results = await asyncio.gather(
        *(
            refunds.request(dispute_id=c, customer_id=customer, transaction_ids=ids)
            for c, ids in zip(cases, pairs, strict=True)
        )
    )
    assert sorted(r.status for r in results) == ["blocked"] * 5 + ["succeeded"] * 3
    assert len(await provider_refunds(provider, [i for p in pairs for i in p])) == 3


async def test_paid_but_no_reply_is_unknown_then_reconciled(
    db, provider, refunds, faults, world, save, new_dispute
):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    faults(pay_without_reply_next=1)
    result = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert (result.status, result.refund["state"]) == ("pending", "unknown")
    async with db.service() as conn:
        case = await must(conn, "SELECT state FROM app.disputes WHERE id = %s", (dispute,))
    assert case["state"] == "refund_pending"

    settled = await refunds.reconcile()
    assert result.refund["id"] in [r["id"] for r in settled]
    assert len(await provider_refunds(provider, ids)) == 1
    async with db.service() as conn:
        case = await must(conn, "SELECT state FROM app.disputes WHERE id = %s", (dispute,))
        told = await many(conn, "SELECT body FROM app.messages WHERE dispute_id = %s", (dispute,))
    assert case["state"] == "refunded"
    assert len(told) == 1 and "PKR" in told[0]["body"]


async def test_restart_in_the_middle_of_a_refund(
    db, provider, refunds, world, save, new_dispute, monkeypatch
):
    """The process dies after reserving the refund and before calling PayKart."""
    customer, ids, dispute = await pair_case(world, save, new_dispute)

    async def crash(*_args, **_kwargs):
        raise RuntimeError("process killed")

    with monkeypatch.context() as patch:
        patch.setattr(refunds._paykart, "refund", crash)
        with pytest.raises(RuntimeError):
            await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    from datetime import timedelta

    assert await provider_refunds(provider, ids) == []
    await refunds.reconcile(grace=timedelta(0))
    await refunds.reconcile(grace=timedelta(0))
    assert len(await provider_refunds(provider, ids)) == 1


async def test_declined_refund_can_only_be_retried_by_a_person(
    db, provider, refunds, faults, world, save, new_dispute
):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    faults(decline_next_refunds=1)
    failed = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert failed.status == "failed"
    auto = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert auto.status == "failed"
    assert await provider_refunds(provider, ids) == []
    retried = await refunds.request(
        dispute_id=dispute,
        customer_id=customer,
        transaction_ids=ids,
        approver_id=await add_reviewer(db),
    )
    assert retried.status == "succeeded"
    assert retried.refund["attempts"] == 2


async def test_redis_down_sends_automatic_refunds_to_review(db, paykart, provider, world, save, new_dispute):
    dead = Cache("redis://127.0.0.1:1/0")
    service = RefundService(db, dead, paykart, Limits(200_000, 3), lambda: NOW)
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    result = await service.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert (result.status, result.blocks) == ("blocked", ["redis_unavailable"])
    approved = await service.request(
        dispute_id=dispute,
        customer_id=customer,
        transaction_ids=ids,
        approver_id=await add_reviewer(db),
    )
    await dead.close()
    assert approved.status == "succeeded"


async def test_source_down_and_missing_fields_block(refunds, faults, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    faults(down=True)
    result = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    assert result.blocks == ["source_unavailable"]
    faults()
    world.payments.clear()
    world.customers.clear()
    world.prefix += "M"
    customer = world.customer()
    pair = world.plant_duplicate(customer, "Book Barn", 200)
    pair[1].hidden_fields = ["ordRef"]
    await save(world)
    result = await refunds.request(
        dispute_id=await new_dispute(customer),
        customer_id=customer,
        transaction_ids=[p.id for p in pair],
    )
    assert result.blocks == ["incomplete_record"]


async def test_network_timeout_is_unknown_never_failed(cache):
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = PayKart("http://x", KEY, cache, transport=httpx.MockTransport(slow))
    from tests.test_rules import A

    assert (await client.refund(A, "k")).state == "unknown"
    await client.close()


# ---- the database refuses, whatever the application does


async def test_database_rejects_wrong_refunds(db, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    done = await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    row = done.refund
    columns = (
        "(id, group_id, transaction_id, idempotency_key, customer_id, dispute_id, amount_paise, approval)"
    )
    for transaction, amount in ((ids[0], 50_000), (ids[1], 1), (ids[1], 50_000)):
        with pytest.raises(psycopg.errors.IntegrityError):
            async with db.service() as conn:
                await conn.execute(
                    f"INSERT INTO app.refunds {columns} VALUES (%s, %s, %s, %s, %s, %s, %s, 'auto')",
                    (
                        new_id("RFD"),
                        row["group_id"],
                        transaction,
                        new_id("K"),
                        customer,
                        dispute,
                        amount,
                    ),
                )
    for change in ("state = 'requested'", "amount_paise = 1", "state = 'failed'"):
        with pytest.raises(psycopg.errors.CheckViolation):
            async with db.service() as conn:
                await conn.execute(f"UPDATE app.refunds SET {change} WHERE id = %s", (row["id"],))


async def test_case_cannot_be_marked_refunded_without_a_refund(db, world, save, new_dispute):
    _, _, dispute = await pair_case(world, save, new_dispute)
    async with db.service() as conn:
        await conn.execute("UPDATE app.disputes SET state = 'refund_pending' WHERE id = %s", (dispute,))
    with pytest.raises(psycopg.errors.CheckViolation):
        async with db.service() as conn:
            await conn.execute("UPDATE app.disputes SET state = 'refunded' WHERE id = %s", (dispute,))


async def test_audit_log_is_append_only(db, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    for statement in ("UPDATE app.audit_log SET actor = 'x'", "DELETE FROM app.audit_log"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with db.service() as conn:
                await conn.execute(statement)


async def test_row_level_security(db, refunds, world, save, new_dispute):
    customer, ids, dispute = await pair_case(world, save, new_dispute)
    await refunds.request(dispute_id=dispute, customer_id=customer, transaction_ids=ids)
    stranger = world.prefix + "stranger"
    async with db.customer(stranger) as conn:
        for table in (
            "transactions",
            "disputes",
            "refunds",
            "messages",
            "customers",
            "audit_log",
            "users",
        ):
            assert await many(conn, f"SELECT * FROM app.{table}") == [], table
    async with db.customer(customer) as conn:
        assert len(await many(conn, "SELECT * FROM app.refunds")) == 1
        changed = await conn.execute("UPDATE app.refunds SET last_error = 'x'")
        assert changed.rowcount == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        async with db.service() as conn:
            await one(conn, "SELECT * FROM paykart.payments")
