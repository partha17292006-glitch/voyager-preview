import logging
import re
from datetime import UTC, datetime

from config.model_errors import CONNECTION_ERRORS, STATUS_ERRORS, insufficient_quota
from config.models import provider_name
from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from schemas.planner import SECTION_NAMES, Option, Section, SectionResult
from providers.provider import ProviderError

logger = logging.getLogger(__name__)


def rank_matches(option: Option, preferences: str | None) -> int:
    """Literal evidence only. The supervisor evaluates nuanced preferences against result rows."""
    if not preferences:
        return 0
    # Never reward a word lifted from an exclusion such as "avoid museums".
    phrase = preferences.strip().casefold()
    evidence = [option.title, *option.details, *getattr(option, "amenities", [])]
    return int(bool(phrase) and any(
        re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", value.casefold()) for value in evidence
    ))


def unique_options(options: list, limit: int) -> list:
    seen = set()
    result = []
    for option in options:
        if option.id in seen:
            continue
        seen.add(option.id)
        result.append(option)
        if len(result) == limit:
            break
    return result


def run_worker(section: Section, worker, work: dict) -> dict:
    reason = None
    try:
        return worker(work).model_dump(mode="json")
    except ProviderError as exc:
        provider, retryable, reason = str(exc), exc.retryable, getattr(exc, "message", None)
    except (*CONNECTION_ERRORS, TimeoutError):
        provider, retryable = "search or model provider", True
    except STATUS_ERRORS as exc:
        provider = provider_name()
        retryable = not insufficient_quota(exc) and exc.status_code in {408, 429, 500, 502, 503, 504}
    except (OutputParserException, ValidationError):
        provider, retryable = "model response", True
    logger.warning("%s worker failed via %s", section, provider)
    message = reason or f"The {SECTION_NAMES[section]} lookup is temporarily unavailable." if retryable else (
        f"The {SECTION_NAMES[section]} provider could not complete this search."
    )
    return SectionResult(
        section=section, status="error", message=message, retryable=retryable,
        fetched_at=datetime.now(UTC),
    ).model_dump(mode="json")
