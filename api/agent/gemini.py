"""Google Gemini behind the same interface as Claude. Plain HTTP: one endpoint, no extra SDK."""

import asyncio
import base64
import json
import logging
import time
from collections import deque
from typing import Any

import httpx
from pydantic import ValidationError

from api.agent.llm import (
    READ_RECEIPT,
    ModelOutputInvalid,
    ModelUnavailable,
    T,
    Tier,
    Usage,
    load_prompt,
    price,
)

log = logging.getLogger(__name__)
URL = "https://generativelanguage.googleapis.com"
# Thinking counts towards this limit, so it is far above the size of any answer.
MAX_OUTPUT_TOKENS = 8000
# "High demand" errors usually pass in seconds, and the fallback has a small daily quota on the free tier.
RETRY_AFTER_S = (1.0, 3.0)
# For evaluations, where nobody is waiting and one unanswered call spoils the run.
PATIENT_RETRY_AFTER_S = (5.0, 15.0, 30.0, 60.0)
# Google answers the same small request in 0.6 s or in 13 s. When it is slow, ask again and take the first answer.
BACKUP_AFTER_S = 2.5
# A little over a minute: requests do not all take equally long to reach Google.
WINDOW_S = 62.0


class GeminiLLM:
    provider = "gemini"

    def __init__(
        self,
        api_key: str,
        small: str,
        large: str,
        fallback: str | None,
        *,
        requests_per_minute: int | None = None,
        small_requests_per_minute: int | None = None,
        patient: bool = False,
        window_s: float = WINDOW_S,
        backup_after_s: float = BACKUP_AFTER_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.small, self.large, self._fallback = small, large, fallback
        self._limit = requests_per_minute
        self._small_limit = small_requests_per_minute or requests_per_minute
        self._window_s = window_s
        self._patient = patient
        self._backup_after_s = backup_after_s
        self._turns: dict[str, deque[float]] = {}  # Google counts each model separately
        # The key goes in a header: in the address it would end up in logs.
        self._client = httpx.AsyncClient(
            base_url=URL, headers={"x-goog-api-key": api_key}, timeout=30, transport=transport
        )

    async def structured(
        self, prompt: str, payload: dict[str, Any], schema: type[T], tier: Tier
    ) -> tuple[T, Usage]:
        text, usage = await self._ask(
            tier,
            load_prompt(prompt),
            [{"text": json.dumps(payload, ensure_ascii=False)}],
            {"responseMimeType": "application/json", "responseJsonSchema": schema.model_json_schema()},
        )
        try:
            return schema.model_validate_json(text), usage
        except ValidationError as exc:
            raise ModelOutputInvalid("output did not match the schema") from exc

    async def read_image(self, content: bytes, media_type: str) -> tuple[str, Usage]:
        data = base64.standard_b64encode(content).decode()
        parts: list[dict[str, Any]] = [
            {"inlineData": {"mimeType": media_type, "data": data}},
            {"text": "Copy the text."},
        ]
        return await self._ask("small", READ_RECEIPT, parts, {})

    async def _ask(
        self, tier: Tier, system: str, parts: list[dict[str, Any]], output: dict[str, Any]
    ) -> tuple[str, Usage]:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": output
            | {
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
                "thinkingConfig": {"thinkingLevel": "LOW" if tier == "small" else "MEDIUM"},
            },
        }
        first = self.small if tier == "small" else self.large
        models = [first] + ([self._fallback] if self._fallback and self._fallback != first else [])
        for model in models:
            try:
                response = await self._send(model, body)
            except httpx.TransportError as exc:
                log.warning("%s unreachable (%s)", model, type(exc).__name__)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                log.warning("%s busy (%s)", model, response.status_code)
                continue
            if response.status_code != 200:
                if response.status_code in (401, 403) or "API_KEY_INVALID" in response.text:
                    log.error("the model provider rejected the API key")
                    raise ModelUnavailable("authentication")
                log.error("model request refused", extra={"model": model, "status": response.status_code})
                raise ModelUnavailable(str(response.status_code))
            return self._read(model, response)
        raise ModelUnavailable("all models failed")

    async def _send(self, model: str, body: dict[str, Any]) -> httpx.Response:
        url = f"/v1beta/models/{model}:generateContent"
        for wait in PATIENT_RETRY_AFTER_S if self._patient else RETRY_AFTER_S:
            await self._wait_for_turn(model)
            try:
                response = await self._post(model, url, body)
                if response.status_code < 500:  # a used-up quota (429) does not come back in seconds
                    return response
            except httpx.TransportError:
                if not self._patient:  # a customer has already waited for the timeout
                    raise
            await asyncio.sleep(wait)
        await self._wait_for_turn(model)
        return await self._post(model, url, body)

    async def _post(self, model: str, url: str, body: dict[str, Any]) -> httpx.Response:
        """One request, plus a second one if the first is slow. A model call has no side effects, so this is safe.

        The request that loses is dropped, and its tokens are missing from our cost figures.
        """
        first = asyncio.create_task(self._client.post(url, json=body))
        tasks = {first}
        try:
            done, _ = await asyncio.wait(tasks, timeout=None if self._patient else self._backup_after_s)
            if not done and self._has_free_turn(model):
                await self._wait_for_turn(model)
                tasks.add(asyncio.create_task(self._client.post(url, json=body)))
            pending = tasks - done
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.exception() is None and task.result().status_code == 200:
                        return task.result()
            return first.result()  # both failed: report the first failure
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _read(model: str, response: httpx.Response) -> tuple[str, Usage]:
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelOutputInvalid("the provider's answer was not JSON") from exc
        candidates = data.get("candidates") or []
        if not candidates:
            raise ModelOutputInvalid(f"blocked: {data.get('promptFeedback', {}).get('blockReason')}")
        if candidates[0].get("finishReason") != "STOP":
            raise ModelOutputInvalid(f"finish reason {candidates[0].get('finishReason')}")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        used = data.get("usageMetadata", {})
        read = used.get("promptTokenCount", 0)
        cached = used.get("cachedContentTokenCount", 0)
        written = used.get("candidatesTokenCount", 0) + used.get("thoughtsTokenCount", 0)
        return text, Usage(model, read, cached, written, price(model, read - cached, 0, cached, written))

    def _has_free_turn(self, model: str) -> bool:
        limit = self._small_limit if model == self.small else self._limit
        turns = self._turns.get(model, deque())
        return not limit or len(turns) < limit or turns[0] + self._window_s <= time.monotonic()

    async def _wait_for_turn(self, model: str) -> None:
        """Stay under a per-minute limit, when one is set, without slowing anyone down before it is reached.

        One answer needs up to three calls, so they may follow each other at once. Only a call that would
        be one too many within the window waits, until the oldest one leaves it.
        """
        limit = self._small_limit if model == self.small else self._limit
        if not limit:
            return
        turns = self._turns.setdefault(model, deque(maxlen=limit))
        now = time.monotonic()
        turn = max(now, turns[0] + self._window_s) if len(turns) == limit else now
        turns.append(turn)  # taken before waiting, so that calls made meanwhile queue behind this one
        await asyncio.sleep(turn - now)
