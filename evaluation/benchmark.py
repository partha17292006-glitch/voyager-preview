"""Run isolated requests against the real FastAPI, graph, adapters and optimizer."""
import os
import secrets
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import date, timedelta
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from evaluation.fixtures import Clock, Provider
from evaluation.scenarios import END, FULL, START, TODAY
from main import create_app


@contextmanager
def offline(*, model=None, engine="legacy"):
    with ExitStack() as stack:
        provider = Provider()
        stack.enter_context(patch.dict(os.environ, {"ORS_API_KEY": "", "LANGCHAIN_TRACING_V2": "false",
                                                   "LANGSMITH_TRACING": "false"}))
        stack.enter_context(patch("main.datetime", Clock))
        for section in FULL:
            stack.enter_context(patch(f"providers.serp_{section}.serp_search", provider.search))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("network access")))
        client = stack.enter_context(TestClient(create_app(model=model if model is not None else object(), engine=engine, database=":memory:")))
        yield client, provider


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def check_days(days, pace, fault):
    seen = set()
    for day in days:
        visits = day["visits"]
        check(len(visits) <= {"packed": 4, "balanced": 2, "relaxed": 1}[pace], "pace exceeded")
        previous = "00:00"
        for visit in visits:
            key = visit["activity_id"]
            check(key not in seen, "duplicate visit")
            seen.add(key)
            start, end = visit["start"], visit["end"]
            check(previous <= start < end and (end <= "12:30" or start >= "13:30"), "overlapping visits or lunch")
            if fault == "limited-hours":
                check("14:00" <= start and end <= "16:00", "outside opening hours")
            if fault in ("no-hours", "no-gps") or not day["on_date"]:
                check(visit["provisional"], "uncertain visit shown as confirmed")
            previous = end
    check(seen, "no visits scheduled")


def check_plan(plan, case, trip):
    rows = plan["expenses"]
    costs = {r["name"]: r for r in rows}
    check(len(costs) == len(rows), "duplicate expense")
    for bound in ("low_minor", "high_minor"):
        check(sum(r[bound] or 0 for r in rows) == plan[bound], "expense sum differs from total")
    check(all(r["kind"] in ("quote", "estimate", "allowance", "unknown") and r["basis"] for r in rows),
          "unlabeled expense")
    check(plan["quoted_minor"] == 100*(plan["flight"]["price"] + (plan["hotel"]["price"] or 0)), "quote sum")
    check(plan["flight"]["price"] in (8000, 14000) and plan["hotel"]["price"] in (8000, 12000, None),
          "price absent from evidence")
    check(plan["flight"]["source_url"] and plan["hotel"]["source_url"], "missing plan source")
    if trip["budget"]:
        target = trip["budget"] * (trip["adults"] if trip["budget_basis"] == "person" else 1) * 100
        ceiling = target if trip["budget_mode"] == "strict" else target*11//10
        check(plan["high_minor"] <= ceiling, "budget ceiling exceeded")
        check(plan["over_target_minor"] == max(plan["high_minor"] - target, 0), "wrong premium")
        check(costs["Reserve"]["high_minor"] == target//20, "wrong reserve")
    check(costs["Meals"]["high_minor"] == (0 if case.name == "prepaid" else 900*5*trip["adults"]*100),
          "meal allowance")
    check([day["on_date"] for day in plan["days"]] ==
          [str(date.fromisoformat(START)+timedelta(days=i)) for i in range(5)], "incorrect travel days")
    check_days(plan["days"], trip["pace"], case.fault)
    if case.fault == "late":
        check(not plan["days"][0]["visits"], "sightseeing after late arrival")
    if case.fault in ("taxes", "unpriced"):
        check(plan["unknowns"], "missing costs hidden")
    if case.name == "flexible":
        check(plan["over_target_minor"] > 0, "flexible premium not exercised")


def check_results(case, data, calls):
    trip = data["trip"]
    sections = {r["section"]: r for r in data["sections"]}
    check(set(sections) == set(case.sections), "wrong result sections")
    for name, result in sections.items():
        expected = "empty" if case.expect == "empty" else "ok"
        check(result["status"] == expected, f"{name} expected {expected}, got {result['status']}")
        options = result["options"]
        check(bool(options) == (expected == "ok"), "status disagrees with results")
        for opt in options:
            check(opt["source_url"].startswith("https://"), "missing source")
            if name == "flight":
                check(opt["departure"][:10] == trip["departure_date"], "wrong outbound date")
                if trip["trip_type"] == "round_trip":
                    check(opt["return_departure"][:10] == END and opt["price"] in (8000, 14000), "return evidence")
                else:
                    check(opt["price"] in (3500, 4000, 7000), "invented fare")
                if trip["cabin"]:
                    details = [line for line in opt["details"] if "FX" in line]
                    check(details and all(trip["cabin"] in line.lower() for line in details), "wrong cabin")
                check(not trip["nonstop"] or opt["stops"] == 0, "connection offered")
                check(not trip["flight_max_price"] or opt["price"] <= trip["flight_max_price"], "fare cap")
            if name == "hotel":
                quote = None if trip["rooms"] > 1 or case.fault == "unpriced" else {"Garden": 8000, "Palace": 12000}[opt["title"]]
                check(opt["price"] == quote, "unsupported hotel quote")
                for required in trip["hotel_requirements"] or []:
                    check(any(required in amenity.lower().replace("-", "") for amenity in opt["amenities"]), "missing amenity")
                check(not trip["hotel_max_total"] or opt["price"] <= trip["hotel_max_total"], "stay cap")
            if name == "activity":
                check(opt["title"] != "Closed Fort", "closed venue")
        if name == "activity" and options:
            check_days(result["days"], trip["pace"], case.fault)
            if trip["activity_preferences"]:
                check(trip["activity_preferences"].casefold() in calls["activity"][0]["q"].casefold(), "interest ignored")
    if case.name == "road":
        check(sections["flight"]["road_note"] and sections["flight"]["road_url"], "road alternative missing")
    if case.name == "gateways":
        check({"GAU", "SHL"} <= {p["arrival_id"] for p in calls["flight"]}, "gateway comparison missing")
    if case.name == "cheap":
        check(sections["flight"]["options"][0]["price"] == 3500, "wrong cheapest fare")
    if case.name == "family":
        check(calls["flight"][0]["adults"] == 3 and calls["flight"][0]["children"] == 1, "family fare counts")
    if case.name == "child-stay":
        check(calls["hotel"][0]["children_ages"] == "6", "missing age")
    if case.name == "taxes":
        check("taxes" in sections["hotel"]["message"].lower(), "tax disclosure")
    if case.fault == "fallback":
        check([p["engine"] for p in calls["activity"]] == ["google_maps", "google"], "missing fallback")
    if case.sections == FULL:
        hotel = calls["hotel"][0]
        check((hotel["check_in_date"], hotel["check_out_date"]) == (START, END), "wrong stay length")
        comparison = data["comparison"]
        if case.expect == "reject":
            check(not comparison["plans"] and "above the limit" in comparison["message"], "over-budget recommendation")
        else:
            check(comparison["plans"], comparison["message"])
            for plan in comparison["plans"]:
                check_plan(plan, case, trip)
            if case.fault in ("taxes", "unpriced"):
                check("Partial estimates" in comparison["message"], "unsupported affordability")


def exercise(client, provider, case, metrics, *, agent=False):
    thread = str(uuid4())
    headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
    provider.calls.clear()
    provider.fault = case.fault
    initial = dict(search=dict(sections=case.sections, changes=case.changes), turn_id=str(uuid4()))

    if agent:
        initial = dict(prompt=case.prompt, turn_id=initial["turn_id"])

    def post(**fields):
        index = len(provider.calls)
        start = perf_counter()
        response = client.post("/chat", headers=headers, json={"thread_id": thread, "turn_id": str(uuid4()), **fields})
        metrics["ms"].append(round(1000*(perf_counter()-start), 1))
        check(response.status_code == 200, f"HTTP {response.status_code}")
        counts = Counter(name for name, _ in provider.calls[index:])
        check(set(counts) <= set(case.sections), "unrequested provider called")
        check(counts["flight"] <= 6 and counts["hotel"] <= 1 and counts["activity"] <= 2, "search cap exceeded")
        return response.json()

    data = post(**initial)
    check(set(data["requested_sections"]) == set(case.sections), "section dispatch")
    if case.expect in ("ask", "followup"):
        check(not provider.calls and not data["sections"] and data["reply"], "clarification required before searching")
        if case.expect == "ask":
            return
        data = post(prompt="aftr 10 dys")
        field = "departure_date" if case.name == "typo" else "check_in_date"
        check(data["trip"][field] == str(TODAY+timedelta(days=10)), "incorrect date correction")
    if case.expect == "retry":
        check(data["retryable_sections"] == [case.fault], "wrong retry target")
        first = {row["section"]: row for row in data["sections"]}
        check(all(first[k]["status"] == ("error" if k == case.fault else "ok") for k in case.sections),
              "outage affected another section")
        check(not (data["comparison"] or {}).get("plans"), "incomplete trip promoted")
        provider.fault = ""
        before = len(provider.calls)
        data = post(retry_sections=list(case.sections))
        check({name for name, _ in provider.calls[before:]} == {case.fault}, "retry repeated successful searches")
        check(not data["retryable_sections"], "retry did not recover")
        first.update({r["section"]: r for r in data["sections"]})
        data["sections"] = list(first.values())
    calls = {k: [params for name, params in provider.calls if name == k] for k in case.sections}
    check(all(calls.values()), "requested provider skipped")
    check_results(case, data, calls)
    before = len(provider.calls)
    if case.expect == "replay":
        check(post(**initial) == data and len(provider.calls) == before, "replay repeated a search or changed results")
    if case.expect == "lock":
        pick = data["comparison"]["plans"][0]
        locked = post(select_plan_id=pick["id"])
        check(len(provider.calls) == before and locked["comparison"]["locked"] == ["Flight", "Hotel"], "lock failed")
        changed = post(search=dict(sections=FULL, changes=dict(pace="relaxed")))
        check(len(provider.calls) == before, "pace change repeated discovery searches")
        plans = changed["comparison"]["plans"]
        check(plans and all(plan[k]["id"] == pick[k]["id"] for plan in plans for k in ("flight", "hotel")),
              "selection changed")
        for plan in plans:
            check_days(plan["days"], "relaxed", case.fault)
        extra = post(search=dict(sections=FULL, changes=dict(extra_costs=500)))
        updated = extra["comparison"]["plans"][0]
        check(updated["high_minor"] - plans[0]["high_minor"] == 52500, "extras plus 5% reserve")
        check(len(provider.calls) == before, "allowance edit repeated discovery searches")
        post(search=dict(sections=FULL, changes={}))
        check({name for name, _ in provider.calls[before:]} == set(FULL), "explicit refresh skipped")
    if case.expect == "revise":
        revised = post(search=dict(sections=FULL, changes=dict(budget=12000, budget_mode="strict")))
        check(not revised["comparison"]["plans"] and revised["trip"]["destination"] == "Jaipur", "revision ignored")
