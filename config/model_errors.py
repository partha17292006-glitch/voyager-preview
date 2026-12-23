"""Common SDK exceptions and safe, user-facing failure details."""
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
    return f"{provider} rate limit reached. Try again shortly."
