"""Exercise the production registry via the real chat graph with deterministic evidence."""
import json
import os
import secrets
import unittest
from itertools import combinations
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage
from groq import BadRequestError, RateLimitError
from pydantic import ValidationError
import httpx

from evaluation.benchmark import exercise, offline
from evaluation.fixtures import flights
from evaluation.scenarios import FULL, scenarios
from agents.worker import rank_matches
from schemas.planner import ActivityOption
from tools.results import Dataset
from tools.travel import SearchTravel, Update, production_registry


CASES = {case.name: case for case in scenarios()}


def calls(*requests):
    return AIMessage(content="", tool_calls=[
        {"id": str(uuid4()), "name": name, "args": args} for name, args in requests])


def search(*services, **kwargs):
    return "search_travel", dict(services=list(services), **kwargs)


def show(key, count="all", **kwargs):
    return "present_results", dict(dataset_id=key, display_count=count, **kwargs)


def setup(name):
    case = CASES[name]
    return ("update_trip", dict(case.changes, services=list(case.sections)))


class TravelTools(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.bind_tools.return_value = self.model
        self.client, self.provider = self.enterContext(offline(model=self.model, engine="classic"))
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.thread = str(uuid4())

    def chat(self, *rounds, stream=False, end=None):
        # Low-level tool tests may deliberately stop without displaying the requested data.
        final = end or AIMessage(content="Done")
        self.model.invoke.side_effect = [*rounds, final]
        payload = dict(thread_id=self.thread, turn_id=str(uuid4()), prompt="Synthetic trip")
        r = self.client.post("/chat/stream" if stream else "/chat", headers=self.headers, json=payload)
        self.assertEqual(r.status_code, 200, r.text[:250])
        if stream:
            self.events = [json.loads(line) for line in r.iter_lines()]
            response = self.events[-1]["response"]
        else:
            response = r.json()
        self.reports = [json.loads(m.content) for m in self.model.invoke.call_args.args[0] if isinstance(m, ToolMessage)]
        for report in self.reports:
            self.assertNotIn("error", report)
        return response

    def test_model_can_request_search_and_display_together_on_first_turn(self):
        model = Mock()
        seen = []

        def bind(definitions):
            names = {d["function"]["name"] for d in definitions}
            bound = Mock()
            def invoke(messages):
                seen.append(names)
                return next(script)
            bound.invoke.side_effect = invoke
            return bound

        model.bind_tools.side_effect = bind
        script = iter([calls(setup("economy"), search("flight")), calls(show("flight", 1)),
                       AIMessage(content="Done"), calls(("update_trip", {"new_trip": True})),
                       AIMessage(content="Where next?")])
        with offline(model=model, engine="classic") as (client, provider):
            for text in ("Find a flight", "Start a separate trip"):
                response = client.post("/chat", headers=self.headers, json=dict(
                    thread_id=self.thread, turn_id=str(uuid4()), prompt=text))
                self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(provider.calls), 1)
        expected = {t["function"]["name"] for t in production_registry().definitions}
        self.assertEqual(len(expected), 11)
        self.assertTrue(all(names == expected for names in seen))
        self.assertEqual(model.bind_tools.call_count, 1)

    def test_travel_scenarios_through_native_registry(self):
        # The scripted model tests the tool contracts. It does not grade language understanding.
        for case in CASES.values():
            with self.subTest(case=case.name):
                name, args = setup(case.name)
                script = [calls((name, args))]
                if case.expect == "followup":
                    field = "departure_date" if "flight" in case.sections else "check_in_date"
                    script.extend([AIMessage(content="When?"), calls(("resolve_dates", {
                        "target": field, "unit": "days", "value": 10}))])
                script.append(calls(search(*case.sections)))
                if case.sections == FULL:
                    script.append(calls(("compare_plans", {})))
                elif case.sections == ("activity",):
                    script.append(calls(("build_itinerary", {})))
                if case.sections == FULL:
                    script.append(calls(show("flight"), show("hotel"), show("itinerary"), show("plans")))
                else:
                    script.append(calls(show("itinerary" if case.sections == ("activity",) else case.sections[0])))
                script.append(AIMessage(content="Done"))
                self.model.invoke.side_effect = script
                exercise(self.client, self.provider, case, {"ms": []}, agent=True)

    def test_full_plan_trace_and_local_recalculation(self):
        names = [d["function"]["name"] for d in production_registry().definitions]
        self.assertEqual(len(names), 11)
        self.assertEqual([name for name in names if name.startswith("search_")], ["search_travel"])
        data = self.chat(calls(setup("strict"), search(*FULL)),
                         calls(("optimize_routes", {}), ("build_itinerary", {}),
                               ("calculate_budget", {}), ("compare_plans", {})),
                         calls(show("flight"), show("hotel"), show("itinerary"), show("plans")), stream=True)
        self.assertEqual([s["section"] for s in data["sections"]], list(FULL))
        self.assertTrue(data["sections"][2]["days"][0]["visits"])
        self.assertTrue(data["comparison"]["plans"])
        self.assertTrue(all(p["high_minor"] <= 3000000 for p in data["comparison"]["plans"]))
        self.assertEqual(len({e["node"] for e in self.events if e.get("kind") == "tool" and e["status"] == "running"}), 10)
        n = len(self.provider.calls)
        data = self.chat(calls(("update_trip", {"food_per_day": 100, "pace": "relaxed"}), ("compare_plans", {}), show("itinerary"), show("plans")))
        self.assertTrue(data["comparison"]["plans"])
        self.assertTrue(all(len(d["visits"]) <= 1 for d in data["sections"][-1]["days"]))
        self.assertEqual(len(self.provider.calls), n)

    def test_only_requested_services_run_and_finish_in_parallel(self):
        # A barrier inside each provider would time out if the workers ran sequentially.
        for size in range(1, 4):
            for names in combinations(FULL, size):
                with self.subTest(services=names):
                    self.thread = str(uuid4())
                    self.provider.calls.clear()
                    barrier = Barrier(size, timeout=3)
                    def lookup(params):
                        barrier.wait()
                        return self.provider.search(params)
                    tool, changes = setup("strict")
                    changes.update(services=list(names), trip_type="one_way", check_in_date=changes["departure_date"])
                    with patch("providers.serp_flight.serp_search", lookup), patch("providers.serp_hotel.serp_search", lookup), \
                            patch("providers.serp_activity.serp_search", lookup):
                        data = self.chat(calls((tool, changes), search(*names)), calls(*(show(k) for k in names)), stream=True)
                    self.assertCountEqual([k for k, _ in self.provider.calls], names)
                    self.assertEqual([s["section"] for s in data["sections"]], list(names))
                    self.assertEqual(data["requested_sections"], list(names))
                    self.assertEqual(self.reports[1]["status"], "ok")
                    searches = [e for e in self.events if e.get("title") == "search_travel" and e["status"] == "running"]
                    self.assertEqual(len(searches), 1)
                    parent = searches[0]
                    self.assertEqual(parent["data"]["arguments"]["services"], list(names))
                    workers = [e for e in self.events if e.get("parent") == parent["node"] and e["status"] == "running"]
                    self.assertEqual(len(workers), size)
                    if size > 1:
                        self.assertEqual(list(self.reports[1]["data"]["services"]), list(names))

    def test_combined_search_checks_the_whole_request_before_lookup(self):
        fields = dict(origin="Delhi", destination="Jaipur", departure_date="2027-01-09", services=["flight", "hotel"])
        self.chat(calls(("update_trip", fields), search("flight", "hotel")))
        self.assertEqual(self.reports[1]["status"], "needs_input")
        self.assertFalse(self.provider.calls)

    def test_explicit_scope_blocks_accidental_expansion_and_allows_narrowing(self):
        tool, fields = setup("strict")
        fields["services"] = ["flight", "hotel"]
        self.chat(calls((tool, fields), search(*FULL)))
        self.assertEqual(self.reports[1]["status"], "needs_input")
        self.assertFalse(self.provider.calls)
        self.chat(calls(search("flight", "hotel")))
        self.assertEqual({name for name, _ in self.provider.calls}, {"flight", "hotel"})
        self.provider.calls.clear()
        data = self.chat(calls(("update_trip", {"services": ["hotel"]}), search("hotel"), show("hotel")))
        self.assertEqual(data["requested_sections"], ["hotel"])
        self.assertFalse(self.provider.calls)

    def test_changing_focus_keeps_the_other_service_cached(self):
        self.chat(calls(setup("strict"), search("hotel", "activity", focus="forts")))
        self.provider.calls.clear()
        self.chat(calls(search("hotel", "activity", focus="gardens")))
        self.assertEqual([name for name, _ in self.provider.calls], ["activity"])
        self.assertIn("gardens", self.provider.calls[0][1]["q"])
        self.provider.calls.clear()
        self.chat(calls(search("activity")))
        self.assertFalse(self.provider.calls)

    def test_invalid_service_lists_never_launch_providers(self):
        for args in ({}, {"services": []}, {"services": "flight"}, {"services": ["flight", "car"]}):
            results, _ = production_registry().execute([dict(name="search_travel", id="a", args=args)], None, {}, 1)
            self.assertIn("Invalid arguments", results[0].content)
        self.assertFalse(self.provider.calls)

    def test_combined_search_deduplicates_and_reuses_each_service(self):
        self.chat(calls(setup("strict"), search("flight", "flight")))
        count = len(self.provider.calls)
        self.assertGreater(count, 0)
        self.chat(calls(search("hotel", "flight")), stream=True)
        self.assertEqual([name for name, _ in self.provider.calls[count:]], ["hotel"])
        self.assertEqual(list(self.reports[0]["data"]["services"]), ["hotel", "flight"])
        self.assertIn("Reused", self.reports[0]["data"]["services"]["flight"]["message"])
        self.assertTrue(any(e.get("kind") == "cache" for e in self.events))

    def test_combined_search_isolates_failure_and_preserves_success(self):
        self.provider.fault = "hotel"
        data = self.chat(calls(setup("strict"), search("flight", "hotel")), calls(show("flight")))
        report = self.reports[1]
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["data"]["services"]["hotel"]["status"], "error")
        self.assertEqual(report["data"]["services"]["flight"]["status"], "ok")
        self.assertEqual(data["retryable_sections"], ["hotel"])
        self.assertTrue(data["sections"][0]["options"])

    def test_combined_preview_shares_limits_without_truncating_cards(self):
        with patch.dict(os.environ, {"TOOL_RESULT_LIMIT": "3"}):
            data = self.chat(calls(setup("strict"), search(*FULL)), calls(show("activity")))
        reports = self.reports[1]["data"]["services"]
        self.assertEqual([r["data"]["returned"] for r in reports.values()], [1, 1, 1])
        self.assertTrue(all(r["data"].get("dataset_id") for r in reports.values()))
        self.assertGreater(len(data["sections"][0]["options"]), 1)
        with patch.dict(os.environ, {"TOOL_RESULT_CHARS": "1200", "TOOL_RESULT_LIMIT": "0"}):
            self.chat(calls(search(*FULL)))
        self.assertLessEqual(len(json.dumps(self.reports[0], separators=(",", ":"), ensure_ascii=False)), 1200)
        self.assertEqual(set(self.reports[0]["data"]["services"]), set(FULL))

    def test_history_keeps_cabins_filters_and_scope(self):
        self.chat(calls(setup("business"), search("flight"), show("flight")))
        self.chat(calls(("update_trip", {"cabin": "economy"}), search("flight"), show("flight")))
        n = len(self.provider.calls)
        data = self.chat(calls(("retrieve_memory", {"view": "shown"}), show("last_query")))
        result = data["sections"][0]
        self.assertTrue(result["historical"])
        self.assertEqual({o["cabin"] for o in result["options"]}, {"business", "economy"})
        self.assertTrue(all(o["quoted_at"] for o in result["options"]))
        self.assertEqual(data["trip"]["cabin"], "economy")
        data = self.chat(calls(("retrieve_memory", {"cabin": "business", "name": "FX2"}), show("last_query")))
        self.assertEqual([o["price"] for o in data["sections"][0]["options"]], [7000])
        self.assertEqual(len(self.provider.calls), n)
        old = self.headers
        self.headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        self.assertFalse(self.chat(calls(("retrieve_memory", {})))["sections"])
        self.headers = old
        self.chat(calls(("update_trip", {"new_trip": True})))
        self.assertFalse(self.chat(calls(setup("economy"), ("retrieve_memory", {})))["sections"])

    def test_relative_dates_location_preview_and_repeat(self):
        data = self.chat(calls(("update_trip", {"origin": "Mumbai", "arrival_airport": "Delhi",
                                                "services": ["flight"]}), search("flight")))
        self.assertFalse(self.provider.calls)
        self.assertEqual(data["trip"]["destination"], "Delhi")
        self.assertIsNone(data["trip"]["arrival_airport"])
        shift = ("resolve_dates", {"target": "departure_date", "reference": "departure_date", "unit": "days", "value": 2})
        data = self.chat(calls(("resolve_dates", {"target": "departure_date", "unit": "days", "value": 10}),
                               shift, shift, ("resolve_locations", {})))
        self.assertEqual(data["trip"]["departure_date"], "2026-12-31")
        self.assertIn("BOM", self.reports[-1]["data"]["origins"])
        self.assertIn("DEL", self.reports[-1]["data"]["destinations"])
        data = self.chat(calls(("resolve_dates", {**shift[1], "preview": True}), ("update_trip", {"new_trip": True, "preview": True})))
        self.assertEqual(data["trip"]["departure_date"], "2026-12-31")
        self.assertEqual(self.reports[0]["data"]["resolved"], "2027-01-02")
        self.assertFalse(self.provider.calls)

    def test_date_first_is_independent_and_revised_quotes_remain_distinct(self):
        request = ("resolve_dates", {"target": "departure_date", "unit": "days", "value": 10})
        facts = ("update_trip", {"origin": "Mumbai", "destination": "Delhi", "cabin": "economy",
                                 "departure_airport": "BOM", "arrival_airport": "DEL", "services": ["flight"]})
        data = self.chat(calls(request), calls(facts), calls(search("flight"), show("flight")))
        self.assertEqual(self.reports[0]["status"], "ok")
        self.assertEqual(data["trip"]["departure_date"], "2026-12-29")

        def changed(params):
            result = flights(params, "")
            result["best_flights"][0]["price"] = 4300
            return result

        with patch("providers.serp_flight.serp_search", changed):
            self.chat(calls(search("flight", refresh=True), show("flight")))
        data = self.chat(calls(("retrieve_memory", {"name": "FX1"}), show("last_query")))
        self.assertEqual([o["price"] for o in data["sections"][0]["options"]], [4300, 4000])

    def test_every_result_including_presentation_returns_to_model(self):
        data = self.chat(calls(setup("economy"), search("flight"), show("flight", 1)),
                         end=AIMessage(content="Model wrote this after confirmation."))
        self.assertEqual(len(data["sections"][0]["options"]), 1)
        self.assertEqual(data["reply"], "Model wrote this after confirmation.")
        self.assertEqual(self.model.invoke.call_count, 2)
        self.assertEqual(self.reports[-1]["data"]["displayed"], 1)
        self.assertEqual(len(self.reports), 3)

    def test_paging_and_idempotency(self):
        first = self.chat(calls(setup("gateways"), search("flight"), search("flight"), show("flight", 3)))
        shown = first["sections"][0]["options"]
        n = len(self.provider.calls)
        more = self.chat(calls(show("flight", 1, view="unseen")))["sections"][0]
        saved = self.chat(calls(("retrieve_memory", {"view": "saved"}), show("last_query")))["sections"][0]["options"]
        self.assertGreater(len(saved), len(shown))
        self.assertFalse(self.chat(calls(show("flight", view="unseen")))["sections"])
        self.assertTrue(more["additional_page"])
        self.assertNotIn(more["options"][0]["id"], {o["id"] for o in shown})
        self.assertEqual(len(self.provider.calls), n)
        self.assertEqual(n, 3)

    def test_bound_preview_full_display_reuse_and_explicit_refresh(self):
        self.provider.fault = "many"
        first = self.chat(calls(setup("business"), search("flight"), show("flight", 3)))
        info = self.reports[1]
        self.assertEqual((info["count"], info["data"]["returned"], info["data"]["next_offset"]), (15, 12, 12))
        self.assertEqual(len(first["sections"][0]["options"]), 3)
        self.assertEqual(len(self.provider.calls), 1)
        key = info["data"]["dataset_id"]
        second = self.chat(calls(search("flight"), show(key, 15, format="table")), stream=True)
        group = second["sections"][0]
        self.assertEqual(group["display_format"], "table")
        self.assertEqual(len({o["id"] for o in group["options"]}), 15)
        self.assertTrue(all(o["cabin"] == "business" for o in group["options"]))
        self.assertEqual(len(self.provider.calls), 1)
        datasets = json.loads(self.model.invoke.call_args.args[0][1].content)["datasets"]
        self.assertIn(3, [d.get("displayed") for d in datasets])
        self.assertTrue(any(e.get("status") == "reused" for e in self.events))
        self.chat(calls(search("flight", refresh=True)))
        self.assertEqual(len(self.provider.calls), 2)
        self.assertNotEqual(self.reports[0]["data"]["dataset_id"], key)

    def test_all_matches_filter_page_aggregate_and_select(self):
        self.provider.fault = "many"
        data = self.chat(calls(setup("economy"), search("flight")))
        self.assertFalse(data["sections"])
        self.assertEqual(self.reports[1]["count"], 48)
        self.assertEqual(self.reports[1]["data"]["returned"], 12)
        data = self.chat(calls(("query_results", dict(dataset_id="flight", nonstop=True,
            departure_before="12:00", min_price=6000, sort_by="price", order="desc", limit=2)),
            show("last_query", 7, format="comparison")))
        self.assertEqual(self.reports[0]["data"]["returned"], 2)
        self.assertEqual(self.reports[0]["count"], 38)
        self.assertEqual([o["price"] for o in data["sections"][0]["options"]], list(range(9700, 9000, -100)))
        data = self.chat(calls(show("last_display", selected_positions=[2, 5])))
        self.assertEqual([o["price"] for o in data["sections"][0]["options"]], [9600, 9300])
        self.chat(calls(("calculate_budget", dict(operation="difference", dataset_id="last_display", positions=[1,2])),
                        ("query_results", dict(dataset_id="flight", group_by="airline"))))
        self.assertEqual(self.reports[0]["data"]["difference_minor"], 30000)
        self.assertEqual(self.reports[1]["data"]["groups"][0]["average"], 7350)
        self.assertEqual(self.reports[1]["data"]["groups"][0]["count"], 48)
        with patch.dict(os.environ, {"TOOL_RESULT_LIMIT": "4"}):
            data = self.chat(calls(("query_results", dict(dataset_id="flight", offset=12)), show("last_query")))
        self.assertEqual(self.reports[0]["data"]["next_offset"], 16)
        self.assertEqual(len(data["sections"][0]["options"]), 48)
        self.assertEqual(len(self.provider.calls), 1)

    def test_dataset_scope_errors_and_cabin_reuse(self):
        self.provider.fault = "many"
        self.chat(calls(setup("business"), search("flight")))
        key = self.reports[1]["data"]["dataset_id"]
        self.chat(calls(("update_trip", dict(cabin="economy")), search("flight")))
        economy = self.reports[1]["data"]["dataset_id"]
        self.assertNotEqual(key, economy)
        self.chat(calls(("query_results", dict(dataset_id=key, compare_with=[economy], group_by="cabin"))))
        self.assertEqual(self.reports[0]["count"], 63)
        self.chat(calls(("update_trip", dict(cabin="business")), search("flight")))
        self.assertEqual(self.reports[1]["data"]["dataset_id"], key)
        self.assertEqual(len(self.provider.calls), 2)
        self.assertFalse(self.chat(calls(("query_results", dict(dataset_id=key, max_price=1)), show("last_query")))["sections"])
        old = self.thread
        self.thread = str(uuid4())
        self.assertFalse(self.chat(calls(show(key)))["sections"])
        self.assertEqual(self.reports[-1]["status"], "needs_input")
        self.thread = old
        self.assertFalse(self.chat(calls(("update_trip", dict(new_trip=True)), show(key)))["sections"])
        self.assertEqual(self.reports[-1]["status"], "needs_input")

    def test_budget_exact_amounts_and_selected_option(self):
        data = self.chat(calls(setup("business"), search("flight"), show("flight")))
        ident = data["sections"][0]["options"][0]["id"]
        self.chat(calls(("calculate_budget", {"operation": "difference", "amounts": [8000, 4300]}),
                        ("calculate_budget", {"operation": "per_person", "amounts": [1], "people": 3}),
                        ("calculate_budget", {"operation": "affordable_units", "amounts": [15500], "option_ids": [ident]})))
        self.assertEqual(self.reports[0]["data"]["difference_minor"], 370000)
        self.assertEqual(self.reports[1]["data"]["people_paying_one_minor_more"], 1)
        self.assertEqual(self.reports[2]["data"]["units"], 2)
        self.chat(calls(("update_trip", {"select_flight_id": ident})))
        data = self.chat(calls(("update_trip", {"cabin": "economy"})))
        self.assertEqual(data["trip"]["cabin"], "business")
        self.assertEqual(self.reports[0]["status"], "needs_input")

    def test_manual_shortlist_migrates_to_full_dataset_and_zero_removes_row_limit(self):
        self.provider.fault = "many"
        fields = setup("economy")[1]
        services = fields.pop("services")
        request = dict(thread_id=self.thread, turn_id=str(uuid4()), search=dict(sections=services, changes=fields))
        first = self.client.post("/chat", json=request, headers=self.headers).json()
        self.assertEqual(len(first["sections"][0]["options"]), 3)
        with patch.dict(os.environ, {"TOOL_RESULT_LIMIT": "0", "TOOL_RESULT_CHARS": "14000"}):
            data = self.chat(calls(("query_results", dict(dataset_id="flight")), show("flight")))
        self.assertEqual(len(data["sections"][0]["options"]), 48)
        self.assertEqual(self.reports[0]["data"]["returned"], 48)
        self.assertEqual(len(self.provider.calls), 1)
        self.chat(calls(("update_trip", dict(select_position=42))))
        self.assertEqual(self.reports[0]["data"]["selected"], ["flight"])

    def test_tool_schemas_preserve_optional_nulls_and_required_inputs(self):
        schemas = {d["function"]["name"]: d["function"]["parameters"] for d in production_registry().definitions}
        for name, model in (("update_trip", Update), ("search_travel", SearchTravel)):
            raw = model.model_json_schema()
            for field, spec in raw["properties"].items():
                with self.subTest(tool=name, field=field):
                    self.assertEqual({"type": "null"} in spec.get("anyOf", []),
                                     {"type": "null"} in schemas[name]["properties"][field].get("anyOf", []))
        self.assertEqual(Update(budget=None).model_dump(exclude_none=True), Update().model_dump(exclude_none=True))
        self.assertIn("services", schemas["search_travel"]["required"])
        for args in ({}, {"services": None}, {"services": []}):
            with self.assertRaises(ValidationError):
                SearchTravel.model_validate(args, strict=True)

    def test_preferences_are_text_with_legacy_list_support(self):
        update = next(d["function"] for d in production_registry().definitions if d["function"]["name"] == "update_trip")
        props = update["parameters"]["properties"]
        for field in ("activity_preferences", "flight_preferences", "hotel_preferences"):
            with self.subTest(field=field):
                self.assertEqual(props[field]["anyOf"], [{"type": "string"}, {"type": "null"}])
                for value, expected in (("Quiet, except on weekends.", "Quiet, except on weekends."),
                                        (["quiet", "central"], "quiet, central"), ([], "")):
                    parsed = Update.model_validate({field: value}, strict=True)
                    self.assertEqual(getattr(parsed, field), expected)
                for invalid in (23, {"interest": "quiet"}, [42]):
                    with self.assertRaises(ValidationError):
                        Update.model_validate({field: invalid}, strict=True)
        self.assertEqual(Update(hotel_requirements="pool").hotel_requirements, ["pool"])
        self.assertEqual(Update(hotel_requirements=["pool", "wifi"]).hotel_requirements, ["pool", "wifi"])

    def test_legacy_dataset_and_criteria_upgrade_together(self):
        old = {"activity_preferences": ["art", "gardens"]}
        saved = Dataset.model_validate(dict(trip=old, criteria=old, result={"section": "activity", "status": "ok"}))
        self.assertEqual(saved.trip.activity_preferences, "art, gardens")
        self.assertEqual(saved.criteria["activity_preferences"], saved.trip.activity_preferences)

    def test_literal_ranking_does_not_reward_excluded_words_or_partial_matches(self):
        item = ActivityOption(id="test", title="City Art Museum", source_url="https://example.com", currency="INR")
        self.assertEqual(rank_matches(item, "art museum"), 1)
        for interest in ("skip the art museum", "I like galleries, but avoid the museum", "art mus", None):
            self.assertEqual(rank_matches(item, interest), 0)

    def test_long_preferences_survive_turns_and_clear_independently(self):
        text = ("I enjoy historical and classy places, especially small local heritage buildings where I can "
                "walk around at my own pace, but skip museums.")
        notes = dict(activity_preferences=text, hotel_preferences="Quiet, but near the centre.",
                     flight_preferences="सुबह की उड़ान बेहतर है।", hotel_requirements=["wifi"])
        self.chat(calls(("update_trip", notes)))
        data = self.chat(calls(("update_trip", {"clear": ["hotel_preferences"]}),
                               ("retrieve_memory", {"section": "trip"})))
        self.assertEqual(self.reports[-1]["data"]["trip"]["activity_preferences"], text)
        context = self.model.invoke.call_args.args[0][1].content
        self.assertIn(text, context)
        for field, value in notes.items():
            self.assertEqual(data["trip"][field], None if field == "hotel_preferences" else value)

    def test_preference_evidence_and_curated_itinerary(self):
        notes = "I want green open spaces, but please avoid museums."
        name, args = setup("art")
        args["activity_preferences"] = notes
        data = self.chat(calls((name, args), search("activity", focus="parks and lakes")),
                         calls(("query_results", {"dataset_id": "activity", "positions": [1, 6]})),
                         calls(("build_itinerary", {"activity_dataset": "last_query"}), show("itinerary")))
        self.assertEqual(data["trip"]["activity_preferences"], notes)
        page = self.reports[1]["data"]
        self.assertIn("details", set(page["columns"]) | set(page.get("shared_by_preview_rows", {})))
        self.assertEqual(self.provider.calls[0][1]["q"], "parks and lakes attractions in Jaipur")
        self.assertEqual({o["title"] for o in data["sections"][0]["options"]}, {"Park", "Lake"})
        self.assertEqual(len(self.provider.calls), 1)

    def test_hotel_soft_text_does_not_override_required_amenities(self):
        name, args = setup("pool")
        args["hotel_preferences"] = "I'd prefer a garden, if possible."
        data = self.chat(calls((name, args), search("hotel")), calls(show("hotel")))
        self.assertIn("amenities", self.reports[1]["data"]["columns"])
        self.assertTrue(data["sections"][0]["options"])
        self.assertNotIn("Garden", [o["title"] for o in data["sections"][0]["options"]])

    def test_form_accepts_legacy_lists_and_can_clear_text(self):
        def submit(changes, clear):
            request = dict(thread_id=self.thread, turn_id=str(uuid4()),
                           search=dict(sections=["activity"], changes=changes, clear=clear))
            result = self.client.post("/chat", json=request, headers=self.headers)
            self.assertEqual(result.status_code, 200)
            return result.json()["trip"]["activity_preferences"]
        self.assertEqual(submit(dict(activity_preferences=["forts", "gardens"]), []), "forts, gardens")
        self.assertEqual(submit(dict(activity_preferences="I like art, but avoid crowds."), []),
                         "I like art, but avoid crowds.")
        self.assertIsNone(submit({}, ["activity_preferences"]))
        self.model.invoke.assert_not_called()

    def test_full_trip_offset_does_not_supply_a_stay_length(self):
        data = self.chat(calls(("update_trip", dict(origin="Delhi", destination="Jaipur", services=list(FULL),
                                                     activity_preferences="historical")),
                               ("resolve_dates", dict(target="departure_date", unit="days", value=6)),
                               search("flight")))
        self.assertEqual(data["trip"]["activity_preferences"], "historical")
        self.assertEqual(data["trip"]["departure_date"], "2026-12-25")
        for field in ("return_date", "days", "nights"):
            self.assertIsNone(data["trip"][field])
        self.assertEqual(self.reports[-1]["status"], "needs_input")
        self.assertFalse(self.provider.calls)
        self.assertFalse(data["sections"])

    def test_rejected_tool_request_retries_only_model(self):
        response = httpx.Response(400, request=httpx.Request("POST", "https://example.com"))
        error = BadRequestError("rejected", response=response, body={"code": "tool_use_failed",
                                                                      "failed_generation": "private-payload"})
        data = self.chat(calls(setup("economy"), search("flight")), error, calls(show("flight")), stream=True)
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.model.invoke.call_count, 4)
        corrected = self.model.invoke.call_args_list[2].args[0]
        self.assertIn("rejected before execution", corrected[0].content)
        self.assertNotIn("private-payload", str(corrected) + str(self.events))
        self.assertTrue(data["sections"][0]["options"])

    def test_rejected_tool_request_stops_after_one_correction_and_can_retry(self):
        response = httpx.Response(400, request=httpx.Request("POST", "https://example.com"))
        error = BadRequestError("rejected", response=response, body={"error": {"code": "tool_use_failed",
                                                                               "failed_generation": "private-payload"}})
        self.model.invoke.side_effect = [error, error, AIMessage(content="How many nights?")]
        request = dict(thread_id=self.thread, turn_id=str(uuid4()), prompt="Synthetic trip")
        failure = self.client.post("/chat", headers=self.headers, json=request)
        self.assertEqual(failure.status_code, 502)
        self.assertIn("planning tool", failure.json()["detail"])
        self.assertNotIn("private-payload", failure.text)
        self.assertEqual(self.model.invoke.call_count, 2)
        retry = self.client.post("/chat", headers=self.headers, json=request)
        self.assertEqual(retry.json()["reply"], "How many nights?")
        self.assertFalse(self.provider.calls)

    def test_unrelated_bad_request_is_not_retried(self):
        response = httpx.Response(400, request=httpx.Request("POST", "https://example.com"))
        self.model.invoke.side_effect = BadRequestError("bad model", response=response, body={"code": "model_error"})
        request = dict(thread_id=self.thread, turn_id=str(uuid4()), prompt="Synthetic trip")
        failure = self.client.post("/chat", headers=self.headers, json=request)
        self.assertEqual(failure.status_code, 502)
        self.assertIn("model request", failure.json()["detail"])
        self.model.invoke.assert_called_once()

    def test_retry_waits_for_model_only_after_presentation(self):
        response = httpx.Response(429, headers={"retry-after": "1"}, request=httpx.Request("POST", "https://example.com"))
        error = RateLimitError("limited", response=response, body=None)
        with patch("core.supervisor.sleep") as delay:
            data = self.chat(calls(setup("economy"), search("flight"), show("flight")), error)
        delay.assert_called_once()
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.model.invoke.call_count, 3)
        self.assertEqual(data["completion"]["status"], "complete")
        self.assertTrue(data["sections"])

    def test_planning_uses_selected_query_and_rejects_wrong_service(self):
        self.chat(calls(setup("strict"), search(*FULL)))
        data = self.chat(calls(("query_results", dict(dataset_id="hotel", name="Garden")),
                               ("compare_plans", dict(hotel_dataset="last_query")), show("plans")))
        self.assertTrue(data["comparison"]["plans"])
        self.assertTrue(all(p["hotel"]["title"] == "Garden" for p in data["comparison"]["plans"]))
        self.chat(calls(("build_itinerary", dict(activity_dataset="hotel"))))
        self.assertEqual(self.reports[0]["status"], "needs_input")

    def test_error_retry_and_model_outage(self):
        self.provider.fault = "hotel"
        data = self.chat(calls(setup("pool"), search("hotel")))
        self.assertEqual(data["retryable_sections"], ["hotel"])
        self.provider.fault = ""
        payload = dict(thread_id=self.thread, turn_id=str(uuid4()), retry_sections=["hotel"])
        data = self.client.post("/chat", headers=self.headers, json=payload).json()
        self.assertEqual(data["sections"][0]["status"], "ok")
        data = self.chat(calls(setup("business"), search("flight"), show("flight")), end=TimeoutError())
        self.assertIn("summary", data["reply"])
        self.assertTrue(data["sections"][0]["options"])

    def test_single_native_call_batches_known_details_without_trip_update(self):
        gate = Barrier(2, timeout=3)
        def concurrent(params):
            gate.wait()
            return self.provider.search(params)
        with patch("providers.serp_flight.serp_search", concurrent), patch("providers.serp_hotel.serp_search", concurrent):
            data = self.chat(calls(search("flight", "hotel", origin="Delhi", destination="Jaipur",
                departure_airport="DEL", arrival_airport="JAI", departure_date="2027-01-09",
                nights=3, cabin="business", hotel_preferences="quiet")),
                end=AIMessage(content="Here is the comparison."))
        self.assertEqual(self.model.invoke.call_count, 2)
        self.assertEqual(data["reply"], "Here is the comparison.")
        self.assertEqual(set(self.reports[0]["data"]["services"]), {"flight", "hotel"})
        self.assertEqual(dict(self.provider.calls)["flight"]["travel_class"], 3)
        self.assertEqual(dict(self.provider.calls)["hotel"]["check_out_date"], "2027-01-12")
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(data["trip"]["hotel_preferences"], "quiet")

    def test_direct_batch_validates_before_spending_provider_quota(self):
        for invalid in (dict(departure_date="2027-02-30"), dict(departure_date="2027-02-04", nights=0)):
            self.chat(calls(search("flight", "hotel", origin="Delhi", destination="Jaipur", **invalid)))
            self.assertEqual(self.reports[0]["status"], "needs_input")
            self.assertFalse(self.provider.calls)

    def test_grouped_display_returns_each_count_to_the_supervisor_once(self):
        result = self.chat(calls(search("flight", "hotel", origin="DEL", destination="Jaipur", arrival_airport="JAI",
                                        departure_date="2027-01-09", nights=3)),
                           calls(show(["hotel", "flight", "hotel"], 1)))
        self.assertEqual(self.model.invoke.call_count, 3)
        self.assertEqual([(s["section"], len(s["options"])) for s in result["sections"]],
                         [("flight", 1), ("hotel", 1)])
        self.assertEqual(self.reports[-1]["count"], 2)
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(list(self.reports[-1]["data"]["services"]), ["hotel", "flight"])

    def test_grouped_display_keeps_success_when_other_search_fails(self):
        self.provider.fault = "hotel"
        result = self.chat(calls(search("flight", "hotel", origin="DEL", destination="Jaipur", arrival_airport="JAI",
                                        departure_date="2027-01-09", nights=3)),
                           calls(show(["flight", "hotel"], 1)))
        self.assertEqual(self.reports[-1]["status"], "partial")
        self.assertEqual(result["completion"]["displayed"], ["flight"])
        self.assertEqual(result["completion"]["unavailable"], ["hotel"])

    def test_interrupted_after_parallel_lookup_resumes_without_research(self):
        r = self.chat(calls(search("flight", "hotel", origin="DEL", destination="Jaipur", arrival_airport="JAI",
                                   departure_date="2027-01-09", nights=3)), end=TimeoutError())
        self.assertIn("flight", r["reply"])
        self.assertIn("hotel", r["reply"])
        self.assertEqual(r["completion"]["status"], "partial")
        self.assertEqual(r["sections"], [])
        self.provider.calls.clear()
        r = self.chat(calls(show(["flight", "hotel"], 1)))
        self.assertEqual(len(r["sections"]), 2)
        self.assertFalse(self.provider.calls)
