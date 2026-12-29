"""Real providers. Skipped unless the keys are set: uv run pytest -m live

These cost a few cents. They prove that the credentials, model names and request shapes work.
"""

import os

import pytest

from api.agent.llm import LLM
from api.agent.schemas import Classification, Proposal
from api.config import ConfigError, load_settings
from api.container import build_llm
from api.rag.embeddings import DIMENSIONS, VoyageEmbedder

pytestmark = pytest.mark.live


def _setting(name: str) -> str | None:
    """From the environment or .env, like the application itself."""
    try:
        settings = load_settings(llm_provider="mock", embedding_provider="local")
    except ConfigError:
        return os.environ.get(name.upper())
    value = getattr(settings, name)
    return value.get_secret_value() if value else None


@pytest.fixture(params=["anthropic", "gemini"])
def llm(request) -> LLM:
    name = request.param
    if not (key := _setting(f"{name}_api_key")):
        pytest.skip(f"BLOCKED: {name.upper()}_API_KEY is not set")
    return build_llm(load_settings(**{"llm_provider": name, f"{name}_api_key": key}))


async def test_small_model_reads_hinglish(llm):
    result, usage = await llm.structured(
        "classify_v1", {"message": "Chai Point me 500 rupaye do baar kat gaye"}, Classification, "small"
    )
    assert (result.intent, result.language) == ("duplicate_charge", "hinglish") and usage.cost_usd > 0


async def test_large_model_proposes_with_a_real_clause(llm):
    payment = {"order_id": "O1", "original_order_id": "O1", "merchant": "Chai Point", "amount": "₹500",
               "status": "captured", "refunded": "no", "chargeback_open": False}  # fmt: skip
    payload = {
        "payments": [
            payment | {"transaction_id": "TXN1", "paid_at": "2026-12-01 10:00:00 IST"},
            payment | {"transaction_id": "TXN2", "paid_at": "2026-12-01 10:00:20 IST"},
        ],
        "days_since_last_payment": 2,
        "clauses": [{"clause_id": "3.1", "text": "PayKart keeps the first payment and refunds the later one."}],
        "customer_message": "charged twice", "receipt_text": "",
    }  # fmt: skip
    result, _ = await llm.structured("decide_v2", payload, Proposal, "large")
    assert result.decision == "refund" and result.clause_ids == ["3.1"]


async def test_voyage_embeds_and_ranks():
    if not (key := _setting("voyage_api_key")):
        pytest.skip("BLOCKED: VOYAGE_API_KEY is not set")
    voyage = VoyageEmbedder(key)
    assert len((await voyage.embed(["duplicate charge"]))[0]) == DIMENSIONS
    scores = await voyage.rerank(
        "charged twice", ["Duplicate charges are refunded.", "Our office is in Pune."]
    )
    assert scores[0] > scores[1]
