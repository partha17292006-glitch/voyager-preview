"""Resolve conversational calendar instructions against this turn and saved trip dates."""
from calendar import monthrange
from datetime import date, timedelta
from difflib import get_close_matches
from typing import get_args

from schemas.planner import DateField, DateInstruction, TurnUpdate

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DATE_FIELDS = get_args(DateField)


def shift(anchor: date, rule: DateInstruction) -> date:
    if rule.unit == "days":
        return anchor + timedelta(days=rule.value)
    if rule.unit == "weeks":
        return anchor + timedelta(weeks=rule.value)
    if rule.unit == "months":
        year, month = divmod(anchor.year * 12 + anchor.month - 1 + rule.value, 12)
        month += 1
        return date(year, month, min(anchor.day, monthrange(year, month)[1]))
    if rule.value != 1:
        raise ValueError("Expected the next weekday")
    distance = (WEEKDAYS.index(rule.unit) - anchor.weekday()) % 7
    return anchor + timedelta(days=distance or 7)


NUMBER_WORDS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()


def quantity(count, unit):
    # Only fuzzy-match the time unit beside a number, never place names or the whole message.
    if count in NUMBER_WORDS:
        value = NUMBER_WORDS.index(count)
    elif count.isdecimal() and len(count) <= 3:
        value = int(count)
    else:
        return None
    matched = get_close_matches(unit, ["day", "days", "week", "weeks", "month", "months"], n=1, cutoff=0.82)
    return (value, matched[0].rstrip("s") + "s") if matched else None


def local_dates(prompt, state, sections):
    """Fast path for a complete short date answer. Richer requests go to the supervisor."""
    words = prompt.casefold().strip(" .?!").split()
    prior = state.get("trip", {})
    if "flight" in sections:
        if state.get("pending") and prior.get("departure_date"):
            return []
        target = "departure_date"
    elif "hotel" in sections and not (state.get("pending") and prior.get("check_in_date")):
        target = "check_in_date"
    else:
        return []
    if words and words[0] in ("fly", "leave", "depart") and target == "departure_date":
        words = words[1:]
    if words in (["tomorrow"], ["tmrw"], ["day", "after", "tomorrow"]):
        return [DateInstruction(target=target, reference="today", value=2 if len(words) == 3 else 1, unit="days")]
    if len(words) not in (3, 8):
        return []
    prefix, count, unit = words[:3]
    if prefix != "in" and not get_close_matches(prefix, ["after"], cutoff=0.81):
        return []
    first = quantity(count, unit)
    if not first:
        return []
    rules = [DateInstruction(target=target, reference="today", value=first[0], unit=first[1])]
    if len(words) == 8:
        join, verb, count, unit, suffix = words[3:]
        second = quantity(count, unit)
        if (target != "departure_date" or join != "and" or not second
                or not get_close_matches(verb, ["return"], cutoff=0.81)
                or not get_close_matches(suffix, ["later"], cutoff=0.81)):
            return []
        rules.append(DateInstruction(target="return_date", reference=target, value=second[0], unit=second[1]))
    return rules


def stated_duration(prompt: str) -> int | None:
    """A duration introduced by 'for' counts calendar days, not elapsed days to a return."""
    words = [word.strip(".,!?") for word in prompt.casefold().split()]
    lengths = []
    for prep, count, unit in zip(words, words[1:], words[2:]):
        if prep == "for" and (period := quantity(count, unit)) and period[1] in ("days", "weeks"):
            lengths.append(period[0] * (7 if period[1] == "weeks" else 1))
    return lengths[0] if len(lengths) == 1 else None


def resolve_dates(turn: TurnUpdate, state: dict, prompt: str = ""):
    scope = turn.sections or state.get("pending") or state.get("last_requested", [])
    saved = {} if turn.new_trip else state.get("trip", {})
    changes = turn.changes
    rules = turn.relative_dates
    if prompt and not turn.date_question:
        clause, _, rest = prompt.partition(".")
        local = local_dates(clause, state, scope)
        if local and (not rest.strip() or not rules):
            rules = local
            if not rest.strip() or changes.days == local[0].value:
                changes.days = None
            if not rest.strip():
                changes.nights = None
                for key in DATE_FIELDS:
                    setattr(changes, key, None)
    # Only override a suspected return offset. A duration elsewhere in a
    # multi-part request may describe one stop, a stay or an activity.
    length = stated_duration(prompt) if any(r.target == "return_date" for r in rules) else None
    if length and not turn.date_question and "flight" in scope and changes.days in (None, length):
        inferred = [r for r in rules if r.target == "return_date" and r.reference == "departure_date"
                    and r.unit in ("days", "weeks") and r.value * (7 if r.unit == "weeks" else 1) == length]
        if inferred:
            if {"return", "back", "later"} & set(prompt.casefold().split()):
                turn.date_question = "Should the return be on the last trip day or one day later?"
            else:
                changes.days = length
                rules = [r for r in rules if r not in inferred]
                changes.return_date = None
                if "round" not in prompt.casefold():
                    changes.trip_type = None
    # Keep the effective instructions available to the workflow inspector.
    turn.relative_dates = rules
    if not rules and not turn.date_question:
        return

    remaining = {item.target: item for item in rules}
    if len(remaining) != len(rules):
        turn.date_question = "Which single date should I use for each part of your trip?"
    # Keep the update atomic. A missing reference must never silently reuse a
    # guessed target date or start a provider search.
    resolved = {key: getattr(changes, key) for key in DATE_FIELDS}
    try:
        while remaining and not turn.date_question:
            for target, rule in list(remaining.items()):
                ref = rule.reference
                if ref == "today":
                    anchor = state["today"]
                elif ref == target:
                    anchor = saved.get(ref)  # e.g. move my departure two days later
                elif ref in remaining:
                    continue
                else:
                    anchor = resolved[ref] or saved.get(ref)
                if not anchor:
                    turn.date_question = f"What {ref.replace('_', ' ')} should I count from?"
                    break
                resolved[target] = shift(date.fromisoformat(anchor), rule).isoformat()
                del remaining[target]
                break
            else:
                turn.date_question = "Which date should I use as the starting point?"
    except (ValueError, OverflowError):
        turn.date_question = "Please give the exact travel dates so I can check them."

    if turn.date_question:
        # Do not accidentally clear a saved return date via a guessed one-way trip.
        changes.trip_type = None
    for key in DATE_FIELDS:
        setattr(changes, key, None if turn.date_question else resolved[key])
    if not turn.date_question and changes.return_date:
        changes.trip_type = "round_trip"
