"""Typed configuration. Every setting the backend reads is declared here."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AgentVersion = Literal["v1-baseline", "v2-prompt", "v3-guardrails", "v4-optimised"]


# Provider: model name prefix, then the small, large and fallback models.
MODELS = {
    "anthropic": ("claude-", "claude-haiku-5-5", "claude-opus-5-6", "claude-opus-5-5"),
    # Flash-Lite does both jobs: on the free tier gemini-3.8-flash often hangs (29 December 2026).
    "gemini": ("gemini-", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.6-flash"),
}


class ConfigError(RuntimeError):
    """Raised with a readable list of problems when the environment is not usable."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    app_env: Literal["local", "test", "production"] = "local"
    log_level: str = "INFO"
    web_origin: str = "http://localhost:3020"

    # Storage. The app connects as a role that owns nothing; migrations use the owner.
    database_url: SecretStr
    database_owner_url: SecretStr | None = None
    database_pool_size: int = Field(default=10, ge=2, le=50)
    redis_url: SecretStr

    # Mock PayKart, the "legacy payment system".
    paykart_base_url: str = "http://127.0.0.1:8481"
    paykart_api_key: SecretStr
    paykart_database_url: SecretStr | None = None
    paykart_timeout_s: float = Field(default=3.0, gt=0)

    # Models
    llm_provider: Literal["mock", "anthropic", "gemini"] = "mock"
    anthropic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    llm_small_model: str = ""  # empty: the provider's entry in MODELS
    llm_large_model: str = ""
    llm_fallback_model: str = ""
    llm_requests_per_minute: int | None = Field(default=None, gt=0)  # Gemini's free tier has a limit
    llm_small_requests_per_minute: int | None = Field(default=None, gt=0)  # empty: the same limit
    embedding_provider: Literal["local", "voyage"] = "local"
    voyage_api_key: SecretStr | None = None

    # Agent limits
    agent_version: AgentVersion = "v4-optimised"
    agent_max_steps: int = Field(default=8, ge=4, le=20)
    case_token_budget: int = Field(default=60_000, gt=0)
    customer_daily_token_budget: int = Field(default=200_000, gt=0)
    daily_spend_alert_usd: float = Field(default=5.0, gt=0)

    # Money limits: a customer can never exceed these without a person approving.
    auto_refund_limit_paise: int = Field(default=200_000, ge=0)
    auto_refund_max_per_30_days: int = Field(default=3, ge=0)

    # Abuse limits
    rate_limit_messages_per_minute: int = Field(default=10, gt=0)
    rate_limit_logins_per_minute: int = Field(default=10, gt=0)
    rate_limit_new_demos_per_hour: int = Field(default=40, gt=0)  # all visitors together
    session_ttl_hours: int = Field(default=12, gt=0)

    # Demo accounts, created by the seed command
    demo_password: SecretStr | None = None
    demo_login: bool = False  # one-click sign-in as a seeded customer or reviewer

    # Tracing
    langfuse_project_id: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def tracing_enabled(self) -> bool:
        return self.langfuse_project_id is not None and self.langfuse_secret_key is not None

    @model_validator(mode="after")
    def check_combinations(self) -> Self:
        problems: list[str] = []
        if self.llm_provider == "anthropic" and self.anthropic_api_key is None:
            problems.append("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        if self.llm_provider == "gemini" and self.gemini_api_key is None:
            problems.append("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")
        if self.llm_provider in MODELS:
            family, *defaults = MODELS[self.llm_provider]
            for name, default in zip(("small", "large", "fallback"), defaults, strict=True):
                chosen = getattr(self, f"llm_{name}_model") or default
                setattr(self, f"llm_{name}_model", chosen)
                if not chosen.startswith(family):
                    problems.append(f"LLM_{name.upper()}_MODEL={chosen} is not a {self.llm_provider} model")
        if self.embedding_provider == "voyage" and self.voyage_api_key is None:
            problems.append("VOYAGE_API_KEY is required when EMBEDDING_PROVIDER=voyage")
        if (self.langfuse_project_id is None) != (self.langfuse_secret_key is None):
            problems.append("Set both LANGFUSE_PROJECT_ID and LANGFUSE_SECRET_KEY, or neither")
        if self.is_production:
            # Never serve canned answers to real visitors because a key went missing.
            if self.llm_provider == "mock":
                problems.append("LLM_PROVIDER=mock is not allowed when APP_ENV=production")
            if not self.web_origin.startswith("https://"):
                problems.append("WEB_ORIGIN must be https when APP_ENV=production")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def load_settings(**overrides: object) -> Settings:
    try:
        return Settings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        lines = []
        for error in exc.errors():
            name = ".".join(str(part) for part in error["loc"]).upper()
            message = "is required but not set" if error["type"] == "missing" else error["msg"]
            lines.append(f"  - {name + ' ' if name else ''}{message}")
        raise ConfigError(
            "Configuration is not usable:\n" + "\n".join(lines) + "\nSee ENV_SETUP.md."
        ) from None


@lru_cache
def get_settings() -> Settings:
    return load_settings()
