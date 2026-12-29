"""Measure the chat assistant: the configured model, simulated travel providers. It changes no behaviour.

python -m evaluation.assistant_run --case 1 2 --wordings 2 --questions --pause 45 [--out FILE] uses model quota only.
"""
import argparse
import json
import os
import re
import secrets
import sys
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from time import perf_counter, sleep
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from dotenv import load_dotenv

from assistant import discovery
from assistant.dispatch import Turn
from assistant.enrichment import PICK, Enrichment, mentions
from assistant.web_search import Research
from config.model_errors import CONNECTION_ERRORS, RATE_LIMITS, STATUS_ERRORS, limit_message
from config.models import make_model
from evaluation.assistant_cases import CASES, TIMEZONE, TODAY, Observation, compare
from evaluation.benchmark import offline
from providers.provider import ProviderError

# Cases that start from an empty chat, so no earlier cards or shared day must be set up.
ELIGIBLE = (1, 2, 3, 8, 12, 14, 18, 31, 32)

# Open questions that match no case. A person reads and judges these; nothing here is scored.
QUESTIONS = (
    "I hold an Indian passport. What visa papers should I get ready for a holiday in Japan?",
    "Is it sensible to travel around Kerala during the monsoon?",
    "What should I pack for a week in Ladakh in June?",
    "I'm taking my 72 year old mother to Varanasi. How do I keep the trip comfortable for them?",
    "गोवा में कौन-सा स्थानीय खाना ज़रूर चखना चाहिए?",
    "Is Delhi safe for a woman travelling alone at night?",
    "How much should I tip a houseboat crew in Alleppey?",  # the simulated web has nothing on this
    "Jaipur in March for three days: what's the weather like, what should I wear, and is one day enough for Amber Fort?",
)

LEAKED = re.compile(r"\[\s*[wrs]\d+|\|\s*w\d+|【")

# ---- Simulated providers. Test data only: product code never refers to any of it.

# aliases -> city, state, sights (English name, local name, lat, lon)
PLACES = {
    ("delhi", "new delhi", "दिल्ली", "नई दिल्ली", "dilli", "delih"): ("Delhi", "Delhi", 28.65195, 77.23149, (
        ("Red Fort", "लाल क़िला", 28.6562, 77.2410), ("Qutub Minar", "कुतुब मीनार", 28.5245, 77.1855),
        ("Humayun's Tomb", "हुमायूँ का मकबरा", 28.5933, 77.2507), ("India Gate", "इंडिया गेट", 28.6129, 77.2295),
        ("Lotus Temple", "लोटस टेंपल", 28.5535, 77.2588), ("Akshardham", "अक्षरधाम", 28.6127, 77.2773))),
    ("jaipur", "जयपुर"): ("Jaipur", "Rajasthan", 26.91962, 75.78781, (
        ("Amber Fort", "आमेर क़िला", 26.9855, 75.8513), ("Hawa Mahal", "हवा महल", 26.9239, 75.8267),
        ("City Palace", "सिटी पैलेस", 26.9258, 75.8237), ("Jantar Mantar", "जंतर मंतर", 26.9247, 75.8245))),
    ("mumbai", "bombay", "मुंबई"): ("Mumbai", "Maharashtra", 19.07283, 72.88261, ()),
    ("shillong", "meghalaya", "मेघालय", "शिलांग"): ("Shillong", "Meghalaya", 25.56892, 91.88313, ()),
}
HOTELS = (("Lake View Stay", "Bani Park", 26.9300, 75.7900), ("Garden Haveli", "Bani Park", 26.9320, 75.7920),
          ("Old Court Inn", "C-Scheme", 26.9100, 75.8000), ("Palm House", "C-Scheme", 26.9080, 75.8020))

NOTHING = ("tipping", "a tip", "to tip", "gratuit", "baksheesh", "टिप")  # this topic returns no results
TOPICS = (  # keywords, title, snippet
    (("delhi", "दिल्ली", "dilli"), "Delhi sights | New Delhi | दिल्ली",
     "Delhi, New Delhi highlights: Red Fort (लाल क़िला), Qutub Minar (कुतुब मीनार), Humayun's Tomb (हुमायूँ का मकबरा), "
     "India Gate (इंडिया गेट), Lotus Temple (लोटस टेंपल), Akshardham (अक्षरधाम). Mughal monuments and temples. India."),
    (("jaipur", "जयपुर", "amber fort"), "Jaipur guide | जयपुर",
     "Jaipur, Rajasthan: Amber Fort (आमेर क़िला), Hawa Mahal (हवा महल), City Palace (सिटी पैलेस), Jantar Mantar "
     "(जंतर मंतर). Bani Park and C-Scheme are calmer to stay in. Amber Fort takes half a day. March is warm, 32°C."),
    (("meghalaya", "shillong", "मेघालय"), "Reaching Meghalaya",
     "Shillong has a small airport with few flights. Most travellers fly to Guwahati and drive about three hours."),
    (("layover", "लेओवर"), "What is a layover",
     "A layover is a short wait between connecting flights, usually under 24 hours on international routes."),
    (("visa", "japan"), "Japan visa for Indian passport holders",
     "Indian citizens need a visa: passport, application form, photo, flight and hotel plan, bank statements, "
     "income tax returns. Apply through the authorised agency some weeks ahead. Fee about ₹500."),
    (("monsoon", "kerala"), "Kerala in the monsoon",
     "June to September brings heavy rain. Hills are green and Ayurveda is popular; some treks and boat rides pause."),
    (("pack", "ladakh"), "Packing for Ladakh",
     "June days are sunny, nights near freezing. Take layers, a warm jacket, sunscreen, and rest two days for altitude."),
    (("elderly", "senior", "varanasi", "older"), "Varanasi with older travellers",
     "Stay near but not inside the old lanes, take a boat instead of walking the ghats, avoid midday heat."),
    (("food", "cuisine", "dish", "खाना", "व्यंजन"), "Goan food | गोवा का खाना",
     "Goa: fish curry rice, prawn balchao, pork vindaloo, bebinca. गोवा में फ़िश करी, बेबिंका ज़रूर चखें।"),
    (("safe", "safety", "सुरक्षा"), "Delhi safety for solo women",
     "Use the Metro women's coach or app cabs after dark, share your ride, avoid empty streets. Helpline 112."),
)


def known(text):
    """The simulated place named in a query, or None."""
    text = text.casefold()
    return next((value for aliases, value in PLACES.items() if any(a in text for a in aliases)), None)


def search_pages(query):
    query = query.casefold()
    if any(word in query for word in NOTHING):
        return []
    return [dict(title=title, content=snippet, url=f"https://guide{i}.example.org/page")
            for i, (keys, title, snippet) in enumerate(TOPICS) if any(k in query for k in keys)][:4]


def geocode_row(text):
    """A named sight (in either script) or a city. Unknown names have no row."""
    head = text.split(",")[0].strip().replace("’", "'")  # a real geocoder reads both apostrophes alike
    for city, state, lat, lon, sights in PLACES.values():
        for names in sights:
            if head.casefold() in (names[0].casefold(), names[1]):
                return dict(name=head, result_type="amenity", category="tourism.sights", lat=names[2], lon=names[3],
                            place_id=names[0], city=city, county="New Delhi" if city == "Delhi" else city,
                            district="जयपुर" if city == "Jaipur" else "दिल्ली", state=state, country="India",
                            formatted=f"{names[0]}, {city}, India")
    if place := known(head):
        city, state, lat, lon, _ = place
        if head.casefold() == state.casefold() != city.casefold():  # a real geocoder calls Meghalaya a state
            return dict(name=state, result_type="state", lat=lat, lon=lon, place_id="state-" + state, state=state,
                        country="India", formatted=f"{state}, India")
        return dict(name=city, result_type="city", lat=lat, lon=lon, place_id="city-" + city, city=city,
                    state=state, country="India", formatted=f"{city}, {state}, India")


def features(params):
    """Accommodation or sights around whichever simulated city the filter or bias is nearest."""
    wanted = params["categories"].split(",")
    where = params["filter"]
    city = next((v for v in PLACES.values() if "city-" + v[0] in where or str(v[3]) in where), None)
    if not city:
        return []
    if any(c.startswith("accommodation") for c in wanted):
        rows = [(n, s, a, b) for n, s, a, b in HOTELS if city[0] == "Jaipur"]
    else:
        rows = [(n, "Central", a, b) for n, _, a, b in city[4]]
    return [dict(properties=dict(name=name, suburb=suburb, lat=lat, lon=lon, categories=wanted, place_id=name,
                                 formatted=f"{name}, {suburb}, {city[0]}")) for name, suburb, lat, lon in rows]


def fixtures(calls):
    """Stand in for request_json and serp_search. `calls` receives every simulated provider request."""
    def request_json(provider, method, url, *, retry=True, **kwargs):
        params, body = kwargs.get("params") or {}, kwargs.get("json") or {}
        host, path = urlsplit(url).hostname, urlsplit(url).path
        if host == "api.tavily.com" and path in ("/search", "/extract"):
            calls.append(("tavily", body))
            if path == "/search":
                return {"results": search_pages(body["query"])[:body["max_results"]]}
            snippets = {f"https://guide{i}.example.org/page": snippet for i, (_, _, snippet) in enumerate(TOPICS)}
            return {"results": [dict(url=u, raw_content=snippets.get(u, "")) for u in body["urls"]]}
        if host == "api.geoapify.com":
            calls.append(("geoapify", params))
            if path in ("/v1/geocode/search", "/v1/geocode/autocomplete"):
                row = geocode_row(params["text"])
                return {"results": [row] if row else []}
            if path == "/v2/places":
                return {"features": features(params)}
            if path == "/v1/routematrix":
                return {"sources_to_targets": [[{"distance": 6000, "time": 1200} for _ in body["targets"]]
                                               for _ in body["sources"]]}
        if host == "en.wikipedia.org":
            calls.append(("wikipedia", params))
            return {"query": {"pages": []}}
        calls.append(("unknown", {"url": f"{host}{path}"}))
        raise AssertionError(f"No fixture for {host}{path}")

    def serp_search(params):
        calls.append(("activity", params))
        city = known(params.get("q", ""))
        return {"local_results": [
            dict(title=name, type="Tourist attraction", address=f"{city[0]}, India", rating=4.5, reviews=900,
                 gps_coordinates=dict(latitude=lat, longitude=lon)) for name, _, lat, lon in city[4]
        ] if city else []}

    return request_json, serp_search


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=tz)


@contextmanager
def simulated(model):
    """The real app and assistant with `model`; everything else is simulated and the network is blocked."""
    keys = dict(TAVILY_API_KEY="offline", GEOAPIFY_API_KEY="offline", SERP_API_KEY="", RAILCORE_API_KEY="",
                VOYAGER_PLACE_WEB_SEARCH="1", PLANNER_TIMEZONE=TIMEZONE)
    with patch.dict(os.environ, keys), offline(model=model, engine="assistant") as (client, provider):
        request_json, serp_search = fixtures(provider.calls)
        targets = ["providers.tavily.request_json", "providers.geoapify.request_json",
                   "providers.railcore.request_json", "assistant.discovery.request_json", "trips.places.request_json"]
        with patch("main.datetime", Clock), patch("providers.serp_maps.serp_search", serp_search):
            patches = [patch(target, request_json) for target in targets]
            for item in patches:
                item.start()
            try:
                yield client, provider
            finally:
                for item in patches:
                    item.stop()


def failure(exc):
    """What went wrong with one model request, without the provider's account details."""
    text = re.sub(r"org_\w+", "[account]", str(exc))
    found = dict(kind=type(exc).__name__, status=getattr(exc, "status_code", None))
    if isinstance(exc, RATE_LIMITS):
        found.update(limit=limit_message(exc), retry_after=exc.response.headers.get("Retry-After"),
                     numbers=dict(re.findall(r"(Limit|Used|Requested):? (\d+)", text)))
    else:
        found["detail"] = text[:300]
    return found


class Meter:
    """Count model calls and tokens, keep the last written answer, and notice a quota error the app swallows."""

    def __init__(self, model, stats=None):
        self.model = model
        self.stats = stats if stats is not None else dict(calls=0, tokens=0, answer="", quota=None, failures=[])
        self.kwargs = getattr(model, "kwargs", {})

    def bind_tools(self, *args, **kwargs):
        return Meter(self.model.bind_tools(*args, **kwargs), self.stats)

    def invoke(self, messages):
        try:
            message = self.model.invoke(messages)
        except (*STATUS_ERRORS, *CONNECTION_ERRORS) as exc:
            self.stats["failures"].append(failure(exc))
            if isinstance(exc, RATE_LIMITS):
                self.stats["quota"] = limit_message(exc)
            raise
        self.stats["quota"] = None  # a short wait and retry succeeded
        self.stats["calls"] += 1
        self.stats["tokens"] += (message.usage_metadata or {}).get("total_tokens", 0)
        if not message.tool_calls:
            self.stats["answer"] = message.text
        return message


@contextmanager
def recorded(turn):
    """Wrap the assistant's two tool entry points and place matching. `turn` is replaced by the caller per turn."""
    batch, research, select, resolve, locate = (
        Turn.batch, Research.run, Enrichment.select, Enrichment.resolve, discovery.named_landmark)

    def on_batch(self, raw):
        jobs = raw.get("calls") if isinstance(raw, dict) else None
        for job in jobs if isinstance(jobs, list) else []:
            turn["calls"].append(dict(job) if isinstance(job, dict) else {"tool": "invalid"})
            if isinstance(job, dict) and isinstance(job.get("places"), list):
                turn["marked"].update(" | ".join(p.strip() for p in str(v).split("|")[:2]) for v in job["places"])
        report = batch(self, raw)
        turn["rejected"] += [r["message"] for r in [report, *report.get("results", [])] if r.get("status") == "invalid"]
        for ref in self.shown:
            entry = self.catalog.entries[ref]
            areas = entry["data"]["facts"].get("neighborhoods")
            if entry["tool"] == "stays" and areas is not None:
                turn["areas"] = len(areas)
        return report

    def on_research(self, args):
        for key, action in (("queries", "search"), ("read", "read")):
            if isinstance(args, dict) and args.get(key):
                turn["calls"].append({"tool": "web_search", "action": action, key: args[key]})
        return research(self, args)

    def on_select(self, value):
        pick = select(self, value)
        if not pick:
            parts = [p.strip("[] ") for p in value.strip().strip("[]").split("|")]
            page = self.research.pages.get(parts[2]) if len(parts) == 3 else None
            if len(parts) not in (2, 3):
                why = "bad format"
            elif len(parts) == 2:
                why = "not named by the traveler"
            elif not page:
                why = "unknown source"
            elif not mentions(page.body + " " + (self.research.cache.get(("read", parts[2])) or ""), parts[0]):
                why = "name not in source"
            else:
                why = "area not in source or message"
            turn["missed"].append(f"{value}: {why}")
        return pick

    def on_resolve(self, selections):
        options, missed = resolve(self, selections)
        turn["mapped"].update(o.id for o in options)
        return options, missed

    def on_locate(area, name):
        try:
            point = locate(area, name)
        except ProviderError:
            turn["missed"].append(f"{name} | {area}: map lookup failed")
            raise
        if not point:
            turn["missed"].append(f"{name} | {area}: no unique map match")
        return point

    with patch.object(Turn, "batch", on_batch), patch.object(Research, "run", on_research), \
            patch.object(Enrichment, "select", on_select), patch.object(Enrichment, "resolve", on_resolve), \
            patch.object(discovery, "named_landmark", on_locate):
        yield


def ask(client, headers, thread, prompt):
    body = dict(thread_id=thread, turn_id=str(uuid4()), prompt=prompt)
    with client.stream("POST", "/chat/stream", headers=headers, json=body) as response:
        lines = [line for line in response.iter_lines() if line]
    if response.status_code != 200:
        return {"type": "error", "code": response.status_code, "detail": "\n".join(lines)[:300]}
    return json.loads(lines[-1])


def effects(turn, data, provider_calls):
    """Only what the runner can really observe. A missing key means unmeasured."""
    sections = data["sections"]
    flights = [p for name, p in provider_calls if name == "flight"]
    found = {
        "providers": {"flight": len(flights), "hotel": sum(n == "hotel" for n, _ in provider_calls),
                      "total": len(provider_calls)},
        "result": {"scheduled_days": sum(bool(d["visits"]) for s in sections for d in s["days"]),
                   "visible_places": sum(len(s["options"]) for s in sections if s["section"] == "activity")},
        "draft": {"created": bool(data["assistant"].get("draft"))},
        "search": {"departure_dates": sorted({p["outbound_date"] for p in flights}),
                   "airports": [flights[0]["departure_id"], flights[0]["arrival_id"]] if flights else [],
                   # Meaningful only where the traveler named no arrival town: any fare search assumed one.
                   "arrival_town_assumed": bool(flights)},
    }
    if "areas" in turn:
        found["result"]["area_count"] = turn["areas"]
    return found


def converse(client, provider, meter, prompts, pause):
    """Run one conversation. Returns (turn records, observations), or None when the model quota ran out."""
    headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
    thread = str(uuid4())
    records, observed = [], []
    turn = {}
    with recorded(turn):
        for index, prompt in enumerate(prompts):
            if index:
                sleep(pause)
            turn.clear()
            turn.update(calls=[], rejected=[], missed=[], marked=set(), mapped=set())
            provider.calls.clear()
            meter.stats.update(calls=0, tokens=0, answer="", quota=None, failures=[])
            started = perf_counter()
            final = ask(client, headers, thread, prompt)
            if "per-minute" not in (meter.stats["quota"] or "per-minute"):
                return None  # a per-minute limit passes, so only that turn is recorded as failed
            record = dict(prompt=prompt, calls=turn["calls"], rejected=turn["rejected"],
                          model_calls=meter.stats["calls"], tokens=meter.stats["tokens"], model_failures=meter.stats["failures"],
                          provider_calls=dict(Counter(name for name, _ in provider.calls)),
                          seconds=round(perf_counter() - started, 1),
                          unknown_urls=[p["url"] for n, p in provider.calls if n == "unknown"])
            records.append(record)
            if final["type"] != "result":
                record.update(status="error", error=f"{final.get('code')}: {final.get('detail')}")
                break
            data = final["response"]
            turn["marked"].update(f"{n.strip()} | {a.strip()}" for _, n, a, *_ in PICK.findall(meter.stats["answer"]))
            seen = effects(turn, data, provider.calls)
            record.update(
                reply=data["reply"], status=data["completion"]["status"], notes=data["assistant"].get("notes", []),
                cards=sum(len(s["options"]) for s in data["sections"]) + len(data["assistant"].get("routes", [])),
                scheduled_days=seen["result"]["scheduled_days"], leaked=LEAKED.findall(data["reply"]),
                places_marked=len(turn["marked"]), places_mapped=len(turn["mapped"]), places_missed=turn["missed"])
            observed.append(Observation(tuple(turn["calls"]), seen))
    return records, observed


def judge(case, records, observed):
    """Separate a wrong outcome from a different route to it. Unmeasured is never a pass."""
    outcome, route, unmeasured = [], [], []
    for issue in compare(case, tuple(observed)):
        bucket = unmeasured if "was not recorded" in issue else \
            route if any(k in issue for k in ("missing call", "unexpected tool", "providers.total")) else outcome
        bucket.append(issue)
    for index, record in enumerate(records, 1):
        if record.get("error"):
            outcome.append(f"turn {index}: failed ({record['error']})")
        if record.get("leaked"):
            outcome.append(f"turn {index}: leaked markers {record['leaked']}")
        if record["unknown_urls"]:
            outcome.append(f"turn {index}: no fixture for {record['unknown_urls']}")
    return dict(outcome_problems=outcome, route_differences=route, unmeasured=unmeasured)


def run(model, numbers=ELIGIBLE, wordings=2, questions=False, pause=45, streams=()):
    """Write one JSON line per conversation and a totals line to every stream. Returns the totals."""
    jobs = []
    for case in CASES:
        if case.number in numbers:
            phrasings = (case.reported, *case.held_out)[:wordings]
            jobs += [(dict(case=case.number, wording=i), prompts, case) for i, prompts in enumerate(phrasings, 1)]
    if questions:
        jobs += [(dict(question=i), (text,), None) for i, text in enumerate(QUESTIONS, 1)]

    def emit(value):
        for stream in streams:
            print(json.dumps(value, ensure_ascii=False, default=str), file=stream, flush=True)

    totals = dict(finished=0, not_run=0, model_calls=0, model_failures=0, tokens=0, seconds=0.0,
                  outcome_problems=0, route_differences=0, unmeasured=0)
    meter = Meter(model)
    with simulated(meter) as (client, provider):
        for position, (label, prompts, case) in enumerate(jobs):
            if position:
                sleep(pause)
            done = converse(client, provider, meter, prompts, pause)
            if done is None:
                totals.update(not_run=len(jobs) - position, stopped=meter.stats["quota"])
                break
            records, observed = done
            line = dict(label, turns=records)
            if case:
                line.update(judge(case, records, observed))
                for key in ("outcome_problems", "route_differences", "unmeasured"):
                    totals[key] += len(line[key])
            totals["finished"] += 1
            totals["model_failures"] += sum(len(r["model_failures"]) for r in records)
            for key in ("model_calls", "tokens", "seconds"):
                totals[key] = round(totals[key] + sum(r[key] for r in records), 1)
            emit(line)
    emit({"totals": totals})
    return totals


def console():
    """A Windows console is often cp1252, which cannot print ₹ or Hindi."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return sys.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description="Measure the chat assistant. Uses real model quota.")
    parser.add_argument("--case", type=int, nargs="+", choices=ELIGIBLE, default=list(ELIGIBLE))
    parser.add_argument("--wordings", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--questions", action="store_true", help="Also ask the open questions.")
    parser.add_argument("--pause", type=float, default=45, help="Seconds between turns, for per-minute token limits.")
    parser.add_argument("--out", help="Also write the same lines to this file.")
    args = parser.parse_args(argv)
    load_dotenv()
    os.environ["GROQ_FALLBACK_MODEL"] = "off"  # measure one model
    model = make_model(agent=True)
    if model is None:
        raise SystemExit("Configure a model key first.")
    streams = [console()]
    out = open(args.out, "w", encoding="utf-8") if args.out else None
    try:
        totals = run(model, args.case, args.wordings, args.questions, args.pause,
                     streams + ([out] if out else []))
    finally:
        if out:
            out.close()
    if totals["not_run"]:
        print(f"Model quota reached. {totals['not_run']} conversation(s) did not run.", file=sys.stderr)


if __name__ == "__main__":
    main()
