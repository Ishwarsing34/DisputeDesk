"""Builds the application's services once, in one place."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from opentelemetry.sdk.trace.export import SpanExporter
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from api.agent.gemini import GeminiLLM
from api.agent.graph import AgentGraph, Services
from api.agent.llm import LLM, MockLLM
from api.agent.runner import AgentRunner, RunLimits
from api.agent.versions import VERSIONS
from api.cache import Cache
from api.config import Settings
from api.db.core import Database
from api.observability import Tracing
from api.paykart import PayKart
from api.rag.embeddings import Embedder, LocalEmbedder, VoyageEmbedder
from api.rag.search import PolicySearch
from api.refunds.rules import Limits
from api.refunds.service import RefundService
from api.reviews import ReviewDesk

Clock = Callable[[], datetime]


def build_llm(settings: Settings, *, patient: bool = False) -> LLM:
    if settings.llm_provider == "anthropic" and settings.anthropic_api_key:
        from api.agent.claude import AnthropicLLM  # slow to load

        return AnthropicLLM(
            settings.anthropic_api_key.get_secret_value(),
            settings.llm_small_model,
            settings.llm_large_model,
            settings.llm_fallback_model,
        )
    if settings.llm_provider == "gemini" and settings.gemini_api_key:
        return GeminiLLM(
            settings.gemini_api_key.get_secret_value(),
            settings.llm_small_model,
            settings.llm_large_model,
            settings.llm_fallback_model,
            requests_per_minute=settings.llm_requests_per_minute,
            small_requests_per_minute=settings.llm_small_requests_per_minute,
            patient=patient,
        )
    return MockLLM()


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "voyage" and settings.voyage_api_key:
        return VoyageEmbedder(settings.voyage_api_key.get_secret_value())
    return LocalEmbedder()


@dataclass
class Container:
    settings: Settings
    db: Database
    cache: Cache
    paykart: PayKart
    llm: LLM
    embedder: Embedder
    search: PolicySearch
    refunds: RefundService
    runner: AgentRunner
    desk: ReviewDesk
    tracing: Tracing
    clock: Clock
    _checkpoints: AsyncConnectionPool

    @classmethod
    async def create(
        cls,
        settings: Settings,
        *,
        llm: LLM | None = None,
        clock: Clock = lambda: datetime.now(UTC),
        paykart_transport: httpx.AsyncBaseTransport | None = None,
        span_exporter: SpanExporter | None = None,
    ) -> "Container":
        db = Database(settings.database_url.get_secret_value(), max_size=settings.database_pool_size)
        await db.open()
        checkpoints: AsyncConnectionPool = AsyncConnectionPool(
            settings.database_url.get_secret_value(),
            min_size=1,
            max_size=max(2, settings.database_pool_size // 2),
            open=False,
            check=AsyncConnectionPool.check_connection,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "options": "-c search_path=agent_state",
            },
        )
        await checkpoints.open(wait=True, timeout=15)
        cache = Cache(settings.redis_url.get_secret_value())
        paykart = PayKart(
            settings.paykart_base_url,
            settings.paykart_api_key.get_secret_value(),
            cache,
            timeout_s=settings.paykart_timeout_s,
            transport=paykart_transport,
        )
        embedder = build_embedder(settings)
        search = PolicySearch(db, cache, embedder)
        limits = Limits(settings.auto_refund_limit_paise, settings.auto_refund_max_per_30_days)
        refunds = RefundService(db, cache, paykart, limits, clock)
        tracing = Tracing(settings, span_exporter)
        model = llm or build_llm(settings)
        services = Services(
            db, paykart, search, model, refunds, tracing, VERSIONS[settings.agent_version], clock
        )
        # State is plain JSON types, so refuse to deserialise anything else from the database.
        saver = AsyncPostgresSaver(checkpoints, serde=JsonPlusSerializer(allowed_msgpack_modules=None))  # type: ignore[arg-type]
        runner = AgentRunner(
            services,
            AgentGraph(services).compile(saver),
            RunLimits(
                settings.agent_max_steps, settings.case_token_budget, settings.customer_daily_token_budget
            ),
            settings.agent_version,
            clock,
        )
        desk = ReviewDesk(db, paykart, runner, clock)
        return cls(
            settings,
            db,
            cache,
            paykart,
            model,
            embedder,
            search,
            refunds,
            runner,
            desk,
            tracing,
            clock,
            checkpoints,
        )

    async def close(self) -> None:
        await self.runner.drain()
        await self.paykart.close()
        await self.cache.close()
        await self._checkpoints.close()
        await self.db.close()
        self.tracing.shutdown()
