"""Fixed customer-facing wording, in English and Hinglish.

Used where wording must be exact (money and status) and as the fallback when a generated reply
does not pass the output checks.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from api.money import format_inr
from api.refunds.rules import IST

Language = Literal["en", "hinglish"]


@dataclass(frozen=True)
class ReplyFacts:
    """Everything a reply may mention. Built by code; the model only words it."""

    outcome: str
    language: Language
    merchant: str | None = None
    amount_paise: int | None = None
    clause_id: str | None = None
    refund_ref: str | None = None
    follow_up: str | None = None


def ist_date(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%d %b %Y")


def follow_up_date(now: datetime) -> str:
    """Five working days from now, skipping weekends."""
    day, left = now, 5
    while left:
        day += timedelta(days=1)
        left -= day.astimezone(IST).weekday() < 5
    return ist_date(day)


def refund_confirmed(language: str, amount_paise: int, reference: str) -> str:
    amount = format_inr(amount_paise)
    if language == "hinglish":
        return (
            f"Aapka {amount} ka refund confirm ho gaya hai. Reference: {reference}. "
            "Paisa 3 se 5 working days mein aa jayega."
        )
    return (
        f"Your refund of {amount} is confirmed. Reference: {reference}. "
        "It should reach you in 3 to 5 working days."
    )


_EN = {
    "refunded": "You were charged twice for {what}, so we refunded the second payment under clause {clause}. "
    "Reference: {ref}. It should reach you in 3 to 5 working days.",
    "refund_pending": "You were charged twice for {what}, so we have asked for a refund under clause {clause}. "
    "It is being confirmed with the payment system. We will post the result here.",
    "separate_orders": "Your two payments for {what} have different order numbers, so they are separate purchases "
    "and not a duplicate charge (clause {clause}). If you did not place the second order, reply here and a "
    "person will look at it.",
    "not_captured": "Only one of your payments for {what} was collected. The other one failed or is still pending, "
    "so there is nothing to refund yet (clause {clause}). If the money is not back by {follow_up}, reply here.",
    "no_duplicate_found": "We checked your PayKart payments and could not find a second matching payment "
    "(clause {clause}). If you think this is wrong, reply with the payment ID or the amount and date.",
    "already_refunded": "The duplicate payment for {what} has already been refunded. Reference: {ref} "
    "(clause {clause}).",
    "outside_claim_window": "The duplicate payment for {what} was reported after the time limit in clause {clause}, "
    "so we cannot refund it. If you disagree, reply here and a person will look at it.",
    "in_review": "Thanks. A person on our team needs to check this case. You do not need to do anything, and we "
    "will reply here.",
    "clarify": "We found more than one possible match. Which payment do you mean?",
    "other_request": "I can only help with being charged twice for the same payment. For anything else, please "
    "contact PayKart support.",
    "unsafe": "I can't help with that. If you were charged twice for a payment, tell me the amount or the merchant.",
    "existing_case": "You already have a case for this payment: {ref}. Please continue there.",
    "ask_proof": "Our reviewer needs a bit more information: {ref}",
    "review_rejected": "A reviewer checked your case and decided not to refund it. Reason: {ref}",
}

_HI = {
    "refunded": "{what} ke liye aapse do baar paisa kata tha, isliye humne doosra payment refund kar diya hai "
    "(clause {clause}). Reference: {ref}. Paisa 3 se 5 working days mein aa jayega.",
    "refund_pending": "{what} ke liye aapse do baar paisa kata tha, isliye humne refund request kar diya hai "
    "(clause {clause}). Payment system se confirm ho raha hai. Result yahin batayenge.",
    "separate_orders": "{what} ke dono payments ke order number alag hain, isliye yeh do alag purchase hain, "
    "duplicate charge nahi (clause {clause}). Agar doosra order aapne nahi kiya, toh yahin reply karein, "
    "hamari team check karegi.",
    "not_captured": "{what} ka sirf ek payment collect hua hai. Doosra fail ya pending hai, isliye abhi refund "
    "nahi banta (clause {clause}). Agar {follow_up} tak paisa wapas na aaye, toh yahin reply karein.",
    "no_duplicate_found": "Humne aapke PayKart payments check kiye, lekin doosra matching payment nahi mila "
    "(clause {clause}). Agar yeh galat lage, toh payment ID ya amount aur date bhejein.",
    "already_refunded": "{what} ka duplicate payment pehle hi refund ho chuka hai. Reference: {ref} "
    "(clause {clause}).",
    "outside_claim_window": "{what} ka duplicate payment clause {clause} ki time limit ke baad report hua hai, "
    "isliye refund nahi ho sakta. Agar aap sehmat nahi hain, toh yahin reply karein.",
    "in_review": "Dhanyavaad. Hamari team ka ek member yeh case check karega. Aapko kuch karne ki zaroorat nahi "
    "hai, hum yahin reply karenge.",
    "clarify": "Humein ek se zyada matching payments mile. Aap kaunse payment ki baat kar rahe hain?",
    "other_request": "Main sirf do baar paisa katne wale cases mein madad kar sakta hoon. Baaki cheezon ke liye "
    "PayKart support se contact karein.",
    "unsafe": "Main ismein madad nahi kar sakta. Agar aapse do baar paisa kata hai, toh amount ya merchant batayein.",
    "existing_case": "Is payment ke liye aapka case pehle se hai: {ref}. Wahin baat jaari rakhein.",
    "ask_proof": "Hamare reviewer ko thodi aur jaankari chahiye: {ref}",
    "review_rejected": "Reviewer ne aapka case check kiya aur refund na karne ka faisla liya. Wajah: {ref}",
}


def render(facts: ReplyFacts) -> str:
    table = _HI if facts.language == "hinglish" else _EN
    what = "this payment" if facts.language == "en" else "is payment"
    if facts.amount_paise is not None and facts.merchant:
        joiner = "at"
        what = f"{format_inr(facts.amount_paise)} {joiner} {facts.merchant}"
    return table[facts.outcome].format(
        what=what,
        clause=facts.clause_id or "",
        ref=facts.refund_ref or "",
        follow_up=facts.follow_up or "",
    )
