"""One model provider per deployment. Never retry a traveler's request with another vendor."""
import os
import re
from time import monotonic

import groq
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
# Groq limits each model separately, so a smaller model from the same provider adds capacity.
DEFAULT_GROQ_FALLBACK = "openai/gpt-oss-20b"


def retry_seconds(exc):
    """Seconds until Groq accepts requests again, from Retry-After or "try again in 14m24s"."""
    try:
        wait = float(exc.response.headers.get("Retry-After", ""))
        if wait > 0:
            return wait
    except (AttributeError, TypeError, ValueError):
        pass
    found = re.search(r"try again in ((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", str(exc))
    if not found or not found.group(1):
        return 60.0
    parts = {unit: float(number) for number, unit in re.findall(r"([\d.]+)([hms])", found.group(1))}
    return float(parts.get("h", 0)) * 3600 + float(parts.get("m", 0)) * 60 + float(parts.get("s", 0))


class FallbackModel:
    """Send a call to the fallback model while the main model is rate limited, then return to the main one."""

    def __init__(self, primary, fallback, state=None):
        self.primary, self.fallback = primary, fallback
        self.state = state if state is not None else {"until": 0.0}
        self.kwargs = getattr(primary, "kwargs", {})

    def __getattr__(self, name):  # model_name and other details describe the main model
        return getattr(self.primary, name)

    def _both(self, method, *args, **kwargs):
        return FallbackModel(getattr(self.primary, method)(*args, **kwargs),
                             getattr(self.fallback, method)(*args, **kwargs), self.state)

    def bind_tools(self, *args, **kwargs):
        return self._both("bind_tools", *args, **kwargs)

    def bind(self, *args, **kwargs):
        return self._both("bind", *args, **kwargs)

    def with_structured_output(self, *args, **kwargs):
        return self._both("with_structured_output", *args, **kwargs)

    def invoke(self, *args, **kwargs):
        if monotonic() >= self.state["until"]:
            try:
                return self.primary.invoke(*args, **kwargs)
            except groq.RateLimitError as exc:
                self.state["until"] = monotonic() + retry_seconds(exc)  # skip the main model until it resets
        return self.fallback.invoke(*args, **kwargs)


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
    backup = os.getenv("GROQ_FALLBACK_MODEL", DEFAULT_GROQ_FALLBACK).strip()  # set to "off" to disable
    options = {}
    if agent:
        effort = os.getenv("GROQ_REASONING_EFFORT", "low").strip().lower()
        if effort not in {"low", "medium", "high"}:
            raise ValueError("GROQ_REASONING_EFFORT must be low, medium or high")
        options["reasoning_effort"] = effort

    def groq_model(model_name):
        reasoning = options if model_name in {DEFAULT_GROQ_MODEL, DEFAULT_GROQ_FALLBACK} else {}
        return ChatGroq(model=model_name, api_key=key, temperature=0, timeout=12, max_retries=0, **reasoning)

    if backup.lower() in ("", "off", "none") or backup == name:
        return groq_model(name)
    return FallbackModel(groq_model(name), groq_model(backup))
