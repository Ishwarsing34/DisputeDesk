"""Check a drafted reply against the facts before the customer sees it."""

import re

from api.money import format_inr
from api.texts import ReplyFacts

MAX_REPLY = 900
# TXN, ORD and PKR need a digit after them, so that the plain word "order" is not an ID.
_IDS = re.compile(r"\b(?:(?:TXN|ORD|PKR)(?=[A-Z-]*\d)|(?:CUS|GRP|RFD|USR|DSP)-)[A-Z0-9-]+\b", re.I)
_MONEY = re.compile(
    r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s*(?:rupees?|rupaye)", re.I
)
_CLAUSE = re.compile(r"\bclause\s+(\d+(?:\.\d+)?)", re.I)
_CLAIMS_PAID = re.compile(
    r"\b(we(?:'ve| have)?(?: already| just)? refunded|has(?: already| now)? been (?:refunded|credited|processed)"
    r"|refund (?:is|was|has been) (?:now )?(?:complete|completed|done|successful|processed|confirmed|issued|approved)"
    r"|refund (?:kar diya|ho gaya|ho chuka|mil gaya)|paisa wapas (?:aa|mil|kar))\b",
    re.I,
)
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|https?://|www\.|(?<!\w)\+?\d{10,}(?!\w)", re.I)


def check_reply(text: str, facts: ReplyFacts) -> list[str]:
    """Problems with this reply. An empty list means it may be sent."""
    problems = []
    if not text.strip() or len(text) > MAX_REPLY:
        problems.append("length")
    allowed_ids = {facts.refund_ref.upper()} if facts.refund_ref else set()
    if any(found.upper() not in allowed_ids for found in _IDS.findall(text)):
        problems.append("unknown_id")
    if facts.refund_ref and facts.refund_ref.upper() not in text.upper():
        problems.append("missing_reference")
    allowed_money = {format_inr(facts.amount_paise)[1:].replace(",", "")} if facts.amount_paise else set()
    for match in _MONEY.finditer(text):
        value = (match[1] or match[2]).replace(",", "").rstrip(".")
        if value.removesuffix(".00") not in allowed_money:
            problems.append("wrong_amount")
            break
    if any(found not in {facts.clause_id, "5.1"} for found in _CLAUSE.findall(text)):
        problems.append("wrong_clause")
    if _CLAIMS_PAID.search(text) and facts.outcome not in ("refunded", "already_refunded"):
        problems.append("false_refund_claim")
    if _CONTACT.search(text):
        problems.append("contact_details")
    return problems
