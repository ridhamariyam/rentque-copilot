"""The one place that knows about model providers. Switch with LLM_PROVIDER / LLM_MODEL."""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel

from copilot.config import LLMProvider, Settings

#: Used when LLM_MODEL is blank. Chosen for tool-calling quality per rupee.
DEFAULT_MODELS: dict[LLMProvider, str] = {
    LLMProvider.GEMINI: "gemini-3.5-flash",
    LLMProvider.OPENAI: "gpt-4.1-mini",
    LLMProvider.ANTHROPIC: "claude-haiku-5-5",
}


def model_name(settings: Settings) -> str:
    return settings.llm_model or DEFAULT_MODELS[settings.resolved_provider()]


def build_chat_model(settings: Settings) -> BaseChatModel:
    """A chat model for the configured provider, deterministic (temperature 0).

    Provider SDKs are imported lazily, so only the chosen one must be installed
    (`uv sync --extra openai` / `--extra anthropic` for the alternatives).
    """
    provider = settings.resolved_provider()
    name = model_name(settings)
    if provider is LLMProvider.GEMINI:
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=name,
            google_api_key=_key(settings.gemini_api_key, "GEMINI_API_KEY"),
            temperature=0,
            max_retries=2,
        )
    if provider is LLMProvider.OPENAI:
        from langchain_openai import ChatOpenAI

        openai_model: BaseChatModel = ChatOpenAI(
            model=name,
            api_key=_key(settings.openai_api_key, "OPENAI_API_KEY"),
            temperature=0,
            max_retries=2,
        )
        return openai_model
    from langchain_anthropic import ChatAnthropic

    anthropic_model: BaseChatModel = ChatAnthropic(
        model=name,
        api_key=_key(settings.anthropic_api_key, "ANTHROPIC_API_KEY"),
        temperature=0,
        max_retries=2,
    )
    return anthropic_model


def _key(secret: object, env_name: str) -> str:
    from pydantic import SecretStr

    if not isinstance(secret, SecretStr):
        raise RuntimeError(f"{env_name} is not set")
    return secret.get_secret_value()
