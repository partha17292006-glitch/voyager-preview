"""Common SDK exceptions and safe, user-facing failure details."""
import re

import groq
import openai

RATE_LIMITS = (groq.RateLimitError, openai.RateLimitError)
AUTH_ERRORS = (groq.AuthenticationError, openai.AuthenticationError)
CONNECTION_ERRORS = (groq.APIConnectionError, openai.APIConnectionError)
STATUS_ERRORS = (groq.APIStatusError, openai.APIStatusError)
BAD_REQUESTS = (groq.BadRequestError, openai.BadRequestError)


def insufficient_quota(exc):
    if not isinstance(exc, openai.RateLimitError):
        return False
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    blocked = ("insufficient_quota", "credit_balance_exhausted")
    return isinstance(error, dict) and (error.get("code") in blocked or error.get("type") in blocked)


def limit_message(exc):
    if insufficient_quota(exc):
        return "OpenAI API credits or quota exhausted. Check API billing and project limits. ChatGPT Plus is billed separately."
    provider = "OpenAI" if isinstance(exc, openai.RateLimitError) else "Groq"
    text = str(exc)
    # Name the limit and its reset time, never the account details in the provider's message.
    kind = next((label for phrase, label in (("requests per day", "daily request"), ("tokens per day", "daily token"),
                                             ("requests per minute", "per-minute request"),
                                             ("tokens per minute", "per-minute token")) if phrase in text), None)
    wait = re.search(r"try again in ((?:\d+h)?(?:\d+m)?(?:\d+)?)(?:\.\d+)?s?", text)
    when = f"Try again in {wait.group(1) + ('s' if wait.group(1)[-1].isdigit() else '')}." if wait and wait.group(1) else "Try again shortly."
    return f"{provider} {kind} limit reached. {when}" if kind else f"{provider} rate limit reached. {when}"
