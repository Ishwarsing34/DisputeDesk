"""Pure helpers that turn payments into what the model, the search and the reviewer see."""

import re
from dataclasses import asdict
from datetime import datetime
from typing import Any

from api.agent.schemas import Classification
from api.money import format_inr, rupees_to_paise
from api.refunds.rules import IST, Payment

PAYMENT_ID = re.compile(r"\bTXN[A-Z0-9]+\b", re.I)


def to_json(payment: Payment) -> dict[str, Any]:
    return asdict(payment) | {"created_at": payment.created_at.isoformat()}


def from_json(data: dict[str, Any]) -> Payment:
    fields: dict[str, Any] = data | {"created_at": datetime.fromisoformat(data["created_at"])}
    return Payment(**fields)


def for_model(payments: list[Payment], now: datetime) -> dict[str, Any]:
    """Only the fields a decision needs, with times shown in India time."""

    def refunded(p: Payment) -> str:
        if p.refunded_paise == 0:
            return "no"
        return "full" if p.refunded_paise == p.amount_paise else "part"

    return {
        "payments": [
            {
                "transaction_id": p.id,
                "order_id": p.order_id,
                "original_order_id": p.root_order_id,
                "merchant": p.merchant,
                "amount": format_inr(p.amount_paise),
                "status": p.status,
                "refunded": refunded(p),
                "chargeback_open": p.chargeback_open,
                "paid_at": p.created_at.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            }
            for p in payments
        ],
        "days_since_last_payment": (now - max(p.created_at for p in payments)).days if payments else None,
    }


def search_queries(payments: list[Payment], now: datetime) -> list[str]:
    """Policy questions written from the records. The customer's words never reach the search."""
    if len(payments) < 2:
        return ["no second payment found, only one matching payment in the records, no duplicate charge"]
    parts = []
    if any(p.chargeback_open for p in payments):
        parts.append("customer raised a bank chargeback")
    if any(0 < p.refunded_paise < p.amount_paise for p in payments):
        parts.append("part of a payment has already been refunded, partly refunded")
    if any(p.refunded_paise == p.amount_paise for p in payments):
        parts.append("duplicate has already been refunded, existing refund reference")
    if len({p.root_order_id for p in payments}) > 1:
        parts.append("two payments with different order numbers, separate purchases")
    elif len({p.order_id for p in payments}) > 1:
        parts.append("app retry created a second linked order number for the same basket")
    if any(p.status != "captured" for p in payments):
        parts.append("failed or pending payment has not been collected")
    if len(payments) > 2:
        parts.append("three or more payments match")
    if not parts:  # looks like a true duplicate, so the refund clause must be found even if it is late
        parts.append("duplicate charge: two captured payments against the same order number")
        parts.append("keep the first payment and refund the later one in full")
    if (now - max(p.created_at for p in payments)).days >= 28:
        parts.append("time limit for claims, duplicate reported late within days")
    return parts


def narrow(groups: list[list[Payment]], hints: Classification, message: str) -> list[list[Payment]]:
    """Keep the groups that fit what the customer said. Unstated details do not filter."""
    ids = {i.upper() for i in [*hints.payment_ids, *PAYMENT_ID.findall(message)]}
    if ids:
        return [g for g in groups if any(p.id.upper() in ids for p in g)]
    result = groups
    if hints.amount_rupees:
        try:
            wanted = rupees_to_paise(hints.amount_rupees)
        except ValueError:
            wanted = None
        if wanted:
            # "1000 kat gaya" often means the total of two payments of 500.
            exact = [g for g in result if g[0].amount_paise == wanted]
            result = exact or [g for g in result if g[0].amount_paise * len(g) == wanted]
    text = _plain(f"{message} {hints.merchant or ''}")
    named = [g for g in result if _plain(g[0].merchant) in text]
    if not named:
        words = set(text.split())
        named = [g for g in result if words & {w for w in _plain(g[0].merchant).split() if len(w) >= 4}]
    if named or (hints.merchant and result):
        result = named
    return result


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def option(group: list[Payment]) -> dict[str, Any]:
    """One choice in a clarifying question."""
    return {
        "transaction_ids": [p.id for p in group],
        "merchant": group[0].merchant,
        "amount_paise": group[0].amount_paise,
        "count": len(group),
        "paid_at": group[-1].created_at.isoformat(),
    }
