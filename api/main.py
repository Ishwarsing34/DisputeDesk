"""The HTTP application."""

import logging
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg import OperationalError
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException

from api.audit import correlation_id
from api.cases import Conflict, NotFound
from api.config import Settings, get_settings
from api.container import Container
from api.observability import setup_logging
from api.routes import admin, auth, disputes, review

log = logging.getLogger(__name__)
MAX_BODY = 3 * 1024 * 1024


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "reference": correlation_id.get()}}, status)


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or (container.settings if container else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(settings.log_level)
        app.state.container = container or await Container.create(settings)
        log.info(
            "api ready",
            extra={"llm": app.state.container.llm.provider, "agent_version": settings.agent_version},
        )
        yield
        if container is None:
            await app.state.container.close()

    docs = None if settings.is_production else "/docs"
    app = FastAPI(title="DisputeDesk API", lifespan=lifespan, docs_url=docs, redoc_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        given = request.headers.get("x-request-id", "")
        token = correlation_id.set(given if re.fullmatch(r"[\w-]{8,64}", given) else secrets.token_hex(8))
        try:
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                # Cookies are SameSite=Lax; this also stops other sites and subdomains.
                origin = request.headers.get("origin")
                if origin is not None and origin != settings.web_origin:
                    return _error(403, "This request came from another site.")
                if int(request.headers.get("content-length") or 0) > MAX_BODY:
                    return _error(413, "That request is too large.")
            response = await call_next(request)
            response.headers["X-Request-Id"] = correlation_id.get() or ""
            response.headers["X-Content-Type-Options"] = "nosniff"
            if "cache-control" not in response.headers:
                response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            correlation_id.reset(token)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return _error(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        return _error(422, f"{first['loc'][-1]}: {first['msg']}")

    @app.exception_handler(NotFound)
    async def not_found(_: Request, __: NotFound) -> JSONResponse:
        return _error(404, "We could not find that case.")

    @app.exception_handler(Conflict)
    async def conflict(_: Request, exc: Conflict) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(OperationalError)
    @app.exception_handler(PoolTimeout)
    async def database_down(_: Request, exc: Exception) -> JSONResponse:
        log.error("database unavailable", extra={"error": type(exc).__name__})
        return _error(503, "DisputeDesk is not available right now. No decision was made. Try again soon.")

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", exc_info=exc)
        return _error(500, "Something went wrong on our side. Try again.")

    @app.get("/health/live", tags=["operations"])
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["operations"])
    async def ready(request: Request) -> JSONResponse:
        services: Container = request.app.state.container
        try:
            database = await services.db.ping()
        except (OperationalError, PoolTimeout):
            database = False
        # Redis is optional: without it the app is slower and refunds go to review.
        return JSONResponse(
            {"database": database, "redis": await services.cache.ping()}, 200 if database else 503
        )

    for module in (auth, disputes, review, admin):
        app.include_router(module.router)
    return app
