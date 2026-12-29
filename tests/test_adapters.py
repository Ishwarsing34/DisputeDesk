"""Edges of the system: PayKart's odd records, the model provider, configuration, jobs and seed data."""

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime

import httpx
import httpx2
import psycopg
import pytest

from api.agent.claude import AnthropicLLM
from api.agent.gemini import GeminiLLM
from api.agent.llm import MockLLM, ModelOutputInvalid, ModelUnavailable, load_prompt, price
from api.agent.schemas import Classification
from api.config import ConfigError, load_settings
from api.db.core import Database, must
from api.paykart import IncompleteRecord, PayKart, SourceUnavailable, parse_payment, sync_payments
from data.seed import demo_world
from mock_paykart.app import Faults

RAW = {
    "txnId": "TXN1", "custId": "CUS-1", "ordRef": "ORD1", "retryOf": None, "mrch": "Chai Point",
    "amt": "500.00", "st": "captured", "ts": "2026-12-01T10:00:00+00:00", "cbk": "N",
    "refundedAmt": "0.00", "refundRef": None,
}  # fmt: skip


# ---- PayKart


def test_both_record_styles_mean_the_same():
    old = RAW | {"mrch": "  CHAI POINT ", "st": "CAP", "ts": "01-12-2026 15:30:00"}
    assert parse_payment(old) == parse_payment(RAW)
    assert parse_payment(RAW | {"amt": "1,15,000.50"}).amount_paise == 11_500_050


@pytest.mark.parametrize(
    "change",
    [{"mrch": None}, {"amt": "-5.00"}, {"amt": "abc"}, {"amt": "1.234"}, {"st": "???"}, {"ts": "soon"},
     {"cbk": None}, {"ordRef": ""}, {"amt": "0.00"}],
)  # fmt: skip
def test_unreadable_records_are_never_guessed(change):
    with pytest.raises(IncompleteRecord):
        parse_payment(RAW | change)


async def test_circuit_breaker_stops_calling(cache):
    calls = []

    def fail(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500)

    client = PayKart("http://x", "k", cache, transport=httpx.MockTransport(fail))
    for _ in range(5):
        with pytest.raises(SourceUnavailable):
            await client.fresh_payment("TXN1")
    made = len(calls)
    with pytest.raises(SourceUnavailable):
        await client.fresh_payment("TXN1")
    assert len(calls) == made == 15
    await client.close()


async def test_mock_paykart_checks_the_key(provider):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=provider), base_url="http://p", headers={"X-Api-Key": "wrong"}
    ) as client:
        assert (await client.get("/v1/payments/TXN1")).status_code == 401


# ---- the Anthropic adapter, against recorded response shapes (no network, no key)


def answer(body: object, stop: str = "end_turn", model: str = "claude-haiku-5-5") -> httpx2.Response:
    text = body if isinstance(body, str) else json.dumps(body)
    return httpx2.Response(
        200,
        json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900,
                      "cache_creation_input_tokens": 0},
        },
    )  # fmt: skip


GOOD = {
    "intent": "duplicate_charge", "language": "en", "amount_rupees": None, "merchant": None,
    "payment_ids": [], "mentions_chargeback": False, "also_other_request": False,
}  # fmt: skip


def model(handler) -> AnthropicLLM:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    llm = AnthropicLLM(
        "test-key", "claude-haiku-5-5", "claude-opus-5-6", "claude-opus-5-5", http_client=client
    )
    llm._client.max_retries = 0
    return llm


def error(status: int) -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "x"}})


async def ask(llm: AnthropicLLM, tier="small"):
    return await llm.structured("classify_v1", {"message": "case text 8841"}, Classification, tier)


async def test_anthropic_request_and_cost():
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        return answer(GOOD)

    parsed, usage = await ask(model(reply))
    body = seen[0]
    assert parsed.intent == "duplicate_charge" and body["model"] == "claude-haiku-5-5"
    assert body["system"][0]["text"] == load_prompt("classify_v1") and "8841" not in body["system"][0]["text"]
    assert (
        body["output_config"]["format"]["type"] == "json_schema" and body["output_config"]["effort"] == "low"
    )
    assert (usage.input_tokens, usage.cached_tokens, usage.output_tokens) == (1000, 900, 20)
    assert usage.cost_usd == pytest.approx((100 * 0.10 + 900 * 0.01 + 20 * 0.50) / 1e6)


@pytest.mark.parametrize("status", [429, 500, 529])
async def test_a_busy_model_falls_back_to_the_other(status):
    used = []

    def reply(request):
        name = json.loads(request.content)["model"]
        used.append(name)
        return error(status) if name == "claude-opus-5-6" else answer(GOOD, model=name)

    _, usage = await ask(model(reply), "large")
    assert used == ["claude-opus-5-6", "claude-opus-5-5"] and usage.model == "claude-opus-5-5"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500])
async def test_provider_errors_become_unavailable(status):
    with pytest.raises(ModelUnavailable):
        await ask(model(lambda request: error(status)))


@pytest.mark.parametrize(
    "bad", [answer("not json"), answer({"intent": "x"}), answer(GOOD, stop="max_tokens"), answer("", stop="refusal")],
    ids=["prose", "wrong shape", "cut off", "refused"],
)  # fmt: skip
async def test_unusable_output_is_reported(bad):
    with pytest.raises(ModelOutputInvalid):
        await ask(model(lambda request: bad))


def test_unknown_model_costs_are_not_invented():
    assert price("some-new-model", 1000, 0, 0, 1000) == 0


# ---- the Gemini adapter, against the documented response shape (no network, no key)


def gemini_answer(body: object, finish: str = "STOP") -> httpx.Response:
    text = body if isinstance(body, str) else json.dumps(body)
    parts = [{"text": "private thoughts", "thought": True}, {"text": text}]
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 400,
                              "candidatesTokenCount": 20, "thoughtsTokenCount": 80},
        },
    )  # fmt: skip


def gemini(handler, **options) -> GeminiLLM:
    names = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash")
    return GeminiLLM("secret-key", *names, transport=httpx.MockTransport(handler), **options)


async def test_gemini_request_and_cost():
    seen = []

    def reply(request):
        seen.append(request)
        return gemini_answer(GOOD)

    parsed, usage = await ask(gemini(reply))
    body = json.loads(seen[0].content)
    assert parsed.intent == "duplicate_charge"
    assert seen[0].url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert seen[0].headers["x-goog-api-key"] == "secret-key" and "secret-key" not in str(seen[0].url)
    assert body["systemInstruction"]["parts"][0]["text"] == load_prompt("classify_v1")
    assert "8841" in body["contents"][0]["parts"][0]["text"]
    assert body["generationConfig"]["responseJsonSchema"]["required"]
    assert (usage.input_tokens, usage.cached_tokens, usage.output_tokens) == (1000, 400, 100)
    assert usage.cost_usd == pytest.approx((1000 * 0.30 + 100 * 2.50) / 1e6)


async def test_gemini_reads_a_receipt_image():
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        return gemini_answer("Chai Point 500")

    text, _ = await gemini(reply).read_image(b"png", "image/png")
    assert text == "Chai Point 500"
    assert seen[0]["contents"][0]["parts"][0]["inlineData"] == {"mimeType": "image/png", "data": "cG5n"}


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr("api.agent.gemini.RETRY_AFTER_S", (0.0, 0.0))


@pytest.mark.parametrize(("status", "tries"), [(503, 3), (429, 1)])
async def test_gemini_retries_an_overload_but_not_a_used_up_quota(no_waiting, status, tries):
    used = []

    def reply(request):
        used.append(request.url.path)
        return httpx.Response(status) if "3.8-flash" in request.url.path else gemini_answer(GOOD)

    await ask(gemini(reply), "large")
    assert len([path for path in used if "3.8-flash" in path]) == tries


async def test_an_evaluation_waits_longer_for_gemini(monkeypatch):
    monkeypatch.setattr("api.agent.gemini.PATIENT_RETRY_AFTER_S", (0.0,) * 4)
    tries = 0

    def reply(request):
        nonlocal tries
        tries += 1
        if tries == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(503) if tries < 5 else gemini_answer(GOOD)

    _, usage = await ask(gemini(reply, patient=True))
    assert usage.model == "gemini-3.5-flash-lite" and tries == 5


async def test_a_short_gemini_overload_does_not_use_the_fallback(no_waiting):
    replies = iter([httpx.Response(503), gemini_answer(GOOD)])
    _, usage = await ask(gemini(lambda request: next(replies)))
    assert usage.model == "gemini-3.5-flash-lite"


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_busy_gemini_falls_back_to_the_other(no_waiting, status):
    def reply(request):
        return httpx.Response(status) if "3.8-flash" in request.url.path else gemini_answer(GOOD)

    _, usage = await ask(gemini(reply), "large")
    assert usage.model == "gemini-3.6-flash"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500])
async def test_gemini_errors_become_unavailable(no_waiting, status):
    with pytest.raises(ModelUnavailable):
        await ask(gemini(lambda request: httpx.Response(status, json={"error": {}})))


async def test_gemini_offline_becomes_unavailable():
    def reply(request):
        raise httpx.ConnectError("no network")

    with pytest.raises(ModelUnavailable):
        await ask(gemini(reply))


@pytest.mark.parametrize(
    "bad",
    [gemini_answer("not json"), gemini_answer({"intent": "x"}), gemini_answer(GOOD, "MAX_TOKENS"),
     gemini_answer(GOOD, "SAFETY"), httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})],
    ids=["prose", "wrong shape", "cut off", "unsafe", "blocked"],
)  # fmt: skip
async def test_unusable_gemini_output_is_reported(bad):
    with pytest.raises(ModelOutputInvalid):
        await ask(gemini(lambda request: bad))


async def test_gemini_never_goes_over_its_limit_and_never_waits_below_it():
    sent = []

    def reply(request):
        sent.append(time.monotonic())
        return gemini_answer(GOOD)

    llm = gemini(reply, requests_per_minute=3, window_s=0.5)
    started = time.monotonic()
    for _ in range(3):  # one customer's three calls, one after another
        await ask(llm)
    assert time.monotonic() - started < 0.4
    await asyncio.gather(*(ask(llm) for _ in range(5)))  # then a rush
    assert len(sent) == 8
    # Any four calls in a row span a whole window, wherever that window starts.
    assert all(later - first >= 0.45 for first, later in zip(sent, sent[3:], strict=False))


def slow_then(*answers):
    """Each request in turn waits the given time, then gives its answer or raises it."""
    calls = []

    async def reply(request):
        delay, answer = answers[len(calls)]
        calls.append(delay)
        await asyncio.sleep(delay)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return reply, calls


async def test_a_slow_gemini_call_gets_a_backup():
    reply, calls = slow_then((5, gemini_answer(GOOD)), (0, gemini_answer(GOOD)))
    started = time.monotonic()
    await ask(gemini(reply, backup_after_s=0.1))
    assert len(calls) == 2 and time.monotonic() - started < 2


async def test_a_fast_gemini_call_gets_none():
    reply, calls = slow_then((0, gemini_answer(GOOD)))
    await ask(gemini(reply, backup_after_s=0.5))
    assert len(calls) == 1


@pytest.mark.parametrize("failure", [httpx.Response(429), httpx.Response(503), httpx.ConnectError("down")])
async def test_a_failed_backup_does_not_spoil_the_first_answer(failure):
    reply, calls = slow_then((0.4, gemini_answer(GOOD)), (0, failure))
    await ask(gemini(reply, backup_after_s=0.1))
    assert len(calls) == 2


async def test_a_backup_can_rescue_a_first_call_that_fails():
    reply, calls = slow_then((0.2, httpx.ConnectError("down")), (0.3, gemini_answer(GOOD)))
    await ask(gemini(reply, backup_after_s=0.1))
    assert len(calls) == 2


async def test_no_backup_when_the_limit_is_used_up_or_nobody_is_waiting():
    for options in ({"requests_per_minute": 1}, {"patient": True}):
        reply, calls = slow_then((0.3, gemini_answer(GOOD)))
        await ask(gemini(reply, backup_after_s=0.1, **options))
        assert len(calls) == 1


async def test_the_small_gemini_model_can_have_its_own_limit():
    llm = gemini(lambda request: gemini_answer(GOOD), requests_per_minute=1, small_requests_per_minute=600)
    await asyncio.wait_for(asyncio.gather(*(ask(llm) for _ in range(3))), timeout=5)


def test_each_provider_has_its_own_models():
    chosen = load_settings(**BASE | {"llm_provider": "gemini", "gemini_api_key": "k"})
    assert chosen.llm_large_model == "gemini-3.5-flash-lite" and price(chosen.llm_large_model, 1, 0, 0, 1) > 0
    chosen = load_settings(**BASE | {"llm_provider": "anthropic", "anthropic_api_key": "k"})
    assert chosen.llm_large_model == "claude-opus-5-6"


async def test_mock_does_not_pretend_to_read_images():
    assert (await MockLLM().read_image(b"x", "image/png"))[0] == ""


# ---- configuration

BASE = {
    "_env_file": None, "database_url": "postgresql://x", "redis_url": "redis://x", "paykart_api_key": "k",
}  # fmt: skip


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"llm_provider": "anthropic"}, "ANTHROPIC_API_KEY is required"),
        ({"llm_provider": "gemini"}, "GEMINI_API_KEY is required"),
        (
            {"llm_provider": "gemini", "gemini_api_key": "k", "llm_large_model": "claude-opus-5-6"},
            "not a gemini",
        ),
        ({"embedding_provider": "voyage"}, "VOYAGE_API_KEY is required"),
        ({"langfuse_project_id": "p"}, "LANGFUSE_SECRET_KEY"),
        ({"app_env": "production", "web_origin": "https://x"}, "LLM_PROVIDER=mock is not allowed"),
        ({"app_env": "production", "llm_provider": "anthropic", "anthropic_api_key": "k"}, "must be https"),
        ({"agent_max_steps": 0}, "AGENT_MAX_STEPS"),
        ({"database_url": None}, "DATABASE_URL"),
    ],
)
def test_bad_configuration_says_what_to_fix(monkeypatch, extra, message):
    for name in ("ANTHROPIC_API_KEY", "VOYAGE_API_KEY", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match=message):
        load_settings(**BASE | extra)


def test_missing_settings_are_listed_and_secrets_hidden(monkeypatch):
    for name in ("DATABASE_URL", "REDIS_URL", "PAYKART_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError) as caught:
        load_settings(_env_file=None)
    assert all(n in str(caught.value) for n in ("DATABASE_URL", "REDIS_URL", "PAYKART_API_KEY"))
    assert "hunter2" not in repr(load_settings(**BASE | {"anthropic_api_key": "hunter2"}))


# ---- background jobs


async def test_jobs(build, talk, provider, world, save):
    from api import worker

    customer = world.customer()
    world.plant_duplicate(customer, "Chai Point", 500)
    await save(world)
    app = await build()
    provider.state.faults = Faults(latency_ms=0, pay_without_reply_next=1)
    _, case, _ = await talk(app, customer, "charged twice")
    assert case["state"] == "refund_pending"
    ctx = {"services": app}
    async with app.db.service() as conn:
        await conn.execute(
            "UPDATE app.refunds SET requested_at = now() - interval '1 hour' WHERE dispute_id = %s",
            (case["id"],),
        )
    assert any("unconfirmed" in a for a in await worker.check_alerts(ctx))
    assert await worker.reconcile_refunds(ctx) == 1 and await worker.reconcile_refunds(ctx) == 0
    assert not any("unconfirmed" in a for a in await worker.check_alerts(ctx))
    assert isinstance(await worker.recover_cases(ctx), int)


# ---- seed data


def test_demo_world_is_repeatable_and_the_promised_size():
    day = datetime(2026, 12, 20, tzinfo=UTC)
    first, second = demo_world(day), demo_world(day)
    assert first.payments == second.payments and first.customers == second.customers
    assert len(first.customers) == 200 and len(first.payments) == 5000
    assert len({p.id for p in first.payments}) == 5000


async def test_a_database_restart_does_not_fail_the_next_request(urls):
    """Every idle connection is cut, as a restart would. Nobody should notice."""
    database = Database(urls["app"], max_size=2)
    await database.open()
    try:
        async with database.service() as conn:
            pid = (await must(conn, "SELECT pg_backend_pid() AS pid"))["pid"]
        with psycopg.connect(urls["owner"], autocommit=True) as owner:
            owner.execute("SELECT pg_terminate_backend(%s)", (pid,))
        await asyncio.sleep(0.2)
        async with database.service() as conn:
            assert (await must(conn, "SELECT 1 AS alive"))["alive"] == 1
    finally:
        await database.close()


def test_logs_survive_a_windows_console():
    code = (
        "import logging; from api.observability import setup_logging; setup_logging('INFO');"
        "logging.getLogger('x').info('1.35s \u2190 job \u25cf \u20b9500')"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, env=os.environ | {"PYTHONIOENCODING": "cp1252"}
    )
    assert done.stderr == b""
    assert "\u20b9500" in done.stdout.decode("utf-8")


async def test_two_chats_can_load_the_same_new_payments_at_once(db):
    """Found by the attack evaluation: one of the two failed on the second unique index."""
    for attempt in range(15):
        customer = f"CUS-RACE{attempt}-{uuid.uuid4().hex[:6]}"
        async with db.service() as conn:
            await conn.execute(
                "INSERT INTO app.customers (id, name, phone_masked) VALUES (%s, 'Race', '9')", (customer,)
            )
        raw = [RAW | {"txnId": f"{customer}-{i}", "custId": customer} for i in range(20)]
        payments = [parse_payment(r) for r in raw]

        async def load(order):
            async with db.service() as conn:
                await sync_payments(conn, order)

        # Different orders on purpose: this must not deadlock either.
        await asyncio.gather(*(load(payments if i % 2 else payments[::-1]) for i in range(6)))
