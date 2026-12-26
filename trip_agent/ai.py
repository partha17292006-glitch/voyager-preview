"""One model question with a JSON answer: a time limit, a few retries and repairs, and safe failures."""
import json
import logging
import os
import re
from time import monotonic, sleep

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.utils.json import parse_json_markdown
from pydantic import ValidationError

from config.model_errors import (AUTH_ERRORS, CONNECTION_ERRORS, RATE_LIMITS, STATUS_ERRORS,
                                 insufficient_quota)
from config.models import retry_seconds
from core.capacity import ModelBudgetExceeded

LONGEST_CALL = 30  # seconds. Answers take 2 to 20, and a stalled call is better asked again
SPARE = 2          # kept back so the caller can still finish
SHORTEST = 8       # less time than this is not worth a call
WAITS = (1, 3)     # before each retry of a temporary error
LONGEST_WAIT = 45  # a per-minute limit is worth waiting for. An unknown wait counts as 60, a daily one is longer
REPAIRS = 2
log = logging.getLogger(__name__)
PROVIDER_ERRORS = CONNECTION_ERRORS + STATUS_ERRORS


class AIFailed(Exception):
    """The message is safe to show a traveler. `calls` is the number of model calls used."""

    def __init__(self, reason, calls=0):
        super().__init__(reason)
        self.calls = calls


def pause(seconds):
    sleep(seconds)


def ask(model, system, payload, schema, check, deadline, settle=None, repairs=REPAIRS, longest=LONGEST_CALL):
    """Return (value, calls). `check(value)` lists problems; `settle(value, problems)` repairs the last readable one."""
    rules = (f"{system}\n\nThe answer must match this JSON schema:\n{json.dumps(schema.model_json_schema())}"
             "\n\nReply with one JSON object only, on one line without indentation.")
    question = [SystemMessage(rules), HumanMessage(json.dumps(payload, ensure_ascii=False))]
    messages, calls, readable, last = question, 0, None, None
    for repair in range(repairs + 1):
        try:
            reply, calls = _send(model, messages, deadline, calls, longest)
        except AIFailed as exc:
            if settle and readable:
                return settle(*readable), exc.calls
            raise
        text = _text(reply.content)
        cut = (reply.response_metadata or {}).get("finish_reason") == "length"
        if cut:
            value, problems = None, ["The answer was cut off. Write a much shorter one."]
        else:
            value, problems = _read(text, schema)
        if value is not None:
            problems = check(value)
            if not problems:
                return value, calls
            readable = value, problems
        if text == last:  # it will not change its mind, and asking again only costs time
            break
        last = text
        if repair < repairs:
            messages = question + [AIMessage("(cut off)" if cut or not text else text), HumanMessage(
                "Fix these problems and reply with the whole JSON object again:\n- " + "\n- ".join(problems))]
    if settle and readable:
        return settle(*readable), calls
    raise AIFailed("The AI did not give a usable answer.", calls)


def _send(model, messages, deadline, calls, longest=LONGEST_CALL):
    """One message to the model, retried only for temporary provider errors."""
    for wait in (*WAITS, None):
        left = deadline - monotonic()
        if left < SHORTEST:
            raise AIFailed("There was not enough time left to ask the AI.", calls)
        options = {"timeout": min(longest, left - SPARE)}
        if os.getenv("OPENAI_BASE_URL", "").strip():
            options["temperature"] = 0
            # Open models on such servers can think for minutes. Code checks the answer, so they reply at once.
            options["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        try:
            return model.bind(**options).invoke(messages), calls + 1
        except ModelBudgetExceeded as exc:
            raise AIFailed("The model usage limit was reached. Please try again later.", calls) from exc
        except PROVIDER_ERRORS as exc:
            calls += 1
            reason, delay = _failure(exc, wait)
            # Never the provider's own text: it can hold a key or an account number.
            log.warning("AI call failed: %s, status %s", type(exc).__name__, getattr(exc, "status_code", None))
            if delay is None or deadline - monotonic() - delay < SHORTEST:
                raise AIFailed(reason, calls) from exc
            pause(delay)


def _failure(exc, wait):
    """A safe reason, and the seconds to wait before retrying (None means give up)."""
    if isinstance(exc, AUTH_ERRORS):
        return "The AI service rejected its access key.", None
    if isinstance(exc, RATE_LIMITS):
        if insufficient_quota(exc):
            return "The AI service has no credit left.", None
        asked = retry_seconds(exc)
        return "The AI service is at its rate limit.", asked if wait and asked <= LONGEST_WAIT else None
    status = getattr(exc, "status_code", None)  # connection errors have none
    if status is None or status in (408, 429) or status >= 500:
        return "The AI service is not responding.", wait
    return "The AI service could not handle the request.", None


def _text(content):
    if isinstance(content, list):
        content = "".join(part if isinstance(part, str) else
                          part.get("text", "") if part.get("type") == "text" else "" for part in content)
    return re.sub(r"<think>.*?</think>", "", content or "", flags=re.DOTALL).strip()


def _read(text, schema):
    """Return (value, []) or (None, problems)."""
    try:
        try:  # the first whole object, whatever stands before or after it
            data = json.JSONDecoder().raw_decode(text, max(text.find("{"), 0))[0]
        except ValueError:
            data = parse_json_markdown(text)
        return schema.model_validate(data), []
    except ValidationError as exc:
        return None, [f"{'.'.join(map(str, error['loc'])) or 'answer'}: {error['msg']}"
                      for error in exc.errors()[:10]]
    except ValueError:
        return None, ["The answer was not valid JSON. Reply with one JSON object only."]
