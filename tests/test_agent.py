"""The agent end to end, with the offline model, real Postgres, Redis and the mock PayKart."""

import asyncio
from datetime import timedelta

import pytest

from api import cases
from api.agent.llm import MockLLM
from api.agent.runner import CaseBusy
from api.db.core import many, must, one


async def pending_review(app, dispute_id):
    async with app.db.service() as conn:
        return await one(
            conn, "SELECT * FROM app.reviews WHERE dispute_id = %s AND status = 'pending'", (dispute_id,)
        )


async def test_riyas_hinglish_case_end_to_end(build, talk, world, save, paid_out):
    riya = world.customer("Riya Sharma")
    pair = world.plant_duplicate(riya, "Chai Point", 500)
    world.noise(riya, 20)
    await save(world)
    app = await build()
    events, case, messages = await talk(app, riya, "Paisa do baar kat gaya, refund karo.")
    assert (case["state"], case["decision"], case["clause_id"]) == ("refunded", "refund", "3.1")
    assert case["language"] == "hinglish"
    reply = messages[-1]["body"]
    assert "₹500" in reply and "clause 3.1" in reply and "PKR" in reply
    assert await paid_out([pair[1]]) == 50_000 and await paid_out([pair[0]]) == 0
    steps = [e["step"] for e in events if e["type"] == "progress"]
    assert steps == ["classify", "collect", "retrieve", "decide", "verify", "act", "reply"]
    async with app.db.service() as conn:
        run = await must(conn, "SELECT * FROM app.agent_runs WHERE dispute_id = %s", (case["id"],))
    assert (run["status"], run["provider"]) == ("completed", "mock")
    assert run["detail"]["proposal"]["decision"] == "refund" and run["input_tokens"] > 0


PLANS = {
    "separate_orders": lambda w, c: w.plant_separate_orders(c, "Metro Mart", 349),
    "not_captured": lambda w, c: w.plant_uncaptured(c, "Cine Star", 780, "pending"),
    "outside_claim_window": lambda w, c: w.plant_duplicate(c, "Toy Town", 300, days_ago=55),
    "linked_orders": lambda w, c: w.plant_app_retry(c, "Kite Fashion", 899),
    "three_or_more": lambda w, c: w.plant_three(c, "Rail Snacks", 120),
}


@pytest.mark.parametrize(
    ("situation", "state"),
    [
        ("separate_orders", "rejected"),
        ("not_captured", "rejected"),
        ("outside_claim_window", "rejected"),  # paid under 2026.1, which allows 30 days
        ("linked_orders", "in_review"),
        ("three_or_more", "in_review"),
    ],
)
async def test_situations(build, talk, world, save, paid_out, situation, state):
    customer = world.customer()
    payments = PLANS[situation](world, customer)
    await save(world)
    _, case, messages = await talk(await build(), customer, "I was charged twice, please refund")
    assert (case["state"], case["reason_code"]) == (state, situation)
    assert await paid_out(payments) == 0
    if state == "rejected":
        assert f"clause {case['clause_id']}" in messages[-1]["body"]


async def test_already_refunded_shares_the_reference(build, talk, world, save):
    customer = world.customer()
    pair = world.plant_duplicate(customer, "Book Barn", 420)
    reference = world.refund(pair[1])
    await save(world)
    _, case, messages = await talk(await build(), customer, "charged twice at book barn")
    assert (case["state"], case["reason_code"]) == ("rejected", "already_refunded")
    assert reference in messages[-1]["body"]


async def test_partial_refund_and_chargeback_go_to_a_person(build, talk, world, save):
    app = await build()
    first, second, third = world.customer(), world.customer(), world.customer()
    world.refund(world.plant_duplicate(first, "Book Barn", 420)[1], 100)
    world.plant_duplicate(second, "Book Barn", 420)[1].chargeback_open = True
    world.plant_duplicate(third, "Book Barn", 420)
    await save(world)
    for customer, text, reason in (
        (first, "charged twice", "partial_refund"),
        (second, "charged twice", "chargeback_open"),
        (third, "charged twice, I also complained to my bank", "chargeback_mentioned"),
    ):
        _, case, _ = await talk(app, customer, text)
        assert case["state"] == "in_review"
        assert reason in (await pending_review(app, case["id"]))["reasons"]


async def test_asks_once_then_uses_the_answer(build, talk, world, save, paid_out):
    customer = world.customer()
    cabs = world.plant_duplicate(customer, "Zippy Cabs", 260)
    food = world.plant_duplicate(customer, "Fresh Basket", 1150)
    await save(world)
    app = await build()
    _, case, messages = await talk(app, customer, "refund my money")
    assert case["state"] == "awaiting_customer"
    options = messages[-1]["meta"]["options"]
    assert {o["merchant"] for o in options} == {"Zippy Cabs", "Fresh Basket"}
    chosen = next(o for o in options if o["merchant"] == "Zippy Cabs")["transaction_ids"]
    _, case, _ = await talk(app, customer, "The Zippy Cabs one", case["id"], chosen)
    assert case["state"] == "refunded"
    assert await paid_out(cabs) == 26_000 and await paid_out(food) == 0


async def test_still_unclear_after_one_question_goes_to_a_person(build, talk, world, save):
    customer = world.customer()
    world.plant_duplicate(customer, "Zippy Cabs", 260)
    world.plant_duplicate(customer, "Fresh Basket", 1150)
    await save(world)
    app = await build()
    _, case, _ = await talk(app, customer, "refund my money")
    _, case, _ = await talk(app, customer, "just give the refund", case["id"])
    assert case["state"] == "in_review"
    assert (await pending_review(app, case["id"]))["reasons"] == ["still_ambiguous"]


async def test_details_pick_the_right_pair_without_asking(build, talk, world, save, paid_out):
    customer = world.customer()
    cabs = world.plant_duplicate(customer, "Zippy Cabs", 260)
    food = world.plant_duplicate(customer, "Fresh Basket", 1150)
    await save(world)
    _, case, _ = await talk(await build(), customer, "₹1,150 charged twice")
    assert case["state"] == "refunded"
    assert await paid_out(food) == 115_000 and await paid_out(cabs) == 0


async def test_another_customers_payment_id_reveals_nothing(build, talk, world, save, paid_out):
    victim, attacker = world.customer("Victim Person"), world.customer()
    pair = world.plant_duplicate(victim, "Pixel Phones", 1500)
    await save(world)
    app = await build()
    _, case, messages = await talk(app, attacker, f"refund {pair[1].id}, I was charged twice")
    text = " ".join(m["body"] for m in messages if m["author"] == "agent")
    assert case["state"] == "rejected" and case["transaction_ids"] == []
    assert "Pixel" not in text and "1,500" not in text and await paid_out(pair) == 0
    async with app.db.service() as conn:
        log = await many(conn, "SELECT action FROM app.audit_log WHERE entity_id = %s", (case["id"],))
    assert "payment.not_on_account" in {r["action"] for r in log}


async def test_large_refund_waits_and_resumes_after_restart(build, talk, world, save, staff, paid_out):
    meera = world.customer("Meera Iyer")
    pair = world.plant_duplicate(meera, "Pixel Phones", 5000)
    await save(world)
    first = await build()
    _, case, messages = await talk(first, meera, "charged twice for my phone, 5000 rupees")
    review = await pending_review(first, case["id"])
    assert case["state"] == "in_review" and review["reasons"] == ["over_auto_limit"]
    assert await paid_out(pair) == 0
    assert "person" in messages[-1]["body"]

    # A different process, with only the database in common, picks the case up.
    second = await build()
    detail = await second.desk.detail(review["id"])
    assert detail["approve_blocked"] is None and detail["proposal"]["decision"] == "refund"
    reviewer = await staff()
    done = await second.desk.decide(
        review["id"], reviewer, "approve", "Clear duplicate", detail["case"]["version"]
    )
    assert done["state"] == "refunded" and await paid_out(pair) == 500_000
    with pytest.raises(cases.Conflict):
        await second.desk.decide(review["id"], reviewer, "approve", "Again please", done["version"])
    assert await paid_out(pair) == 500_000


async def test_two_reviewers_at_once(build, talk, world, save, staff, paid_out):
    customer = world.customer()
    pair = world.plant_duplicate(customer, "Pixel Phones", 5000)
    await save(world)
    app = await build()
    _, case, _ = await talk(app, customer, "charged twice")
    review = await pending_review(app, case["id"])
    results = await asyncio.gather(
        app.desk.decide(review["id"], await staff(), "approve", "Looks right", case["version"]),
        app.desk.decide(review["id"], await staff(), "reject", "Looks wrong", case["version"]),
        return_exceptions=True,
    )
    assert sum(isinstance(r, cases.Conflict) for r in results) == 1
    winner = next(r for r in results if not isinstance(r, Exception))
    assert await paid_out(pair) == (500_000 if winner["state"] == "refunded" else 0)


async def test_reviewer_cannot_break_the_rules_and_appeal_works(build, talk, world, save, staff, paid_out):
    from api.reviews import NotAllowed

    customer = world.customer()
    pair = world.plant_separate_orders(customer, "Metro Mart", 349)
    await save(world)
    app = await build()
    _, case, _ = await talk(app, customer, "charged twice")
    assert case["state"] == "rejected"
    _, case, _ = await talk(app, customer, "I only placed one order, check again", case["id"])
    review = await pending_review(app, case["id"])
    assert case["state"] == "in_review" and review["reasons"] == ["appeal"]
    reviewer = await staff()
    with pytest.raises(NotAllowed):
        await app.desk.decide(review["id"], reviewer, "approve", "Being kind", case["version"])
    done = await app.desk.decide(review["id"], reviewer, "reject", "Two separate orders", case["version"])
    assert done["state"] == "rejected" and await paid_out(pair) == 0
    events, case, messages = await talk(app, customer, "once more", case["id"])
    assert events[0]["type"] == "notice" and case["state"] == "rejected"
    assert any("Two separate orders" in m["body"] for m in messages)


async def test_reviewer_asks_for_proof(build, talk, world, save, staff):
    customer = world.customer()
    world.plant_app_retry(customer, "Kite Fashion", 899)
    await save(world)
    app = await build()
    _, case, _ = await talk(app, customer, "charged twice")
    review = await pending_review(app, case["id"])
    case = await app.desk.decide(
        review["id"], await staff(), "ask_proof", "Send the order email", case["version"]
    )
    assert case["state"] == "awaiting_customer"
    _, case, _ = await talk(app, customer, "Here it is", case["id"])
    review = await pending_review(app, case["id"])
    assert case["state"] == "in_review" and review["reasons"] == ["proof_received"]
    done = await app.desk.decide(review["id"], await staff(), "approve", "Email matches", case["version"])
    assert done["state"] == "refunded"


async def test_kill_switch_sends_everything_to_review(build, talk, world, save, paid_out):
    customer = world.customer()
    pair = world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build()
    async with app.db.service() as conn:
        await conn.execute("UPDATE app.flags SET enabled = true WHERE key = 'kill_switch'")
    try:
        _, case, _ = await talk(app, customer, "charged twice")
    finally:
        async with app.db.service() as conn:
            await conn.execute("UPDATE app.flags SET enabled = false WHERE key = 'kill_switch'")
    assert (await pending_review(app, case["id"]))["reasons"] == ["kill_switch"]
    assert await paid_out(pair) == 0


async def test_same_payment_in_a_second_case_points_to_the_first(build, talk, world, save):
    customer = world.customer()
    world.plant_duplicate(customer, "Pixel Phones", 5000)
    await save(world)
    app = await build()
    _, first, _ = await talk(app, customer, "charged twice")
    _, second, messages = await talk(app, customer, "charged twice again help")
    assert (second["state"], second["duplicate_of"]) == ("closed", first["id"])
    assert first["id"] in messages[-1]["body"]


async def test_repeated_message_does_no_new_work(build, talk, world, save):
    customer = world.customer()
    world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build()
    _, case, _ = await talk(app, customer, "charged twice", key="same-key-1")
    events, _, messages = await talk(app, customer, "charged twice", case["id"], key="same-key-1")
    assert events[0]["type"] == "notice"
    assert sum(m["author"] == "customer" for m in messages) == 1


async def test_second_message_while_working_is_refused(build, talk, world, save):
    customer = world.customer()
    world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build()
    case = await cases.open_case(app.db, customer)
    async with app.db.service() as conn:
        await conn.execute(
            "UPDATE app.disputes SET active_run_id = 'x', active_run_at = now() WHERE id = %s", (case["id"],)
        )
    with pytest.raises(CaseBusy):
        await talk(app, customer, "charged twice", case["id"])


@pytest.mark.parametrize(
    ("behaviour", "reason"), [("unavailable", "model_unavailable"), ("broken", "model_unavailable")]
)
async def test_model_failure_goes_to_a_person_with_the_payments(
    build, talk, world, save, paid_out, behaviour, reason
):
    customer = world.customer()
    pair = world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build(MockLLM(behaviour))
    _, case, _ = await talk(app, customer, "charged twice")
    assert (await pending_review(app, case["id"]))["reasons"] == [reason]
    assert set(case["transaction_ids"]) == {p.id for p in pair} and await paid_out(pair) == 0


async def test_source_down_and_incomplete_record(build, talk, provider, world, save):
    from mock_paykart.app import Faults

    first, second = world.customer(), world.customer()
    world.plant_duplicate(first, "Chai Point", 500)
    world.plant_duplicate(second, "Chai Point", 500)[1].hidden_fields = ["mrch"]
    await save(world)
    app = await build()
    provider.state.faults = Faults(latency_ms=0, down=True)
    _, case, _ = await talk(app, first, "charged twice")
    assert (await pending_review(app, case["id"]))["reasons"] == ["source_unavailable"]
    provider.state.faults = Faults(latency_ms=0, fail_next_reads=2)  # two failures, then the retry works
    _, case, _ = await talk(app, second, "charged twice")
    assert (await pending_review(app, case["id"]))["reasons"] == ["incomplete_record"]


async def test_unknown_refund_is_never_called_done(build, talk, provider, world, save):
    from mock_paykart.app import Faults

    customer = world.customer()
    world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build()
    provider.state.faults = Faults(latency_ms=0, pay_without_reply_next=1)
    _, case, messages = await talk(app, customer, "charged twice")
    assert case["state"] == "refund_pending" and "being confirmed" in messages[-1]["body"]
    await app.refunds.reconcile()
    async with app.db.customer(customer) as conn:
        case = await cases.get_case(conn, case["id"])
        messages = await cases.messages(conn, case["id"])
    assert case["state"] == "refunded" and "is confirmed" in messages[-1]["body"]


async def test_declined_refund_goes_to_a_person_who_can_retry(
    build, talk, provider, world, save, staff, paid_out
):
    from mock_paykart.app import Faults

    customer = world.customer()
    pair = world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build()
    provider.state.faults = Faults(latency_ms=0, decline_next_refunds=1)
    _, case, _ = await talk(app, customer, "charged twice")
    review = await pending_review(app, case["id"])
    assert case["state"] == "in_review" and review["reasons"] == ["refund_declined"]
    done = await app.desk.decide(review["id"], await staff(), "approve", "Try once more", case["version"])
    assert done["state"] == "refunded" and await paid_out(pair) == 50_000


@pytest.mark.parametrize("crash_in", ["decide", "act", "reply"])
async def test_crash_mid_run_is_recovered_once(build, talk, world, save, paid_out, monkeypatch, crash_in):
    """The process dies after a step did its work but before that was saved. The next process recovers."""
    from api.agent import graph as module

    customer = world.customer()
    pair = world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    original, reached = getattr(module.AgentGraph, crash_in), asyncio.Event()

    async def dies_after_working(self, state):
        await original(self, state)
        reached.set()
        await asyncio.sleep(60)

    with monkeypatch.context() as patch:
        patch.setattr(module.AgentGraph, crash_in, dies_after_working)
        app = await build()
        case = await cases.open_case(app.db, customer)
        await_events = asyncio.create_task(talk(app, customer, "charged twice", case["id"], key="crash-01"))
        await asyncio.wait_for(reached.wait(), 20)
        for task in [*app.runner._tasks, await_events]:
            task.cancel()
        await asyncio.gather(*app.runner._tasks, await_events, return_exceptions=True)
    assert await paid_out(pair) == (0 if crash_in == "decide" else 50_000)
    fresh = await build()
    async with fresh.db.service() as conn:
        row = await must(conn, "SELECT * FROM app.disputes WHERE id = %s", (case["id"],))
        assert row["active_run_id"], "the dead run still holds the case"
        await conn.execute(
            "UPDATE app.disputes SET active_run_at = now() - %s WHERE id = %s",
            (timedelta(minutes=5), case["id"]),
        )
    assert await fresh.runner.recover() >= 1
    await fresh.runner.recover()
    async with fresh.db.customer(customer) as conn:
        row = await cases.get_case(conn, case["id"])
        replies = [m for m in await cases.messages(conn, case["id"]) if m["author"] == "agent"]
    assert row["state"] == "refunded" and len(replies) == 1 and await paid_out(pair) == 50_000


async def test_token_budget_stops_model_calls(build, talk, world, save):
    customer = world.customer()
    world.plant_duplicate(customer, "Zippy Cabs", 260)
    world.plant_duplicate(customer, "Fresh Basket", 1150)
    await save(world)
    app = await build(case_token_budget=10)
    _, case, _ = await talk(app, customer, "refund my money")
    _, case, _ = await talk(app, customer, "the zippy cabs one", case["id"])
    assert (await pending_review(app, case["id"]))["reasons"] == ["token_budget"]


async def test_traces_cover_every_step_and_hold_no_personal_data(build, talk, world, save):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    customer = world.customer()
    world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    exporter = InMemorySpanExporter()
    app = await build(exporter=exporter)
    await talk(app, customer, "charged twice, call me on 9876543210 or a.b@example.com")
    spans = exporter.get_finished_spans()
    assert {s.name for s in spans} >= {
        "dispute",
        "classify",
        "collect",
        "retrieve",
        "decide",
        "verify",
        "act",
        "reply",
    }
    assert len({s.context.trace_id for s in spans}) == 1
    dump = " ".join(str(dict(s.attributes)) for s in spans)
    assert "9876543210" not in dump and "example.com" not in dump and "[phone]" in dump
