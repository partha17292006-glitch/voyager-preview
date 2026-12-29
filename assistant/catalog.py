"""Per-conversation evidence. Display references are local to one result and never global IDs."""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal

from assistant.contracts import Result
from travel.models import RouteOption
from voyager.checks import stated_amounts


def rows(result):
    return [o for section in result.sections for o in section.options] + result.routes


def label(option):
    if isinstance(option, RouteOption):
        return option.kind + " journey"
    return option.title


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
        return dict(
            modes=option.kind,
            minutes=option.minutes,
            start=option.start.isoformat(),
            end=option.end.isoformat(),
            price=amount(option),
            sure=option.sure,
        )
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
    key = (sort or "").lower()
    if key == "easiest":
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
    if key in ("fastest", "duration", "quickest"):
        rank = lambda o: getattr(o, "duration_minutes", None) or getattr(o, "minutes", None)
    elif key in ("rating", "top rated", "highest rated"):
        rank = lambda o: -(getattr(o, "rating", 0) or 0)
    elif key in ("cheapest", "price", "lowest"):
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

    def preview(self, ref, n=5):
        record = self.entries[ref]
        view = self.read(ref, True)
        shown = rows(view)
        ids = {o.id: f"{ref}.{i}" for i, o in enumerate(shown[:n], 1) if hasattr(o, "id")}
        return dict(
            source_ref=ref,
            tool=record["tool"],
            status=view.status,
            as_of=record["at"],
            message=view.message[:260],
            # Web guide links are for the UI. Keep their URLs out of the model context.
            facts=shorten(
                {k: v for k, v in view.facts.items() if k != "links"}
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
                        for v in d.visits[:5]
                    ],
                )
                for s in view.sections
                for d in s.days[:5]
            ],
        )


REF = re.compile(r"\[(r\d+\.\d+)(\.price)?\]")


def grounded(text, catalog, allowed, *, require_from=()):
    """Human prose contains references. Amounts come only from the corresponding row."""
    fallback = "Check the verified details on the cards below."
    if require_from and not any(
        not match[2] and match[1].partition(".")[0] in require_from for match in REF.finditer(text)
    ):
        return "The cards below show the places I found. I can narrow them down by area or interest."
    if stated_amounts(text):
        return fallback if allowed else "I couldn't verify that price. Please check a dated quote."
    named = None

    def expand(match):
        nonlocal named
        key = match[1]
        if key.split(".")[0] not in allowed:
            raise KeyError(key)
        option = catalog.option(key)
        if not match[2]:
            named = key
            return label(option)
        if named != key:
            raise KeyError(key)
        named = None
        return amount(option) or "price unavailable"

    try:
        return REF.sub(expand, text)
    except KeyError:
        return fallback
