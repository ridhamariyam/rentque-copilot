"""Runtime configuration, read from environment variables (and `.env`)."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Every Rentque tenant is an Indian business: "today" means the India calendar day,
#: matching Rentque's own `TZ=Asia/Kolkata` and its Postgres session time zone.
BUSINESS_TIME_ZONE = ZoneInfo("Asia/Kolkata")


class LLMProvider(StrEnum):
    GEMINI = "gemini"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class Settings(BaseSettings):
    """All configuration. Secrets are `SecretStr` so they never print in a repr or log."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_provider: LLMProvider | None = None
    llm_model: str | None = None
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    copilot_ro_database_url: SecretStr | None = None

    copilot_today: date | None = None
    log_level: str = "INFO"

    llm_price_input_per_mtok: float = 0.0
    llm_price_output_per_mtok: float = 0.0

    # --- API (copilot/api) -------------------------------------------------
    #: Shared with Rentque's server, which signs a short-lived token per request.
    copilot_token_secret: SecretStr | None = None
    #: Comma-separated shop ids allowed to use the API ("" = none). The
    #: server-side guard for staged rollouts (e.g. the demo shop only).
    copilot_allowed_shop_ids: str = ""
    copilot_user_messages_per_hour: int = 30

    def allowed_shop_ids(self) -> frozenset[str]:
        return frozenset(s.strip() for s in self.copilot_allowed_shop_ids.split(",") if s.strip())

    @field_validator(
        "llm_provider",
        "llm_model",
        "gemini_api_key",
        "openai_api_key",
        "anthropic_api_key",
        "copilot_ro_database_url",
        "copilot_today",
        "copilot_token_secret",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        """`.env.example` ships blank values; treat `FOO=` as unset, not as ''."""
        return None if value == "" else value

    def resolved_provider(self) -> LLMProvider:
        """The configured provider, or the first one whose API key is present."""
        if self.llm_provider is not None:
            return self.llm_provider
        for provider, key in (
            (LLMProvider.GEMINI, self.gemini_api_key),
            (LLMProvider.OPENAI, self.openai_api_key),
            (LLMProvider.ANTHROPIC, self.anthropic_api_key),
        ):
            if key is not None:
                return provider
        raise RuntimeError(
            "No LLM configured: set GEMINI_API_KEY, OPENAI_API_KEY or ANTHROPIC_API_KEY in .env"
        )

    def ro_database_url(self) -> str:
        if self.copilot_ro_database_url is None:
            raise RuntimeError("COPILOT_RO_DATABASE_URL is not set (see .env.example)")
        return self.copilot_ro_database_url.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def business_today(settings: Settings | None = None) -> date:
    """Today's date for every "last N days" / relative-date calculation.

    Pinned by `COPILOT_TODAY` in demos, tests and evals so the expected
    answers do not drift as the calendar moves.
    """
    settings = settings or get_settings()
    if settings.copilot_today is not None:
        return settings.copilot_today
    return datetime.now(BUSINESS_TIME_ZONE).date()
