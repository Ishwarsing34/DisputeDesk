"""Structured logs and traces. Neither may ever carry unmasked personal data or secrets."""

import io
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Span, Status, StatusCode

from api.audit import correlation_id
from api.config import Settings
from api.guards.pii import mask

_STANDARD = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": mask(record.getMessage()),
        }
        if correlation := correlation_id.get():
            entry["correlation_id"] = correlation
        for key, value in record.__dict__.items():
            if key not in _STANDARD:
                entry[key] = mask(value) if isinstance(value, str) else value
        if record.exc_info:
            entry["error"] = mask(self.formatException(record.exc_info))
        return json.dumps(entry, default=str, ensure_ascii=False)


def setup_logging(level: str) -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows would fail on the rupee sign and arrows
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    for noisy in ("httpx", "httpcore", "alembic", "uvicorn.access", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class Tracing:
    """OpenTelemetry spans, exported to Langfuse when it is configured.

    Export runs in the background and drops spans on failure, so an outage at Langfuse does not
    slow or break a case. The audit log in Postgres is the permanent record.
    """

    def __init__(self, settings: Settings, exporter: SpanExporter | None = None) -> None:
        self._provider = TracerProvider(resource=Resource.create({"service.name": "disputedesk-api"}))
        if exporter is not None:
            self._provider.add_span_processor(SimpleSpanProcessor(exporter))
        elif settings.tracing_enabled and settings.langfuse_secret_key:
            self._provider.add_span_processor(
                BatchSpanProcessor(
                    OTLPSpanExporter(
                        endpoint=f"{settings.langfuse_host.rstrip('/')}/api/public/otel/v1/traces",
                        headers={
                            "Authorization": f"Bearer {settings.langfuse_secret_key.get_secret_value()}",
                            "langfuse-project-id": settings.langfuse_project_id or "",
                            "x-langfuse-ingestion-version": "4",
                        },
                        timeout=5,
                    )
                )
            )
        self._tracer = self._provider.get_tracer("disputedesk")

    def shutdown(self) -> None:
        self._provider.shutdown()

    @contextmanager
    def span(self, name: str, kind: str = "span", **attributes: Any) -> Iterator[Span]:
        with self._tracer.start_as_current_span(name) as span:
            span.set_attribute("langfuse.observation.type", kind)
            annotate(span, **attributes)
            try:
                yield span
            except Exception as exc:
                span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                raise


def annotate(span: Span, **attributes: Any) -> None:
    """Set attributes, turning `langfuse__x__y` into `langfuse.x.y`, with personal data masked."""
    for key, value in attributes.items():
        if value is None:
            continue
        if not isinstance(value, (str, bool, int, float)):
            value = json.dumps(value, default=str, ensure_ascii=False)
        span.set_attribute(key.replace("__", "."), mask(value) if isinstance(value, str) else value)


def trace_id(span: Span) -> str:
    return trace.format_trace_id(span.get_span_context().trace_id)
