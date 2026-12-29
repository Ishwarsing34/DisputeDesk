"""Background jobs (ARQ): settle unclear refunds, recover stalled cases, watch for trouble."""

import logging
from typing import Any

from arq import cron
from arq.connections import RedisSettings

from api import alerts, visitors
from api.config import get_settings
from api.container import Container
from api.observability import setup_logging

log = logging.getLogger(__name__)


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    ctx["services"] = await Container.create(settings)
    log.info("worker ready")


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["services"].close()


async def reconcile_refunds(ctx: dict[str, Any]) -> int:
    settled = await ctx["services"].refunds.reconcile()
    for refund in settled:
        log.info("refund settled", extra={"refund": refund["id"], "state": refund["state"]})
    return len(settled)


async def recover_cases(ctx: dict[str, Any]) -> int:
    recovered: int = await ctx["services"].runner.recover()
    return recovered


async def delete_old_visitors(ctx: dict[str, Any]) -> int:
    count = await visitors.delete_old(ctx["services"].db)
    if count:
        log.info("old visitor demos deleted", extra={"count": count})
    return count


async def check_alerts(ctx: dict[str, Any]) -> list[str]:
    services: Container = ctx["services"]
    found = await alerts.status(services.db, services.settings.daily_spend_alert_usd)
    messages: list[str] = found["alerts"]
    for message in messages:
        log.error("alert", extra={"alert": message})
    return messages


def worker_settings() -> dict[str, Any]:
    return {
        "functions": [],
        "cron_jobs": [
            cron(reconcile_refunds, second={0, 20, 40}, unique=True, timeout=60),
            cron(recover_cases, second={10, 40}, unique=True, timeout=120),
            # Also at start, because the free host sleeps through most hours.
            cron(delete_old_visitors, minute=7, run_at_startup=True, unique=True, timeout=60),
            cron(check_alerts, second=5, unique=True, timeout=30),
        ],
        "on_startup": startup,
        "on_shutdown": shutdown,
        "redis_settings": RedisSettings.from_dsn(get_settings().redis_url.get_secret_value()),
        "keep_result": 0,
        "max_jobs": 3,
    }
