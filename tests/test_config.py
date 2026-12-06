from datetime import date

import pytest

from copilot.config import LLMProvider, Settings, business_today


@pytest.fixture(autouse=True)
def _no_ambient_llm_env(monkeypatch):
    # conftest loads the developer's .env into os.environ; these tests must
    # not depend on which keys that machine happens to have.
    for name in ("LLM_PROVIDER", "LLM_MODEL", "GEMINI_API_KEY", "OPENAI_API_KEY",
                 "ANTHROPIC_API_KEY", "COPILOT_TODAY"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)


def make(**env: str) -> Settings:
    # _env_file=None: ignore the developer's real .env in these tests.
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


def test_provider_defaults_to_first_key_present():
    assert make(openai_api_key="k").resolved_provider() is LLMProvider.OPENAI
    assert make(gemini_api_key="g", openai_api_key="o").resolved_provider() is LLMProvider.GEMINI


def test_explicit_provider_wins():
    settings = make(llm_provider="anthropic", gemini_api_key="g")
    assert settings.resolved_provider() is LLMProvider.ANTHROPIC


def test_no_key_is_a_clear_error():
    with pytest.raises(RuntimeError, match="No LLM configured"):
        make().resolved_provider()


def test_blank_values_mean_unset():
    settings = make(llm_provider="", gemini_api_key="", copilot_today="")
    assert settings.llm_provider is None and settings.gemini_api_key is None
    assert settings.copilot_today is None


def test_today_can_be_pinned():
    assert business_today(make(copilot_today="2026-12-05")) == date(2026, 12, 5)


def test_secrets_do_not_leak_in_repr():
    assert "sekrit" not in repr(make(gemini_api_key="sekrit"))
