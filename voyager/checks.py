"""Check that amounts and option names in the reply come from tool results, not from the model."""
import re
from itertools import combinations

from voyager.plan import AMOUNT, amount, numbers, stay, words

CODES = "inr|usd|eur|gbp|aed|sgd|thb|jpy|aud|cad|chf|lkr|npr|myr|idr|vnd|rs\\.?|us\\$"
SYMBOLS = "₹$€£¥"
MONEY = re.compile(rf"(?:[{SYMBOLS}]|(?<![a-z])(?:{CODES}))\s?{AMOUNT}"
                   rf"|(?<![\w.]){AMOUNT}\s?(?:{CODES}|rupees|dollars|euros|pounds)(?![a-z])", re.I)
TOLERANCE = 0.03  # Rounding such as "about ₹24,000" for 24,380.
BOLD = re.compile(r"\*\*([^*\n]+)\*\*")


def slack(value, known):
    """A figure may be off only by its own rounding: 24,000 by up to 1,000, but 42,399 not at all."""
    unit = 1
    while value and unit < 10**6 and value % (unit * 10) == 0:
        unit *= 10
    return max(1.0, min(unit, TOLERANCE * known))


def stated_amounts(text):
    found = []
    for match in MONEY.finditer(text or ""):
        digits, unit, digits2, unit2 = match.groups()
        found.append((match.group(0).strip(), amount(digits or digits2, unit if digits else unit2)))
    return found


def walk(value, out):
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(float(value))
    elif isinstance(value, dict):
        for item in value.values():
            walk(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            walk(item, out)


def known_amounts(evidence):
    """Numbers the reply may state: tool results, the traveler's own numbers and simple derived values."""
    plan, known = evidence.plan, set()
    walk(plan.model_dump(mode="json"), known)
    walk(evidence.history, known)
    for text in evidence.traveler_text:
        known |= numbers(text)
    groups = [[o.price for o in source.result.options if o.price is not None]
              for source in evidence.catalog.sources.values()]
    prices = {float(p) for group in groups for p in group}
    known |= prices
    headline = {float(min(g)) for g in groups if g} | {float(v["price"]) for v in plan.selected.values()
                                                       if v.get("price") is not None}
    known |= {a + b for a, b in combinations(sorted(headline), 2)}
    b = plan.brief
    party = (b.adults or 1) + len(b.child_ages)
    check_in, check_out = stay(b)
    nights = (check_out - check_in).days if check_in and check_out else 0
    base = set(known)
    for divisor in {party, nights, party * nights} - {0, 1}:
        known |= {v / divisor for v in base}
    if b.budget and b.budget_basis == "person":
        known.add(float(b.budget * party))
    return known


def unknown_names(reply, evidence):
    """Bold names are reserved for options found, so each must be one of them."""
    options = [o for source in evidence.catalog.sources.values() for o in source.result.options]
    if not options:
        return []  # Nothing was searched yet, so bold text is general advice.
    known = [f" {words(' '.join([o.title, *o.details]))} " for o in options]
    known += [f" {words(text)} " for text in evidence.traveler_text]
    names = [name.strip(" :.,-") for name in BOLD.findall(reply)]
    return [name for name in names if words(name) and not any(ch.isdigit() for ch in name)
            and not any(f" {words(name)} " in text for text in known)]


def unsupported(reply, evidence):
    """Amounts and option names in the reply that match nothing the tools returned."""
    amounts = stated_amounts(reply)
    known = known_amounts(evidence) if amounts else set()
    return [text for text, value in amounts
            if not any(abs(value - k) <= slack(value, k) for k in known)] + unknown_names(reply, evidence)
