import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from api.money import format_inr, rupees_to_paise
from api.rag.ingest import load_policy_files
from api.refunds.rules import (
    CLAUSE_FOR_REASON,
    POLICY_VERSIONS,
    Limits,
    Payment,
    assess,
    limit_blocks,
    refund_target,
)

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
A = Payment(
    "T1",
    "C1",
    "O1",
    "O1",
    "Chai Point",
    50_000,
    "captured",
    0,
    None,
    False,
    NOW - timedelta(days=2),
)
B = replace(A, id="T2", created_at=A.created_at + timedelta(seconds=20))


@pytest.mark.parametrize(
    ("second", "decision", "reason"),
    [
        (B, "refund", "duplicate_confirmed"),
        (replace(B, order_id="O2", root_order_id="O2"), "reject", "separate_orders"),
        (replace(B, order_id="O2", root_order_id="O1"), "escalate", "linked_orders"),
        (replace(B, status="failed"), "reject", "not_captured"),
        (replace(B, status="pending"), "reject", "not_captured"),
        (replace(B, refunded_paise=50_000, refund_ref="R"), "reject", "already_refunded"),
        (replace(B, refunded_paise=1), "escalate", "partial_refund"),
        (replace(B, chargeback_open=True), "escalate", "chargeback_open"),
        (replace(B, amount_paise=50_001), "escalate", "details_differ"),
        (replace(B, merchant="Other"), "escalate", "details_differ"),
        (replace(B, customer_id="C2"), "escalate", "different_customers"),
        (replace(B, created_at=A.created_at + timedelta(hours=25)), "escalate", "too_far_apart"),
    ],
)
def test_pair_decisions(second, decision, reason):
    result = assess([A, second], NOW)
    assert (result.decision, result.reason) == (decision, reason)


def test_only_some_escalations_can_be_approved_by_a_person():
    approvable = {"duplicate_confirmed", "linked_orders", "three_or_more"}
    cases = {
        "linked_orders": [A, replace(B, order_id="O2")],
        "three_or_more": [A, B, replace(B, id="T3")],
        "duplicate_confirmed": [A, B],
        "chargeback_open": [A, replace(B, chargeback_open=True)],
        "separate_orders": [A, replace(B, root_order_id="O2", order_id="O2")],
        "partial_refund": [replace(A, refunded_paise=5), B],
    }
    for reason, payments in cases.items():
        result = assess(payments, NOW)
        assert result.reason == reason
        assert result.reviewer_can_approve == (reason in approvable)


def test_single_payment_is_not_a_duplicate():
    assert assess([A], NOW).reason == "no_duplicate_found"
    assert assess([], NOW).reason == "no_duplicate_found"


def test_pair_across_midnight_in_india_still_matches():
    before = replace(A, created_at=datetime(2026, 12, 18, 18, 29, 50, tzinfo=UTC))  # 23:59:50 IST
    after = replace(B, created_at=datetime(2026, 12, 18, 18, 30, 10, tzinfo=UTC))  # 00:00:10 IST
    assert assess([before, after], NOW).decision == "refund"


def test_the_policy_valid_on_the_payment_date_applies():
    # 45 days old: too late under 2026.1 (30 days), in time under 2026.2 (60 days).
    old = datetime(2026, 10, 31, 12, tzinfo=UTC)
    new = datetime(2026, 11, 1, 12, tzinfo=UTC)
    for paid, reason in ((old, "outside_claim_window"), (new, "duplicate_confirmed")):
        pair = [replace(A, created_at=paid), replace(B, created_at=paid + timedelta(seconds=5))]
        assert assess(pair, paid + timedelta(days=45)).reason == reason


def test_payment_before_any_policy_goes_to_a_person():
    paid = datetime(2025, 12, 1, tzinfo=UTC)
    pair = [replace(A, created_at=paid), replace(B, created_at=paid)]
    assert assess(pair, NOW).reason == "no_policy"


def test_the_first_payment_is_kept():
    keep, extra = refund_target([B, A])
    assert (keep.id, extra.id) == ("T1", "T2")
    with pytest.raises(ValueError):
        refund_target([A, replace(B, status="failed")])


def test_limits():
    limits = Limits(200_000, 3)
    assert limit_blocks(200_000, 2, limits) == []
    assert limit_blocks(200_001, 0, limits) == ["over_auto_limit"]
    assert limit_blocks(1, 3, limits) == ["too_many_auto_refunds"]


def test_code_and_policy_text_agree():
    clauses = {(c.version, c.clause_id): c for c in load_policy_files() if c.source == "paykart"}
    for terms in POLICY_VERSIONS:
        window = clauses[(terms.version, "4.1")]
        assert re.search(rf"within {terms.claim_window_days} days", window.body)
        assert (window.valid_from, window.valid_to) == (terms.valid_from, terms.valid_to)
        for clause_id in CLAUSE_FOR_REASON.values():
            assert (terms.version, clause_id) in clauses


def test_money_is_exact():
    assert rupees_to_paise("1,234.56") == 123_456
    assert rupees_to_paise("0.10") == 10
    for bad in ("1.005", "abc", "", "NaN", "Infinity"):
        with pytest.raises(ValueError):
            rupees_to_paise(bad)
    assert format_inr(12_345_650) == "₹1,23,456.50"
    assert format_inr(50_000) == "₹500"
    assert format_inr(5) == "₹0.05"
