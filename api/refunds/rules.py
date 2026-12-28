"""The duplicate-charge rules, as plain functions.

No model, network or database here. The agent's proposal is compared with `assess`, and the
refund service runs `assess` again on freshly loaded payments before any money moves.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal

Decision = Literal["refund", "reject", "escalate"]
IST = timezone(timedelta(hours=5, minutes=30), "IST")
MATCH_WINDOW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class Payment:
    id: str
    customer_id: str
    order_id: str
    root_order_id: str
    merchant: str
    amount_paise: int
    status: Literal["captured", "pending", "failed"]
    refunded_paise: int
    refund_ref: str | None
    chargeback_open: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PolicyTerms:
    """The numbers in a policy version that code enforces. A test checks them against the text."""

    version: str
    valid_from: date
    valid_to: date | None
    claim_window_days: int


POLICY_VERSIONS = (
    PolicyTerms("2026.1", date(2026, 1, 1), date(2026, 10, 31), 30),
    PolicyTerms("2026.2", date(2026, 11, 1), None, 60),
)


def terms_on(day: date) -> PolicyTerms | None:
    for terms in POLICY_VERSIONS:
        if terms.valid_from <= day and (terms.valid_to is None or day <= terms.valid_to):
            return terms
    return None


def policy_day(payment: Payment) -> date:
    """Policies change at midnight in India, so the calendar day is read in IST."""
    return payment.created_at.astimezone(IST).date()


@dataclass(frozen=True, slots=True)
class Assessment:
    decision: Decision
    reason: str
    clause_id: str | None
    # True when a reviewer may still approve a refund. False means nobody can.
    reviewer_can_approve: bool = False


CLAUSE_FOR_REASON: dict[str, str] = {
    "duplicate_confirmed": "3.1",
    "separate_orders": "2.2",
    "not_captured": "2.3",
    "no_duplicate_found": "2.4",
    "linked_orders": "2.5",
    "three_or_more": "2.6",
    "already_refunded": "3.2",
    "partial_refund": "3.3",
    "chargeback_open": "3.4",
    "outside_claim_window": "4.1",
}


def _result(decision: Decision, reason: str, *, reviewer_can_approve: bool = False) -> Assessment:
    return Assessment(decision, reason, CLAUSE_FOR_REASON.get(reason), reviewer_can_approve)


def refund_target(payments: Sequence[Payment]) -> tuple[Payment, Payment]:
    """The payment to keep (the first captured) and the one to refund (the last captured)."""
    captured = sorted((p for p in payments if p.status == "captured"), key=lambda p: (p.created_at, p.id))
    if len(captured) < 2:
        raise ValueError("need two captured payments")
    return captured[0], captured[-1]


def assess(payments: Sequence[Payment], now: datetime) -> Assessment:
    """Decide a group of matching payments. The order of the checks matters: safest first."""
    if len(payments) < 2:
        return _result("reject", "no_duplicate_found")
    first = payments[0]
    if any(p.customer_id != first.customer_id for p in payments):
        return _result("escalate", "different_customers")
    if any((p.merchant, p.amount_paise) != (first.merchant, first.amount_paise) for p in payments):
        return _result("escalate", "details_differ")

    terms = terms_on(policy_day(max(payments, key=lambda p: p.created_at)))
    if terms is None:
        return _result("escalate", "no_policy")
    if any(p.chargeback_open for p in payments):
        return _result("escalate", "chargeback_open")
    if any(0 < p.refunded_paise < p.amount_paise for p in payments):
        return _result("escalate", "partial_refund")
    if any(p.refunded_paise == p.amount_paise for p in payments):
        return _result("reject", "already_refunded")

    captured = [p for p in payments if p.status == "captured"]
    if len({p.root_order_id for p in payments}) > 1:
        return _result("reject", "separate_orders")
    if len(captured) < 2:
        return _result("reject", "not_captured")

    keep, extra = refund_target(payments)
    if now - extra.created_at > timedelta(days=terms.claim_window_days):
        return _result("reject", "outside_claim_window")
    if extra.created_at - keep.created_at > MATCH_WINDOW:
        return _result("escalate", "too_far_apart")
    if len(payments) > 2:
        return _result("escalate", "three_or_more", reviewer_can_approve=True)
    if keep.order_id != extra.order_id:
        return _result("escalate", "linked_orders", reviewer_can_approve=True)
    return _result("refund", "duplicate_confirmed", reviewer_can_approve=True)


@dataclass(frozen=True, slots=True)
class Limits:
    max_amount_paise: int
    max_auto_refunds_30_days: int


def limit_blocks(amount_paise: int, recent_auto_refunds: int, limits: Limits) -> list[str]:
    """Reasons an automatic refund must wait for a person. A reviewer may waive these."""
    blocks = []
    if amount_paise > limits.max_amount_paise:
        blocks.append("over_auto_limit")
    if recent_auto_refunds >= limits.max_auto_refunds_30_days:
        blocks.append("too_many_auto_refunds")
    return blocks
