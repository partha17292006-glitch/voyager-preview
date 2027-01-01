"""Per-conversation evidence. Display references are local to one result and never global IDs."""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from itertools import combinations

from assistant.contracts import Result
from travel import limits
from travel.models import RouteOption
from voyager.checks import CODES, MONEY, SYMBOLS, slack, stated_amounts
from voyager.plan import amount as number


def rows(result):
    return [o for section in result.sections for o in section.options] + result.routes


SEATS = {  # worst first
    "waiting": "waiting list, not confirmed",
    "unchecked": "fare and seats not checked",
    "unknown": "seats not known, not confirmed",
    "few": "only a few seats left",
    "yes": "seats available",
}


def main_legs(route):
    return [leg for leg in route.legs if leg.mode in ("train", "flight")]


def far_cab(leg):
    """A cab that leaves the city, so the train or flight beside it does not reach that end."""
    return leg.mode == "cab" and (leg.km or 0) >= limits.SAME_CITY_KM


def label(option):
    if not isinstance(option, RouteOption):
        return option.title
    # A result from the travel form has no leg details.
    names = [leg.details[0][:60] if leg.details else f"{leg.mode} {leg.start:%H:%M}" for leg in main_legs(option)]
    if not names:
        return "Cab"
    return " + ".join(names) + " then cab" * far_cab(option.legs[-1])


def directness(route):
    main = main_legs(route)
    if not main:
        return "cab all the way, no train or flight"
    first, last = route.legs[0], route.legs[-1]
    cabs = []
    if far_cab(first):
        cabs.append(f"starts with {first.km:.0f} km by cab to {main[0].start_name}")
    if far_cab(last):
        cabs.append(f"ends at {main[-1].end_name}, then {last.km:.0f} km by cab")
    if changes := len(main) - 1:
        return ", ".join([f"{changes} change{'s' * (changes > 1)}", *cabs])
    return f"not a direct {main[0].mode}: {', '.join(cabs)}" if cabs else f"direct {main[0].mode}"


def seating(route):
    states = {leg.seats for leg in route.legs if leg.mode == "train"}
    if "" in states:  # saved before legs said this; the route's own flags still do
        states = {"waiting" if "Waiting list" in route.labels else "yes" if route.sure else "unknown"}
    worst = next((key for key in SEATS if key in states), None)
    if worst == "yes" and any(text.startswith("RAC") for text in route.labels):
        return "RAC: shared berth"
    return SEATS.get(worst)


def leg_line(leg):
    start, end = leg.start_name[:40], leg.end_name[:40]
    if leg.mode not in ("train", "flight"):
        # it starts where the leg before ends, and reports must stay short
        return f"{leg.mode} {leg.km or 0:.0f} km to {end}, {leg.start:%d %b %H:%M}-{leg.end:%H:%M}"
    name, fare, seat = [*leg.details[:3], "", "", ""][:3]
    text = f"{leg.mode} {name[:60]}: {start} {leg.start:%d %b %H:%M} to {end} {leg.end:%d %b %H:%M}"
    if fare:
        text += f", {fare}"
    if words := SEATS.get(leg.seats):
        if leg.seats == "unchecked" and fare:  # the fare part already says it was not checked
            words = "seats not checked"
        elif seat and (leg.seats in ("waiting", "few") or seat.startswith("RAC")):
            words += f" ({seat[:30]})"
        text += f", {words}"
    return text


def amount(option):
    if isinstance(option, RouteOption):
        if option.low is None or option.high is None:
            return None
        return f"INR {option.low:,}" + (f"–{option.high:,}" if option.high != option.low else "")
    if option.price is not None:
        return f"{option.currency} {Decimal(str(option.price)).normalize():,f}"
    return None


def summary(option):
    if isinstance(option, RouteOption):
        data = dict(
            title=label(option),
            modes=option.kind,
            minutes=option.minutes,
            price=amount(option),
            direct=directness(option),
        )
        if seats := seating(option):
            data["seats"] = seats
        data["legs"] = [leg_line(leg) for leg in option.legs if leg.minutes]
        return data
    data = {"title": option.title[:180]}
    if amount(option):
        data["price"] = amount(option)
    data.update(
        option.model_dump(
            mode="json",
            exclude_none=True,
            include={
                "rating",
                "reviews",
                "stops",
                "cabin",
                "departure",
                "arrival",
                "return_departure",
                "return_arrival",
                "duration_minutes",
                "tax_inclusive",
                "free_cancellation",
                "quoted_at",
                "hotel_class",
                "price_text",
            },
        )
    )
    if getattr(option, "amenities", None):
        data["amenities"] = [a[:50] for a in option.amenities[:5]]
    data["details"] = [s[:80] for s in option.details[:2] if s]
    if getattr(option, "operating_hours", None):
        data["hours"] = option.operating_hours
    return data


def shorten(value, maximum=600):
    encoded = json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    return value if len(encoded) <= maximum else encoded[:maximum] + "…"


def order(result, sort):
    if sort == "easiest":
        from travel.combine import night_cab

        result.routes.sort(
            key=lambda route: (
                not route.sure,
                sum(leg.mode in ("train", "flight") for leg in route.legs),
                night_cab(route.legs),
                route.minutes,
            )
        )
        return
    if sort == "duration":
        rank = lambda o: getattr(o, "duration_minutes", None) or getattr(o, "minutes", None)
    elif sort == "rating":
        rank = lambda o: -(getattr(o, "rating", 0) or 0)
    elif sort == "price":
        rank = lambda o: o.high if isinstance(o, RouteOption) else o.price
    else:
        return
    for group in [result.routes, *(s.options for s in result.sections if not s.days)]:
        group.sort(key=lambda o: (rank(o) is None, rank(o)))


def visible(result, limit):
    view = result.model_copy(deep=True)
    for section in view.sections:
        count = len(section.options)
        if section.days:
            indexed = {o.id: o for o in section.options}
            section.options = [indexed[k] for day in section.days for k in day.activity_ids if k in indexed]
            unscheduled = {item["id"] for item in result.facts.get("unscheduled", [])}
            section.options.extend(o for k, o in indexed.items() if k in unscheduled)
        elif limit and count > limit:
            section.total_matches = count
            section.options = section.options[:limit]
    if limit:
        view.routes = view.routes[:limit]
    return view


class Catalog:
    def __init__(self, saved):
        self.entries = {
            k: dict(v, tool="itinerary") if v["tool"] == "places" else v
            for k, v in saved.get("entries", {}).items()
        }
        self.seq = saved.get("seq", 0)

    def save(self):
        # A question or a failure has nothing to refer back to and must not push out real results.
        kept = [(k, v) for k, v in self.entries.items() if v["data"]["status"] not in ("needs_input", "error")]
        return {"seq": self.seq, "entries": dict(kept[-8:])}

    def add(self, tool, result, signature="", limit=None, stamp=None):
        self.seq += 1
        ref = f"r{self.seq}"
        self.entries[ref] = dict(
            tool="itinerary" if tool == "places" else tool,
            data=result.model_dump(mode="json"),
            key=signature,
            limit=limit,
            at=stamp or datetime.now(timezone.utc).isoformat(),
        )
        return ref

    def read(self, ref, displayed=False):
        record = self.entries[ref]
        result = Result.model_validate(record["data"])
        return visible(result, record["limit"]) if displayed else result

    def option(self, key):
        ref, _, number = key.partition(".")
        if not number.isascii() or not number.isdigit() or len(number) > 4 or not 0 < int(number) <= 1000:
            raise KeyError(key)
        try:
            return rows(self.read(ref, True))[int(number) - 1]
        except IndexError:
            raise KeyError(key) from None

    def previous(self, source, refs):
        if not refs:
            return self.read(source) if source else None
        selected = [self.option(r) for r in refs]
        if source and any(r.split(".")[0] != source for r in refs):
            raise KeyError(source)
        result = self.read(refs[0].split(".")[0])
        result.routes = [o for o in selected if isinstance(o, RouteOption)]
        sections = []
        for kind in dict.fromkeys(o.kind for o in selected if not isinstance(o, RouteOption)):
            group = [o for o in selected if o.kind == kind]
            from schemas.planner import SectionResult

            sections.append(SectionResult(section=kind, status="ok", options=group))
        result.sections = sections
        return result

    def preview(self, ref, n=5, old=False):
        record = self.entries[ref]
        view = self.read(ref, True)
        shown = rows(view)
        # A drafted plan is changed stop by stop, so the model must see every one.
        n = max(n, min(12, sum(len(d.activity_ids) for s in view.sections for d in s.days)))
        ids = {o.id: f"{ref}.{i}" for i, o in enumerate(shown[:n], 1) if hasattr(o, "id")}
        return dict(
            source_ref=ref,
            tool=record["tool"],
            status=view.status,
            as_of=record["at"],
            message=view.message[:500],
            # Web guide links are for the UI. Keep their URLs out of the model context. An old result's
            # edit preview names stops (s1) of the day shared then, so it is not offered again.
            facts=shorten(
                {k: v for k, v in view.facts.items() if k != "links" and not (old and k == "preview")}
                if record["tool"] == "itinerary"
                else view.facts
            ),
            shown=len(shown),
            total=len(rows(self.read(ref))),
            options={f"{ref}.{i}": summary(o) for i, o in enumerate(shown[:n], 1)},
            days=[
                dict(
                    day=d.day,
                    on=str(d.on_date or ""),
                    visits=[
                        {
                            "option": ids.get(v.activity_id),
                            "start": v.start,
                            "end": v.end,
                            "provisional": v.provisional,
                        }
                        for v in d.visits[:12]
                    ],
                )
                for s in view.sections
                for d in s.days[:14]
            ],
        )


REF = re.compile(r"\[(r\d+(?:\.\d+)?|s\d+)(\.[a-z]+)?\]")
BARE = re.compile(r"(?<![\w\[.])(r\d+\.\d+|s\d+)(?:\.price)?(?![\w\]]|\.\w)")
# The model also writes [ w1 ], [w1, w2], 【w1】 and (s1).
LOOSE = re.compile(r"([\[【(])\s*((?:[rws]\d[\w.]*)(?:\s*[,;]\s*[rws]\d[\w.]*)*)\s*[\]】)]")
# A place marker, [Name | Area | w1], with or without its brackets.
MARKER = (
    r"(\[|\*\*|^(?:[ \t]*(?:[-*]|\d+[.)])\s+)?)"
    r"([^\[\]|\n*]{1,150})\|([^\[\]|\n*]{1,150})\|[ \t\u202f\u00a0]*"
    r"\[?(%s)\b\]?\]?(\*\*)?"
)
# The model also writes one for a place it already has a result for.
KNOWN = re.compile(MARKER % r"r\d+\.\d+", re.MULTILINE)
# A tool's question as the model asks it, [q1: words], or a bare [q1] that sets it aside.
ASKED = re.compile(r"([ \t]*)[\[【［]\s*[qQ](\d+)\s*(?:[:：]((?:[^\[\]【】［］]|\[[^\[\]\n]*\])*))?[\]】］]")
UNCLOSED = re.compile(r"[\[【［]\s*[qQ](\d+)\s*[:：][ \t]*(?=([^\n]*))")
CURRENCY = re.compile(rf"(?:[{SYMBOLS}]|(?<![a-z])(?:{CODES}))\s*$", re.I)


def named_ref(value):
    """The result a "Name | Area | r1.2" or bare "r1.2" selection points at, or None."""
    value = value.strip()
    if m := KNOWN.fullmatch(value):
        return m[4]
    m = re.fullmatch(r"\[?(r\d+\.\d+)\]?", value)
    return m and m[1]


def tidy(text):
    """Write every reference the one way the rest of the code reads it."""

    def plain(m):
        refs = re.split(r"\s*[,;]\s*", m[2])
        if m[1] == "(" and refs[0][0] != "w":  # names keep their parentheses, citations need none
            return "(" + ", ".join(f"[{ref}]" for ref in refs) + ")"
        return "".join(f"[{ref}]" for ref in refs)

    text = KNOWN.sub(lambda m: f"{m[1].strip('[')}{m[2].strip()} [{m[4]}]{m[5] or ''}", text)
    return LOOSE.sub(plain, text)


def asked(text, ids):
    """Unwrap question markers. Returns (text, {id: the words asked, "" for a bare marker})."""
    words = {}

    def heard(ident, said):
        words[ident] = words.get(ident) or said.strip()

    def closed(m):
        said = (m[3] or "").strip()
        if (ident := int(m[2])) in ids:
            heard(ident, said)
        elif not said:
            return m[0]
        return m[1] + said if said else ""  # a bare marker takes the space before it along

    def unclosed(m):
        if (ident := int(m[1])) in ids:
            heard(ident, m[2])
        return ""

    return UNCLOSED.sub(unclosed, ASKED.sub(closed, text)), words


def prose(text):
    """A marker without its source, such as Taj Mahal | Agra, reads as a phrase. Tables keep their bars."""
    # shortcut: a reply with any table is left alone. Read it line by line if bars show up beside tables.
    if re.search(r"^[ \t]*\||-[ \t]*\|[ \t]*:?-", text, re.MULTILINE):
        return text
    return re.sub(r"(?<=\S)[ \t]*\|[ \t]*(?=\S)", ", ", text)


def figures(option):
    """Every amount this row itself states."""
    if isinstance(option, RouteOption):
        values = [option.low, option.high, *(v for leg in option.legs for v in (leg.low, leg.high))]
        notes = [*option.labels, *(d for leg in option.legs for d in leg.details)]
    else:
        values = [option.price]
        notes = [getattr(option, "price_text", None) or "", *option.details]
    return [float(v) for v in values if v is not None] + [v for _, v in stated_amounts(" ".join(notes))]


def grounded(text, catalog, allowed, *, known=(), items=None):
    """Keep the model's words. Resolve references, check amounts. Returns (text, anything unchecked)."""
    table = {}
    for ref in sorted(allowed):
        table.update({f"{ref}.{i}": o for i, o in enumerate(rows(catalog.read(ref, True)), 1)})
    # A known reference without its brackets, such as "after s2".
    text = BARE.sub(lambda m: f"[{m[0]}]" if m[1] in table or m[1] in (items or {}) else m[0], text)
    identity = {key: (label(o), amount(o)) for key, o in table.items()}
    values = {key: figures(o) for key, o in table.items()}
    titles = {}
    for key, option in table.items():
        if label(option) != "Cab":  # an everyday word, not the name of a row
            titles.setdefault(label(option).casefold(), set()).add(key)
    # A per-person fare is one leg's, so it matches no row's total and may be in several rows.
    fares = [
        value
        for o in table.values()
        if isinstance(o, RouteOption)
        for leg in o.legs
        for _, value in stated_amounts(" ".join(leg.details))
    ]
    unverified = False

    def check(line):
        nonlocal unverified
        refs = list(REF.finditer(line))
        names = [(m.start(), m.end(), {m[1]}) for m in refs if not m[2] and m[1] in table]
        for title in sorted(filter(None, titles), key=len, reverse=True):
            for m in re.finditer(rf"(?<!\w){re.escape(title)}(?!\w)", line, re.I):
                if not any(m.start() < end and start < m.end() for start, end, _ in names):
                    names.append((m.start(), m.end(), titles[title]))
        names.sort(key=lambda name: name[0])

        def beside(start, end):
            """The row named in brackets right after, else last before, else first after."""
            # shortcut: position decides, not grammar. A wrong guess only adds the true row's name.
            after = [n for n in names if n[0] >= end]
            if after and re.fullmatch(r"\s*\(\s*", line[end : after[0][0]]):
                return after[0][2]
            before = [n for n in names if n[1] <= start]
            return before[-1][2] if before else after[0][2] if after else set()

        # "A is 1,100 cheaper than B": the sum or difference of two rows named here is arithmetic, not a claim.
        first = {identity[k]: values[k][0] for _, _, keys in names for k in keys if amount(table[k])}
        derived = [v for a, b in combinations(first.values(), 2) for v in (a + b, abs(a - b))]
        edits = []
        for m in refs:
            key, field = m[1], m[2]
            found = (items or {}).get(key) if key.startswith("s") else table.get(key)
            if found is None or field not in (None, ".price") or (field and key.startswith("s")):
                edits.append((m.start(), m.end(), "\0"))
                unverified = True
            elif not field:
                name, start, end = found if key.startswith("s") else label(found), m.start(), m.end()
                said, title = (re.sub(r"[\s*_(]+$", "", t).replace("’", "'").casefold() for t in (line[:start], name))
                if said.endswith(title) or (
                    title in said and (said.endswith((".", "!", "?", "।")) or not line[end:].strip(" .*)"))
                ):
                    # "**Fort** [r1.1]" and "**Fort** is quiet [r1.1]" already name it
                    if line[:start].endswith("(") and line[end:].startswith(")"):
                        start, end = start - 1, end + 1
                    name = "\0"
                edits.append((start, end, name))
            else:
                price = amount(found) or "price unavailable"
                if identity[key] not in {identity[k] for k in beside(m.start(), m.end())}:
                    price += f" ({label(found)})"
                typed = CURRENCY.search(line[: m.start()])  # the price already states its currency
                edits.append((typed.start() if typed else m.start(), m.end(), price))
        # shortcut: numbers are compared, not currencies. Convert here if prices are ever quoted in two.
        for m in MONEY.finditer(line):
            digits, unit, digits2, unit2 = m.groups()
            value = number(digits or digits2, unit if digits else unit2)
            end = m.start() + len(m[0].rstrip())

            def matches(amounts):
                return any(abs(value - k) <= slack(value, k) for k in amounts)

            near = beside(m.start(), end)
            if matches(known) or matches(derived) or any(matches(values[k]) for k in near) or (
                not near and matches(fares)
            ):
                continue
            others = {identity[k] for k in table if matches(values[k])}
            if len(others) == 1:
                edits.append((end, end, f" ({next(iter(others))[0]})"))
            else:
                unverified = True
                # Hide it only where it would contradict the card it sits beside.
                if any(amount(table[k]) for k in near):
                    edits.append((m.start(), end, "…"))
        # Right to left, so earlier positions stay valid and inserted amounts are never rechecked.
        for start, end, new in sorted(edits, reverse=True):
            line = line[:start] + new + line[end:]
        if "\0" in line:
            line = re.sub(r"^(\s*)(?:\0 *)+", r"\1", line)
            line = re.sub(r" *\0(?=[\s.,;:!?)|]|$)", "", line).replace("\0", "")
        return line

    return "\n".join(map(check, text.split("\n"))), unverified
