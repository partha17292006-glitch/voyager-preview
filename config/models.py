"""One model provider per deployment. Only while Groq is rate limited may a request go to NVIDIA, if a key is set."""
import logging
import os
import re
from time import monotonic

import groq
import openai
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
# Groq limits each model separately, so a smaller model from the same provider adds capacity.
DEFAULT_GROQ_FALLBACK = "openai/gpt-oss-20b"
DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
log = logging.getLogger(__name__)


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
    """Send a call to the fallback model while the main model is rate limited, then return to the main one.
    `last` answers when the fallback itself fails."""

    def __init__(self, primary, fallback, state=None, last=None):
        self.primary, self.fallback, self.last = primary, fallback, last
        self.state = state if state is not None else {"until": 0.0}
        self.kwargs = getattr(primary, "kwargs", {})

    def __getattr__(self, name):  # model_name and other details describe the main model
        return getattr(self.primary, name)

    def _both(self, method, /, *args, **kwargs):  # positional-only: structured output has its own `method`
        return FallbackModel(getattr(self.primary, method)(*args, **kwargs),
                             getattr(self.fallback, method)(*args, **kwargs), self.state,
                             self.last and getattr(self.last, method)(*args, **kwargs))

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
                self.state["limit"] = exc
                self.state["until"] = monotonic() + retry_seconds(exc)  # skip the main model until it resets
        try:
            return self.fallback.invoke(*args, **kwargs)
        except openai.APIError as exc:  # only NVIDIA raises these here
            if getattr(exc, "code", None) == "tool_use_failed":
                raise  # the supervisor corrects a rejected tool request
            # The traveler is told what is still true without a backup: Groq's limit. Never provider text.
            log.warning("NVIDIA fallback failed: %s, status %s", type(exc).__name__, getattr(exc, "status_code", None))
            if self.last:
                try:
                    return self.last.invoke(*args, **kwargs)
                except (groq.RateLimitError, groq.APIConnectionError, groq.InternalServerError):
                    pass
            # shortcut: the reset time is as first reported, so it can overstate. Recompute it if travelers notice.
            raise self.state["limit"].with_traceback(None) from exc


def nvidia_model(key):
    model = ChatOpenAI(model=os.getenv("NVIDIA_MODEL", "").strip() or DEFAULT_NVIDIA_MODEL, api_key=key,
                       base_url=NVIDIA_URL, temperature=0, use_responses_api=False,
                       timeout=30, max_retries=0)  # the slowest live reply took 12 s and a chat turn has 65
    # Both libraries fill these from OpenAI's environment variables, which are not NVIDIA's to see.
    for client in (model.root_client, model.root_async_client):
        client.organization = client.project = None
        client._custom_headers = {}
    return model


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

    if backup.lower() in ("", "off", "none"):
        return groq_model(name)
    if nvidia_key := os.getenv("NVIDIA_API_KEY", "").strip():
        last = groq_model(backup) if backup != name else None
        return FallbackModel(groq_model(name), nvidia_model(nvidia_key), last=last)
    if backup == name:
        return groq_model(name)
    return FallbackModel(groq_model(name), groq_model(backup))
