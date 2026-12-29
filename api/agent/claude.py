"""Claude behind the common model interface. Loading its SDK is slow, so import this only when it is used."""

import base64
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import anthropic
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


class AnthropicLLM:
    provider = "anthropic"

    def __init__(
        self,
        api_key: str,
        small: str,
        large: str,
        fallback: str | None,
        *,
        http_client: Any = None,  # an httpx2 client; this SDK no longer uses httpx
    ) -> None:
        self.small, self.large, self._fallback = small, large, fallback
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, timeout=30, max_retries=2, http_client=http_client
        )

    async def structured(
        self, prompt: str, payload: dict[str, Any], schema: type[T], tier: Tier
    ) -> tuple[T, Usage]:
        async def call(model: str) -> Any:
            return await self._client.messages.parse(
                model=model,
                max_tokens=4000,
                # The fixed prompt comes first and is cached; the case data comes after it.
                system=[
                    {"type": "text", "text": load_prompt(prompt), "cache_control": {"type": "ephemeral"}}
                ],
                messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                output_config={"effort": "low" if tier == "small" else "medium"},
                output_format=schema,
            )

        response, usage = await self._with_fallback(call, tier)
        parsed = getattr(response, "parsed_output", None)
        if response.stop_reason != "end_turn" or not isinstance(parsed, schema):
            raise ModelOutputInvalid(f"stop reason {response.stop_reason}")
        return parsed, usage

    async def read_image(self, content: bytes, media_type: str) -> tuple[str, Usage]:
        data = base64.standard_b64encode(content).decode()
        source = {"type": "base64", "media_type": media_type, "data": data}
        content_blocks = [{"type": "image", "source": source}, {"type": "text", "text": "Copy the text."}]

        async def call(model: str) -> Any:
            messages: Any = [{"role": "user", "content": content_blocks}]
            return await self._client.messages.create(
                model=model,
                max_tokens=2000,
                system=READ_RECEIPT,
                output_config={"effort": "low"},
                messages=messages,
            )

        response, usage = await self._with_fallback(call, "small")
        if response.stop_reason != "end_turn":
            raise ModelOutputInvalid(f"stop reason {response.stop_reason}")
        return "".join(b.text for b in response.content if b.type == "text"), usage

    async def _with_fallback(self, call: Callable[[str], Awaitable[Any]], tier: Tier) -> tuple[Any, Usage]:
        first = self.small if tier == "small" else self.large
        models = [first] + ([self._fallback] if self._fallback and self._fallback != first else [])
        for model in models:
            try:
                response = await call(model)
            except (ValidationError, json.JSONDecodeError) as exc:
                raise ModelOutputInvalid("output did not match the schema") from exc
            except anthropic.AuthenticationError as exc:
                log.error("the model provider rejected the API key")
                raise ModelUnavailable("authentication") from exc
            except (anthropic.RateLimitError, anthropic.InternalServerError) as exc:
                log.warning("model busy", extra={"model": model, "error": type(exc).__name__})
            except anthropic.APIStatusError as exc:
                log.error("model request refused", extra={"model": model, "status": exc.status_code})
                raise ModelUnavailable(str(exc.status_code)) from exc
            except anthropic.APIConnectionError as exc:
                log.warning("model unreachable", extra={"model": model, "error": type(exc).__name__})
            else:
                return response, self._usage(model, response.usage)
        raise ModelUnavailable("all models failed")

    @staticmethod
    def _usage(model: str, usage: Any) -> Usage:
        fresh = usage.input_tokens
        written = usage.cache_creation_input_tokens or 0
        cached = usage.cache_read_input_tokens or 0
        return Usage(
            model=model,
            input_tokens=fresh + written + cached,
            cached_tokens=cached,
            output_tokens=usage.output_tokens,
            cost_usd=price(model, fresh, written, cached, usage.output_tokens),
        )
