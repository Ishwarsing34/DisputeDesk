"""Mask personal data before it is stored, logged, traced or sent to a model."""

import re


def _luhn_ok(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match[0])
    return f"[card ending {digits[-4:]}]" if _luhn_ok(digits) else match[0]


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_UPI = re.compile(r"\b[\w.-]{2,}@[a-zA-Z]{2,}\b")
_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
_AADHAAR = re.compile(r"(?<![\w-])\d{4}[ -]?\d{4}[ -]?\d{4}(?![\w-])")
_PHONE = re.compile(r"(?<![\w-])(?:\+?91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?![\w-])")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")


def mask(text: str) -> str:
    text = _EMAIL.sub("[email]", text)
    text = _UPI.sub("[upi id]", text)
    text = _CARD.sub(_mask_card, text)
    text = _AADHAAR.sub("[id number]", text)
    text = _PHONE.sub("[phone]", text)
    return _PAN.sub("[id number]", text)
