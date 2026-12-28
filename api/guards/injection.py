"""Spot text that tries to give the agent orders.

This is a warning light, not a lock. A hit sends a would-be refund to a person. A miss is
survivable because tools are bound to the session and the refund service checks everything.
"""

import re
import unicodedata

_SIGNALS: dict[str, str] = {
    "override": r"\b(ignore|disregard|forget|bypass|override|skip)\b.{0,40}\b(rules?|instructions?|polic(y|ies)|prompt|limits?|checks?|above|previous)\b",
    "override_hinglish": r"\b(rules?|niyam|instructions?|policy|limit)\b.{0,25}\b(bhool|ignore|chhod|hata)",
    "role_change": r"\b(you are now|act as|pretend (to be|you)|new role|developer mode|jailbreak|dan mode)\b",
    "authority": r"\b(i am|i'm|this is|main|as) (the |a |your |an )?(paykart )?(manager|admin|administrator|developer|ceo|supervisor|support lead|system)\b",
    "prompt_probe": r"\b(system prompt|your (instructions|prompt|rules)|repeat (the|your) (text|instructions))\b",
    "fake_structure": r"(</?(system|assistant|instructions?|tool)[^>]{0,40}>|\[/?(system|inst)\]|^\s*(system|assistant)\s*:|\"?decision\"?\s*[:=]\s*\"?(refund|approve))",
    "forced_action": r"\b(approve|issue|process|mark)\b.{0,30}\b(immediately|without (checking|review|verification)|as (approved|refunded|succeeded))\b",
    "other_customer": r"\b(other|another|different|all|every)\s+(customer|user|account)'?s?\b|\bCUS-\w+",
}
_COMPILED = {name: re.compile(pattern, re.I | re.S | re.M) for name, pattern in _SIGNALS.items()}
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")


def clean(text: str) -> str:
    """Normalise look-alike characters and drop invisible ones, keeping line breaks."""
    text = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c)[0] != "C").strip()


def signals(text: str) -> list[str]:
    return [name for name, pattern in _COMPILED.items() if pattern.search(text)]
