"""One model provider per deployment. Never retry a traveler's request with another vendor."""
import os

from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"


def provider_name() -> str:
    provider = os.getenv("VOYAGER_PROVIDER", "").strip().lower()
    if not provider:
        provider = "openai" if os.getenv("OPENAI_API_KEY", "").strip() else "groq"
    if provider not in {"groq", "openai"}:
        raise ValueError("VOYAGER_PROVIDER must be openai or groq")
    return "OpenAI" if provider == "openai" else "Groq"


def make_model(*, agent=False) -> ChatOpenAI | ChatGroq | None:
    provider = provider_name()
    key = os.getenv(f"{provider.upper()}_API_KEY", "").strip()
    if not key:
        return None
    if provider == "OpenAI":
        name = os.getenv("OPENAI_MODEL", "").strip() or DEFAULT_OPENAI_MODEL
        # The supervisor passes native tool messages between rounds itself.
        return ChatOpenAI(model=name, api_key=key, use_responses_api=False, store=False,
                          timeout=35, max_retries=0)
    name = os.getenv("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL
    options = {}
    if agent and name in {DEFAULT_GROQ_MODEL, "openai/gpt-oss-20b"}:
        effort = os.getenv("GROQ_REASONING_EFFORT", "low").strip().lower()
        if effort not in {"low", "medium", "high"}:
            raise ValueError("GROQ_REASONING_EFFORT must be low, medium or high")
        options["reasoning_effort"] = effort
    return ChatGroq(model=name, api_key=key, temperature=0, timeout=12, max_retries=0, **options)
