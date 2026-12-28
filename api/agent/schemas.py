"""Typed outputs. The model can return only these shapes."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Classification(_Output):
    intent: Literal["duplicate_charge", "other", "unsafe"]
    language: Literal["en", "hinglish"]
    amount_rupees: str | None
    merchant: str | None
    payment_ids: list[str]
    mentions_chargeback: bool
    also_other_request: bool


class Proposal(_Output):
    decision: Literal["refund", "reject", "escalate"]
    clause_ids: list[str]
    transaction_ids: list[str]
    reasoning: str


class Reply(_Output):
    text: str
