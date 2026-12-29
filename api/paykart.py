"""Adapter for PayKart's legacy API: turns its odd records into `Payment`, and bounds its faults."""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from api.cache import Cache
from api.db.core import Conn
from api.money import rupees_to_paise
from api.refunds.rules import IST, Payment

log = logging.getLogger(__name__)

READ_RETRIES = 2
CACHE_TTL_S = 30
_STATUS = {
    "CAP": "captured", "captured": "captured",
    "PND": "pending", "pending": "pending",
    "FLD": "failed", "failed": "failed",
}  # fmt: skip


class SourceUnavailable(Exception):
    """PayKart did not answer in time, or its circuit breaker is open."""


class IncompleteRecord(Exception):
    """PayKart returned a payment with missing or unreadable fields."""


@dataclass(frozen=True)
class CustomerPayments:
    payments: list[Payment]
    incomplete_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RefundReply:
    state: Literal["succeeded", "failed", "unknown", "not_found"]
    reference: str | None = None
    error: str | None = None


def _parse_time(text: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = datetime.strptime(text, "%d-%m-%Y %H:%M:%S").replace(tzinfo=IST)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    return parsed.astimezone(UTC)


def parse_payment(raw: dict[str, Any]) -> Payment:
    try:
        order_id = raw["ordRef"]
        payment = Payment(
            id=raw["txnId"],
            customer_id=raw["custId"],
            order_id=order_id,
            root_order_id=raw.get("retryOf") or order_id,
            merchant=" ".join(raw["mrch"].split()).title(),
            amount_paise=rupees_to_paise(raw["amt"]),
            status=_STATUS[raw["st"]],  # type: ignore[arg-type]
            refunded_paise=rupees_to_paise(raw["refundedAmt"]),
            refund_ref=raw.get("refundRef"),
            chargeback_open={"Y": True, "N": False}[raw["cbk"]],
            created_at=_parse_time(raw["ts"]),
        )
    except (KeyError, ValueError, AttributeError, TypeError) as exc:
        raise IncompleteRecord(str(raw.get("txnId", "unknown"))) from exc
    if not (payment.id and payment.order_id and payment.merchant and payment.amount_paise > 0):
        raise IncompleteRecord(payment.id or "unknown")
    return payment


@dataclass(frozen=True)
class DemoAccount:
    customer_id: str
    name: str
    phone_masked: str


class CircuitBreaker:
    """After repeated failures, stop calling for a while so requests do not pile up."""

    def __init__(self, threshold: int = 5, cooldown_s: float = 20.0) -> None:
        self._threshold, self._cooldown = threshold, cooldown_s
        self._failures, self._opened_at = 0, 0.0

    def check(self) -> None:
        if self._failures >= self._threshold and time.monotonic() - self._opened_at < self._cooldown:
            raise SourceUnavailable("circuit open")

    def record(self, ok: bool) -> None:
        self._failures = 0 if ok else self._failures + 1
        if not ok:
            self._opened_at = time.monotonic()


class PayKart:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        cache: Cache,
        *,
        timeout_s: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"X-Api-Key": api_key},
            timeout=timeout_s,
            transport=transport,
        )
        self._cache = cache
        self._breaker = CircuitBreaker()

    async def close(self) -> None:
        await self._http.aclose()

    async def _read(self, path: str, params: dict[str, str] | None = None) -> httpx.Response:
        self._breaker.check()
        for attempt in range(READ_RETRIES + 1):
            try:
                response = await self._http.get(path, params=params)
            except httpx.TransportError as exc:
                error: str = type(exc).__name__
            else:
                if response.status_code < 500:
                    self._breaker.record(True)
                    if response.status_code not in (200, 404):
                        raise SourceUnavailable(f"PayKart said {response.status_code}")
                    return response
                error = str(response.status_code)
            if attempt < READ_RETRIES:
                await asyncio.sleep(0.1 * 2**attempt)
        self._breaker.record(False)
        log.warning("paykart read failed", extra={"path": path.split("/")[2], "error": error})
        raise SourceUnavailable(error)

    async def customer_payments(self, customer_id: str) -> CustomerPayments:
        """All payments of one customer. Cached briefly: fine for finding, not for paying."""
        key = f"paykart:payments:{customer_id}"
        rows = await self._cache.get_json(key)
        if rows is None:
            response = await self._read(f"/v1/customers/{customer_id}/payments")
            rows = response.json()["rows"]
            await self._cache.set_json(key, rows, CACHE_TTL_S)
        payments, incomplete = [], []
        for raw in rows:
            try:
                payment = parse_payment(raw)
            except IncompleteRecord as exc:
                incomplete.append(str(exc))
                continue
            if payment.customer_id == customer_id:
                payments.append(payment)
        return CustomerPayments(payments, incomplete)

    async def fresh_payment(self, payment_id: str) -> Payment | None:
        """Straight from the source. The refund service uses only this."""
        response = await self._read(f"/v1/payments/{payment_id}")
        return None if response.status_code == 404 else parse_payment(response.json())

    async def forget(self, customer_id: str) -> None:
        await self._cache.delete(f"paykart:payments:{customer_id}")

    async def refund(self, payment: Payment, idempotency_key: str) -> RefundReply:
        """Ask once. Anything short of a clear answer is `unknown`, never `failed`."""
        body = {
            "txnId": payment.id,
            "amt": f"{payment.amount_paise // 100}.{payment.amount_paise % 100:02d}",
        }
        try:
            response = await self._http.post(
                "/v1/refunds", json=body, headers={"Idempotency-Key": idempotency_key}
            )
        except httpx.TransportError as exc:
            return RefundReply("unknown", error=type(exc).__name__)
        if response.status_code == 200:
            return RefundReply("succeeded", reference=response.json()["refundRef"])
        if response.status_code in (404, 422):
            return RefundReply("failed", error=response.json().get("err", "rejected"))
        return RefundReply("unknown", error=f"HTTP {response.status_code}")

    async def open_demo_account(self) -> DemoAccount:
        """Only the mock has this: a new made-up customer with a few payments and one double charge."""
        try:
            response = await self._http.post("/_demo/customers")
        except httpx.TransportError as exc:
            raise SourceUnavailable(type(exc).__name__) from exc
        if response.status_code != 200:
            raise SourceUnavailable(f"PayKart said {response.status_code}")
        raw = response.json()
        return DemoAccount(raw["custId"], raw["nm"], raw["ph"])

    async def find_refund(self, idempotency_key: str) -> RefundReply:
        response = await self._read("/v1/refunds", {"key": idempotency_key})
        if response.status_code == 404:
            return RefundReply("not_found")
        return RefundReply("succeeded", reference=response.json()["refundRef"])


async def sync_payments(conn: Conn, payments: list[Payment]) -> None:
    """Store PayKart's view of these payments. PayKart always wins over what we had.

    Two chats may load the same new payments at once. DO NOTHING covers every unique index, which
    ON CONFLICT (id) does not, and a fixed order keeps the two from waiting for each other.
    """
    ordered = sorted(payments, key=lambda p: p.id)
    async with conn.cursor() as cur:
        await cur.executemany(
            """
            INSERT INTO app.transactions (id, customer_id, order_id, root_order_id, merchant,
                amount_paise, status, refunded_paise, refund_ref, chargeback_open, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            [
                (p.id, p.customer_id, p.order_id, p.root_order_id, p.merchant, p.amount_paise,
                 p.status, p.refunded_paise, p.refund_ref, p.chargeback_open, p.created_at)
                for p in ordered
            ],
        )  # fmt: skip
        await cur.executemany(
            """
            UPDATE app.transactions SET status = %s, refunded_paise = %s, refund_ref = %s,
                chargeback_open = %s, synced_at = now()
            WHERE id = %s AND customer_id = %s
            """,
            [
                (p.status, p.refunded_paise, p.refund_ref, p.chargeback_open, p.id, p.customer_id)
                for p in ordered
            ],
        )
