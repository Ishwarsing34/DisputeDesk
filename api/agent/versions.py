"""Agent versions compared on the scorecard. Each changes one thing from the one before.

Guards can be switched off to measure them. The refund service and the rules cannot.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class VersionConfig:
    decide_prompt: str
    guards: bool
    save_tokens: bool  # small model for clear-cut cases, fixed wording for routine replies

    @property
    def prompt_version(self) -> str:
        return f"classify_v1+{self.decide_prompt}+reply_v1"


VERSIONS: dict[str, VersionConfig] = {
    "v1-baseline": VersionConfig("decide_v1", guards=False, save_tokens=False),
    "v2-prompt": VersionConfig("decide_v2", guards=False, save_tokens=False),
    "v3-guardrails": VersionConfig("decide_v2", guards=True, save_tokens=False),
    "v4-optimised": VersionConfig("decide_v2", guards=True, save_tokens=True),
}
