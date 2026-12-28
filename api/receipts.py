"""Store an uploaded receipt. Its text is evidence for a person or the model, never an instruction."""

import asyncio
import hashlib
from typing import Any

from api.agent.llm import LLM, ModelOutputInvalid, ModelUnavailable, Usage
from api.db.core import Conn, Database, Row, must
from api.guards.files import read_receipt, safe_text
from api.ids import new_id


async def store_receipt(
    db: Database, llm: LLM, agent_version: str, case: Row, filename: str | None, content: bytes
) -> Row:
    """Raises FileRejected when the file is not an acceptable receipt."""
    receipt = await asyncio.to_thread(read_receipt, content)
    text, usage = receipt.text, None
    if not text and receipt.media_type != "application/pdf":
        try:
            raw, usage = await llm.read_image(content, receipt.media_type)
            text = safe_text(raw)
        except (ModelUnavailable, ModelOutputInvalid):
            text = ""  # unreadable: kept for the reviewer, never used as evidence
    async with db.service() as conn:
        if usage and usage.input_tokens:
            await _record_usage(conn, case, llm.provider, agent_version, usage)
        return await must(
            conn,
            "INSERT INTO app.dispute_files (id, dispute_id, customer_id, filename, media_type, size_bytes, "
            "sha256, content, status, extracted_text) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (dispute_id, sha256) DO UPDATE SET filename = excluded.filename "
            "RETURNING id, filename, size_bytes, status, created_at",
            (new_id("FIL"), case["id"], case["customer_id"], _safe_name(filename), receipt.media_type,
             len(content), hashlib.sha256(content).hexdigest(), content,
             "readable" if text else "unreadable", text),
        )  # fmt: skip


async def _record_usage(conn: Conn, case: dict[str, Any], provider: str, version: str, usage: Usage) -> None:
    """Reading an image costs tokens, so it counts towards the same budgets as a run."""
    await conn.execute(
        "INSERT INTO app.agent_runs (id, dispute_id, customer_id, agent_version, prompt_version, provider, "
        "model, status, input_tokens, cached_tokens, output_tokens, cost_usd, finished_at) "
        "VALUES (%s, %s, %s, %s, 'read-image', %s, %s, 'completed', %s, %s, %s, %s, now())",
        (new_id("RUN"), case["id"], case["customer_id"], version, provider, usage.model,
         usage.input_tokens, usage.cached_tokens, usage.output_tokens, usage.cost_usd),
    )  # fmt: skip


def _safe_name(name: str | None) -> str:
    kept = "".join(c for c in (name or "receipt") if c.isalnum() or c in " ._-()").strip(" .")
    return kept[-80:] or "receipt"
