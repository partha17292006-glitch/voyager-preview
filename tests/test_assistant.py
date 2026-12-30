"""Offline integration checks through the signed-in production chat and editor endpoints."""

import json
import os
import unittest
from uuid import uuid4
from datetime import date
from threading import Barrier
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from groq import APIConnectionError, BadRequestError, RateLimitError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import test_my_trips
from assistant.catalog import Catalog, order
from assistant.contracts import Inputs, Job, Result
from assistant.discovery import Area
from assistant.dispatch import Turn, handlers, prepare
from assistant.engine import tool_text
from assistant.places import itinerary
from assistant.prompt import definition, edit_definition, instructions, web_definition
from core import turn_limits
from core.supervisor import MAX_CONTEXT_CHARS, WRAP_UP
from main import create_app
from providers.provider import ProviderError
from schemas.planner import ActivityOption, FlightOption, HotelOption, SectionResult


def sample(*args):
    options = [
        ActivityOption(
            id=str(i),
            title=name,
            source_url="https://example.org/",
            currency="INR",
            coordinates=(28.6, 77.2 + i / 100),
            price=100 * (1 + i),
        )
        for i, name in enumerate(("Fort", "Garden", "Gallery"))
    ]
    return Result(sections=[SectionResult(section="activity", status="ok", options=options)])


class Script:
    def __init__(self):
        self.responses = []
        self.seen = []
        self.choices = []  # tool_choice of the binding behind each request

    def bind_tools(self, definitions, **kwargs):
        if not hasattr(self, "definitions"):
            self.definitions = definitions
        return Bound(self, {"tools": definitions, **kwargs})

    def invoke(self, messages):
        self.seen.append(list(messages))
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, AIMessage):
            return answer
        if isinstance(answer, str):
            return AIMessage(content=answer)
        return AIMessage(content="", tool_calls=[dict(id="test", name="assist", args=answer)])


class Bound:
    """Like a real binding: its own kwargs, the script's replies."""

    def __init__(self, script, kwargs):
        self.script, self.kwargs = script, kwargs

    def invoke(self, messages):
        self.script.choices.append(self.kwargs.get("tool_choice"))
        return self.script.invoke(messages)


DISCOVER = {"calls": [{"tool": "itinerary", "action": "local", "area": "Delhi"}]}
UNCHECKED = "An amount or reference in this reply could not be checked."
UNSOURCED = "The search returned nothing, so this reply is not checked against a source."
REJECTED = "Some requested details could not be matched. Please check the selection."
LIMITED = "The search limit for this message was reached, so some requested lookups did not run."
REVIEW = "Nothing has been saved yet. Review the changes and press Apply."
ASK = Result(
    status="needs_input",
    message="Which town?",
    sections=[SectionResult(section="activity", status="needs_input", message="Which town?")],
)


def search(area):
    return {"calls": [dict(DISCOVER["calls"][0], area=area)]}


class Chat(unittest.TestCase):
    access = test_my_trips.Web.access
    new = test_my_trips.Web.new
    put = test_my_trips.Web.put
    payload = test_my_trips.Web.payload

    def setUp(self):
        test_my_trips.Web.setUp(self)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "VOYAGER_ENGINE": "assistant",
                    "TAVILY_API_KEY": "offline",
                    "VOYAGER_PLACE_WEB_SEARCH": "1",
                    "VOYAGER_ASSISTANT_WEB_LIMIT": "3",
                },
            )
        )
        self.model = Script()
        self.lookup = self.enterContext(patch("assistant.places.itinerary", side_effect=sample))
        self.c = self.enterContext(
            TestClient(
                create_app(model=self.model, database=self.path, accounts=True), base_url="https://testserver"
            )
        )
        self.c.headers["X-Voyager"] = "1"
        self.access(self.c, "alice", self.owner)

    def ask(self, payload):
        r = self.c.post("/chat", json=payload)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def landmark_fixture(self):
        self.lookup.side_effect = itinerary
        self.enterContext(patch.dict(os.environ, {"GEOAPIFY_API_KEY": "offline"}))
        web = self.enterContext(
            patch(
                "providers.tavily.request_json",
                return_value={
                    "results": [
                        dict(title="Delhi", content="Visit Red Fort.", url="https://tourism.example/red")
                    ]
                },
            )
        )
        geo = self.enterContext(
            patch(
                "assistant.discovery.request_json",
                return_value={
                    "results": [
                        dict(
                            name="Red Fort",
                            city="Delhi",
                            result_type="amenity",
                            lat=28.65,
                            lon=77.24,
                            place_id="f",
                        )
                    ]
                },
            )
        )
        self.enterContext(
            patch(
                "assistant.enrichment.landmark_photos",
                return_value=[
                    {
                        "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Fort.jpg",
                        "credit": "https://commons.wikimedia.org/wiki/File:Fort.jpg",
                    }
                ],
            )
        )
        self.model.responses.append(
            AIMessage(
                content="", tool_calls=[dict(id="s", name="web_search", args={"queries": ["Delhi sights"]})]
            )
        )
        return web, geo

    def test_web_cards_then_schedule_in_same_conversation(self):
        web, geo = self.landmark_fixture()
        self.model.responses += [
            "Try [Red Fort | Delhi | w1].",
            {"calls": [dict(tool="itinerary", action="schedule", refs=["r1.1"], days=1)]},
            "Enjoy [r2.1].",
        ]
        first = self.ask(self.payload("What should I visit in Delhi?"))
        self.lookup.assert_not_called()
        self.assertEqual(first["completion"]["status"], "complete")
        section = first["sections"][0]
        self.assertFalse(section.get("days"))
        card = section["options"][0]
        self.assertEqual(card["title"], "Red Fort")
        self.assertEqual(card["coordinates"], [28.65, 77.24])
        self.assertIn("File:Fort.jpg", card["photo"]["credit"])
        self.assertEqual(card["guide_urls"], ["https://tourism.example/red"])
        second = self.ask(self.payload("Put that on a one-day itinerary"))
        self.assertEqual(second["sections"][0]["days"][0]["activity_ids"], [card["id"]])
        self.lookup.assert_called_once()
        web.assert_called_once()
        geo.assert_called_once()

    def test_same_turn_schedule_uses_only_supported_selections(self):
        web, geo = self.landmark_fixture()
        self.model.responses += [
            {
                "calls": [
                    dict(
                        tool="itinerary",
                        action="schedule",
                        days=2,
                        pace="relaxed",
                        category="heritage",
                        evidence=["hours", "rating"],
                        places=["Red Fort | Delhi | w1", "Unknown | Delhi | w1"],
                    )
                ]
            },
            "Day 1 [Red Fort | Delhi | w1]. Day 2 Unknown.",
        ]
        response = self.ask(self.payload("Plan two days in Delhi"))
        self.assertEqual(response["completion"]["status"], "partial")
        (section,) = response["sections"]
        self.assertEqual(len(section["days"]), 2)
        self.assertEqual(len(section["days"][0]["visits"]), 1)
        self.assertIn("omitted", section["message"])
        self.assertEqual([o["title"] for o in section["options"]], ["Red Fort"])
        self.assertEqual(response["reply"], "Day 1 Red Fort [1]. Day 2 Unknown.")
        self.assertIn("Could not match to a map location: Unknown.", response["assistant"]["notes"])
        self.assertIn('"option":"r1.1"', self.model.seen[-1][-1].content)
        web.assert_called_once()
        geo.assert_called_once()

    @patch("providers.tavily.request_json")
    def test_web_search_read_and_cite_without_cards(self, request):
        url = "https://tourism.example/near-puri"
        request.side_effect = [
            {"results": [dict(title="Village guide", content="A craft village near Puri.", url=url)]},
            {"results": [dict(url=url, raw_content="Raghurajpur has craft workshops.")]},
        ]
        self.model.responses += [
            AIMessage(
                content="",
                tool_calls=[dict(id="s", name="web_search", args={"queries": ["craft villages near Puri"]})],
            ),
            AIMessage(content="", tool_calls=[dict(id="r", name="web_search", args={"read": ["w1"]})]),
            "Visit Raghurajpur for craft workshops [w1]. [w99]",
        ]
        reply = self.ask(self.payload("Can you suggest some places near Puri?"))
        self.lookup.assert_not_called()
        self.assertIn("craft workshops", self.model.seen[2][-1].content)
        self.assertEqual(request.call_args.kwargs["json"]["urls"], [url])
        self.assertIn("Raghurajpur for craft workshops [1]", reply["reply"])
        self.assertNotIn("w99", reply["reply"])
        self.assertEqual(reply["assistant"]["links"], {"[1] tourism.example": url})
        self.assertEqual(reply["completion"]["status"], "complete")

    @patch("providers.tavily.request_json")
    def test_web_and_assist_share_evidence_and_keep_protocol_order(self, request):
        request.return_value = {
            "results": [dict(title="Delhi", content="Fort", url="https://example.org/fort")]
        }
        self.model.responses += [
            AIMessage(
                content="",
                tool_calls=[
                    dict(id="a", name="assist", args=DISCOVER),
                    dict(id="s", name="web_search", args={"queries": ["Delhi monuments"]}),
                ],
            ),
            "Visit [r1.1] [w1].",
        ]
        reply = self.ask(self.payload("Find Delhi monuments and show on map"))
        self.assertEqual([m.tool_call_id for m in self.model.seen[1][-2:]], ["a", "s"])
        self.assertIn("example.org", str(self.model.seen[1][-1].content))
        self.assertIn("Fort [1]", reply["reply"])
        request.assert_called_once()

    @patch("providers.tavily.request_json")
    def test_empty_web_evidence_keeps_the_reply_and_says_it_is_unchecked(self, request):
        for outcome in ({"results": []}, ProviderError("Tavily", retryable=False, status=429)):
            with self.subTest(outcome=outcome):
                request.side_effect = [outcome]
                self.model.responses += [
                    AIMessage(
                        content="",
                        tool_calls=[dict(id="s", name="web_search", args={"queries": ["quiet walks"]})],
                    ),
                    "Early mornings are usually quietest.",
                ]
                reply = self.ask(self.payload("Find a quiet walk"))
                self.assertEqual(reply["reply"], "Early mornings are usually quietest.")
                self.assertEqual(reply["assistant"]["notes"], [UNSOURCED])
                self.assertFalse(reply["assistant"]["links"])

    def test_plain_answer_keeps_its_words_and_notes_an_unchecked_amount(self):
        for text, notes in (
            ("A metro token is about ₹60.", [UNCHECKED]),
            ("मेट्रो से जाना सबसे आसान है।\n\n- सुबह निकलें", []),
        ):
            self.model.responses.append(text)
            reply = self.ask(self.payload("How do I get around?"))
            self.assertEqual((reply["reply"], reply["assistant"]["notes"]), (text, notes))

    @patch("providers.tavily.request_json")
    def test_price_on_a_cited_page_stays_and_uncited_gets_a_note(self, request):
        request.return_value = {
            "results": [dict(title="Fort", content="Entry Rs.35 per head.", url="https://example.org/a")]
        }
        for cite, notes in ((" [w1]", []), ("", [UNCHECKED])):
            self.model.responses += [
                AIMessage(
                    content="", tool_calls=[dict(id="s", name="web_search", args={"queries": ["fort fee"]})]
                ),
                f"Entry costs ₹35{cite}. Closed Mondays.",
            ]
            reply = self.ask(self.payload("What is the entry fee?"))
            self.assertEqual(reply["reply"], "Entry costs ₹35" + (" [1]" if cite else "") + ". Closed Mondays.")
            self.assertEqual(reply["assistant"]["notes"], notes)

    def test_traveler_budget_is_not_a_price_claim(self):
        question = "Is ₹40,000 for both of you?"
        self.model.responses += [question, "₹40,000 is workable."]
        for prompt, text in (("We have 40k for Goa", question), ("Is that enough?", "₹40,000 is workable.")):
            reply = self.ask(self.payload(prompt))
            self.assertEqual((reply["reply"], reply["assistant"]["notes"]), (text, []))

    def test_amounts_the_tools_computed_are_supported(self):
        from assistant.handoff import _issue

        party = dict(adults=2, child_ages=[], destination="Delhi")
        flight = FlightOption(
            id="x",
            title="Test flight",
            price=9000,
            currency="INR",
            source_url="",
            departure="2027-02-01T06:00",
            arrival="2027-02-01T08:30",
            return_departure="2027-02-03T17:00",
            return_arrival="2027-02-03T19:30",
        )
        hotel = HotelOption(id="h", title="North", source_url="", price=6100, currency="INR")
        entries = [
            ("flights", Result(
                sections=[SectionResult(section="flight", status="ok", options=[flight])],
                facts={"basis": dict(price_basis="party_fare", **party)},
            )),
            ("stays", Result(
                message="A ₹700 city tax is extra.",
                sections=[SectionResult(section="hotel", status="ok", options=[hotel])],
                facts={"basis": dict(price_basis="whole_stay", nights=2, check_in="2027-02-01",
                                     check_out="2027-02-03", **party)},
            )),
        ]
        token = _issue(self.c.headers["X-Voyager-Account"], entries=entries)
        calls = [dict(tool="flights", action="reuse", source_ref="r1"),
                 dict(tool="stays", action="reuse", source_ref="r2")]
        text = "Subtotal ₹15,100, which is ₹100 over. City tax ₹700 is extra."
        self.model.responses += [dict(calls=calls, draft=True, budget=15000, currency="INR"), text]
        reply = self.ask(dict(self.payload("Draft it"), discussion=token))
        self.assertEqual(reply["assistant"]["draft"]["known_minor"], 1510000)
        self.assertEqual(reply["reply"], text)
        self.assertNotIn(UNCHECKED, reply["assistant"]["notes"])

    def test_stops_that_do_not_fit_are_named(self):
        from assistant.handoff import _issue

        self.lookup.side_effect = itinerary
        self.enterContext(patch("assistant.places.road_matrix", return_value={}))
        token = _issue(self.c.headers["X-Voyager-Account"], entries=[("places", sample())])
        call = dict(tool="itinerary", action="schedule", refs=["r1.1", "r1.2", "r1.3"], end_time="11:00", days=1)
        self.model.responses += [{"calls": [call]}, "Only one fits before 11."]
        reply = self.ask(dict(self.payload("One morning until 11"), discussion=token))
        self.assertEqual(reply["reply"], "Only one fits before 11.")
        self.assertIn("Did not fit in the schedule: Garden, Gallery.", reply["assistant"]["notes"])
        self.assertIn('"title":"Garden","reason"', self.model.seen[-1][-1].content)

    def test_shared_stop_reference_shows_its_title(self):
        trip = self.put(self.c, self.new(self.c), title="Lunch", status="booked")
        self.model.responses.append("Keep [s1] and skip [s2] today.")
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-12")
        reply = self.ask(dict(self.payload("What should I keep?"), attachment=attachment))
        self.assertEqual(reply["reply"], "Keep Lunch and skip today.")
        self.assertIn(UNCHECKED, reply["assistant"]["notes"])

    def test_discover_reuse_and_replay(self):
        self.assertEqual([d["function"]["name"] for d in self.model.definitions], ["assist", "edit_trip", "web_search"])
        self.model.responses += [DISCOVER, "Try [r1.2].", "[r1.2] is the second suggestion."]
        first = self.payload("दिल्ली में कहाँ घूमूँ?")
        reply = self.ask(first)
        self.assertEqual(reply["reply"], "Try Garden.")
        self.assertFalse(reply["sections"][0]["days"])
        self.assertEqual(reply, self.ask(first))
        self.assertIsInstance(self.model.seen[1][-1], ToolMessage)
        self.assertIn("Garden", self.ask(self.payload("Which is second?"))["reply"])
        self.assertEqual(self.lookup.call_count, 1)

    def test_rejected_followup_recovers_before_place_lookup(self):
        error = BadRequestError(
            "rejected",
            response=httpx.Response(400, request=httpx.Request("POST", "https://example.org/")),
            body={
                "error": {
                    "code": "tool_use_failed",
                    "message": "tool assist missing properties: calls private-text",
                    "failed_generation": "private-payload",
                }
            },
        )
        self.model.responses += [
            "Try the coast.",
            error,
            {"calls": [{"tool": "itinerary", "action": "local", "area": "Odisha"}]},
            "I recommend [r1.2].",
        ]
        self.ask(self.payload("Suggest the best tourist places in Odisha"))
        reply = self.ask(self.payload("use tool and answer"))
        self.assertEqual(reply["reply"], "I recommend Garden.")
        self.lookup.assert_called_once()
        self.assertEqual(self.lookup.call_args.args[0].area, "Odisha")
        self.assertFalse(reply["sections"][0]["days"])
        self.assertIn("even for a single search", self.model.seen[2][0].content)
        self.assertNotIn("private-", str(self.model.seen))
        spec = self.model.definitions[0]["function"]["parameters"]
        self.assertEqual(spec["required"], ["calls"])
        item = spec["properties"]["calls"]["items"]
        self.assertEqual(item["required"], ["tool", "action"])
        self.assertNotIn("anyOf", item)
        for name, (schema, _) in handlers().items():
            self.assertIn(name, item["properties"]["tool"]["enum"])
            for action in schema.model_json_schema()["properties"]["action"]["enum"]:
                self.assertIn(action, self.model.seen[0][0].content)

    def test_discovery_without_result_references_keeps_cards(self):
        self.model.responses += [DISCOVER, "Mornings are best for all three."]
        reply = self.ask(self.payload("What is worth visiting in Delhi?"))
        self.assertEqual(reply["reply"], "Mornings are best for all three.")
        self.assertEqual(reply["assistant"]["notes"], [])
        self.assertEqual(len(reply["sections"][0]["options"]), 3)
        self.lookup.assert_called_once()
        self.assertEqual(len(self.model.seen), 2)

    def test_failed_or_empty_place_search_keeps_the_reply_and_says_it_is_unchecked(self):
        for status in ("error", "empty"):
            with self.subTest(status=status):
                note = "No verified matches." if status == "empty" else "Place search unavailable."
                self.lookup.side_effect = [
                    Result(
                        status=status,
                        message=note,
                        sections=[SectionResult(section="activity", status=status, message=note)],
                    )
                ]
                self.model.responses += [DISCOVER, "The old town is pleasant on foot."]
                reply = self.ask(self.payload("Use the tool to find places"))
                self.assertEqual(reply["reply"], "The old town is pleasant on foot.")
                self.assertIn(UNSOURCED, reply["assistant"]["notes"])
                self.assertFalse(reply["sections"][0]["options"])

    def test_successful_second_lookup_survives_first_place_failure(self):
        unavailable = Result(
            status="error",
            sections=[SectionResult(section="activity", status="error", message="Ratings unavailable.")],
        )
        self.lookup.side_effect = [unavailable, sample()]
        rated = {"calls": [dict(DISCOVER["calls"][0], evidence="rating")]}
        self.model.responses += [rated, DISCOVER, "Try [r2.2]. Ratings unavailable."]
        reply = self.ask(self.payload("Find sights, with ratings if available"))
        self.assertEqual(reply["reply"], "Try Garden. Ratings unavailable.")
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertEqual(len(reply["sections"][1]["options"]), 3)

    def test_blank_supervisor_recovers_in_same_round_without_searching(self):
        question = "is there any glight to bhubaneshwar 4 days later"
        self.model.responses += [
            AIMessage(content=" ", usage_metadata=dict(input_tokens=100, output_tokens=8, total_tokens=108)),
            AIMessage(
                content="Which city are you flying from?",
                usage_metadata=dict(input_tokens=120, output_tokens=9, total_tokens=129),
            ),
        ]
        response = self.c.post("/chat/stream", json=self.payload(question))
        events = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(events[-1]["response"]["reply"], "Which city are you flying from?")
        steps = [e for e in events if e.get("type") == "step" and e.get("status") == "done"]
        self.assertEqual([e["data"]["tokens"] for e in steps if e["kind"] == "model"], [237])
        self.assertEqual(sum(e["kind"] == "model_attempt" for e in steps), 2)
        self.assertFalse(any(e["kind"] in ("tool", "provider") for e in steps))
        self.assertEqual(self.model.seen[1][-1].content, question)
        self.assertNotEqual(self.model.seen[0][0].content, self.model.seen[1][0].content)

    def test_persistent_blank_has_failed_status_and_does_not_loop(self):
        self.model.responses += ["", AIMessage(content=[])]
        reply = self.ask(self.payload("Any flights into BBI in four days?"))
        self.assertEqual(reply["completion"]["status"], "failed")
        self.assertEqual(len(self.model.seen), 2)
        self.lookup.assert_not_called()

    def test_text_block_is_not_empty_and_internal_blocks_stay_hidden(self):
        self.model.responses.append(
            AIMessage(
                content=[
                    {"type": "reasoning", "text": "private"},
                    {"type": "text", "text": "Where are you starting?"},
                ]
            )
        )
        reply = self.ask(self.payload("Can I fly there next Friday?"))
        self.assertEqual(reply["reply"], "Where are you starting?")
        self.assertEqual(len(self.model.seen), 1)

    def test_filtered_reply_not_retried(self):
        self.model.responses.append(
            AIMessage(content="", response_metadata={"finish_reason": "content_filter"})
        )
        reply = self.ask(self.payload("Check travel options"))
        self.assertEqual(reply["completion"]["status"], "failed")
        self.assertEqual(len(self.model.seen), 1)

    def test_blank_after_lookup_never_repeats_provider(self):
        self.model.responses += [DISCOVER, "", "Try [r1.1]."]
        reply = self.ask(self.payload("Suggest a landmark"))
        self.assertEqual(reply["reply"], "Try Fort.")
        self.assertEqual(reply["completion"]["status"], "complete")
        self.assertIsInstance(self.model.seen[2][-1], ToolMessage)
        self.lookup.assert_called_once()

    def test_only_one_empty_retry_per_turn_and_preserve_cards(self):
        self.model.responses += ["", DISCOVER, ""]
        reply = self.ask(self.payload("What can I see?"))
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertEqual(len(reply["sections"][0]["options"]), 3)
        self.assertEqual(len(self.model.seen), 3)
        self.lookup.assert_called_once()

    @patch("assistant.flights.serp_flight")
    def test_missing_departure_keeps_tool_question_on_blank_summary(self, provider):
        self.model.responses += [
            {"calls": [dict(tool="flights", action="quote", destination="Bhubaneswar", outbound=[4])]},
            "",
            "",
        ]
        reply = self.ask(self.payload("flight to Bhubaneswar in four days"))
        self.assertEqual(reply["completion"]["status"], "needs_input")
        self.assertIn("origin", reply["reply"])
        provider.assert_not_called()

    def test_direct_answer(self):
        self.model.responses.append("A stop between flights.")
        self.assertIn("stop", self.ask(self.payload("Explain a layover"))["reply"])
        self.lookup.assert_not_called()

    def test_owner_pilot_routes_other_users_to_v5(self):
        with patch.dict(os.environ, {"VOYAGER_ASSISTANT_ACCOUNTS": ""}):
            with TestClient(
                create_app(model=self.model, database=self.path, accounts=True), base_url="https://testserver"
            ) as pilot:
                pilot.headers["X-Voyager"] = "1"
                pilot.cookies.update(self.c.cookies)
                self.assertIn('data-assistant="true"', pilot.get("/").text)
                pilot.cookies.clear()
                self.access(pilot, "traveler")
                self.assertNotIn("data-assistant", pilot.get("/").text)
                self.model.responses.append("A stop between flights.")
                r = pilot.post("/chat", json=self.payload("Explain a layover"))
                self.assertEqual(r.status_code, 200, r.text)
                self.assertFalse(r.json().get("assistant"))
                self.assertEqual(
                    422,
                    pilot.post("/chat", json=dict(self.payload("discuss"), discussion="fake")).status_code,
                )

    def test_shared_form_to_chat_and_reuse(self):
        from assistant.handoff import _issue

        token = _issue(self.c.headers["X-Voyager-Account"], entries=[("places", sample())])
        self.model.responses += ["I recommend [r1.1].", "[r1.2] is another option."]
        self.assertIn("Fort", self.ask(dict(self.payload("What is first?"), discussion=token))["reply"])
        self.assertIn("Garden", self.ask(self.payload("And second?"))["reply"])
        self.assertNotIn(token, str(self.model.seen))
        self.lookup.assert_not_called()

    def test_partial_when_last_model_call_times_out(self):
        self.model.responses += [DISCOVER, TimeoutError()]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertEqual(len(reply["sections"][0]["options"]), 3)

    def status_of(self, reply):
        return reply["completion"]["status"], reply["assistant"]["notes"]

    def test_local_lists_map_places_when_web_search_is_available(self):
        self.lookup.side_effect = itinerary
        park = ActivityOption(
            id="p", title="Park", source_url="", currency="INR", coordinates=(28.6, 77.2), details=["leisure.park"]
        )
        self.enterContext(
            patch("assistant.discovery.resolve_area", return_value=Area("Delhi", (28.6, 77.2), "p"))
        )
        self.enterContext(patch("assistant.discovery.nearby", return_value=[park]))
        self.enterContext(patch("assistant.discovery.landmarks", return_value=[]))
        self.model.responses += [DISCOVER, "Try [r1.1]."]
        reply = self.ask(self.payload("Parks in Delhi"))
        self.assertEqual(self.status_of(reply), ("complete", []))
        (section,) = reply["sections"]
        self.assertEqual([o["title"] for o in section["options"]], ["Park"])
        self.assertIn("do not show quality or popularity", section["message"])
        self.assertNotIn("Use web_search", json.dumps([reply, str(self.model.seen[-1][-1].content)]))

    def test_only_the_last_tool_rounds_rejections_count(self):
        bad = {"calls": [dict(DISCOVER["calls"][0], category="temples")]}
        for rounds, outcome in (
            ((bad, DISCOVER), ("complete", [])),
            ((DISCOVER, bad), ("partial", [REJECTED])),
        ):
            with self.subTest(outcome=outcome):
                self.model.responses += [*rounds, "Mornings are best."]
                self.assertEqual(self.status_of(self.ask(self.payload("Places in Delhi"))), outcome)

    def test_a_question_answered_by_a_later_lookup_is_closed(self):
        self.lookup.side_effect = [ASK, sample()]
        self.model.responses += [search("India"), search("Delhi"), "Try [r2.1]."]
        reply = self.ask(self.payload("Places please"))
        self.assertEqual(self.status_of(reply), ("complete", []))
        self.assertEqual([s["dataset_id"] for s in reply["sections"]], ["r2"])
        self.assertNotIn("Which town?", json.dumps(reply))

    def test_a_question_left_open_needs_input_and_shows_no_empty_card(self):
        self.lookup.side_effect = [ASK]
        self.model.responses += [search("India"), "Which town should I use?"]
        reply = self.ask(self.payload("Places please"))
        self.assertEqual(self.status_of(reply), ("needs_input", []))
        self.assertEqual(reply["sections"], [])

    def test_a_timeout_or_lost_connection_after_a_question_asks_it(self):
        lost = APIConnectionError(request=httpx.Request("POST", "https://example.org/"))
        for error in (TimeoutError(), lost):
            with self.subTest(error=type(error).__name__):
                self.lookup.side_effect = [ASK]
                self.model.responses += [search("India"), error]
                reply = self.ask(self.payload("Places please"))
                self.assertEqual(reply["reply"], "Which town?")
                self.assertEqual(self.status_of(reply), ("needs_input", []))
                self.assertEqual(reply["sections"], [])

    def test_one_answered_flight_job_does_not_close_the_other_jobs_question(self):
        unclear = dict(tool="flights", action="quote", destination="Bhubaneswar", outbound=[4])
        answered = dict(tool="flights", action="airports", destination="Delhi")
        for calls in ([unclear, answered], [answered, unclear]):
            with self.subTest(first=calls[0]["action"]):
                self.model.responses += [{"calls": calls}, "Where are you flying from?"]
                reply = self.ask(self.payload("Flights please"))
                self.assertEqual(reply["completion"]["status"], "needs_input")
        # Still open: a later success from a different tool is not an answer.
        self.model.responses += [{"calls": [unclear]}, DISCOVER, TimeoutError()]
        reply = self.ask(self.payload("Flights and sights"))
        self.assertEqual(reply["reply"], "What is your flight origin?")
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertTrue(reply["sections"][-1]["options"])
        # The same tool succeeding in a later round closes it.
        self.model.responses += [{"calls": [unclear]}, {"calls": [answered]}, "These airports serve Delhi."]
        self.assertEqual(self.ask(self.payload("Airports then"))["completion"]["status"], "complete")

    @patch("providers.tavily.request_json")
    def test_only_a_failed_web_lookup_marks_the_turn_partial(self, request):
        for args, outcome, status in (
            ({"read": ["w9"]}, {"results": []}, "complete"),
            ({"queries": ["mail a@example.com"]}, {"results": []}, "complete"),
            ({"queries": ["quiet walks"]}, ProviderError("Tavily", retryable=False, status=429), "partial"),
        ):
            with self.subTest(args=args):
                request.side_effect = [outcome]
                self.model.responses += [
                    AIMessage(content="", tool_calls=[dict(id="s", name="web_search", args=args)]),
                    "Early mornings are usually quietest.",
                ]
                self.assertEqual(self.ask(self.payload("Find a walk"))["completion"]["status"], status)

    def test_an_unmatched_recommendation_is_named_and_the_answer_is_complete(self):
        self.landmark_fixture()
        self.model.responses.append("Try [Red Fort | Delhi | w1] and [Old Well | Delhi | w1].")
        reply = self.ask(self.payload("What should I visit in Delhi?"))
        self.assertEqual(
            self.status_of(reply), ("complete", ["Could not match to a map location: Old Well."])
        )

    def propose(self):
        trip = self.put(self.c, self.new(self.c), title="Lunch", note="do-not-share", status="booked")
        self.model.responses += [
            DISCOVER,
            "Try [r1.2].",
            {"calls": [], "edits": [{"op": "add", "option": "r1.2"}]},
            "Review below.",
        ]
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-12")
        self.ask(dict(self.payload("Ideas"), attachment=attachment))
        payload = dict(self.payload("Add the second"), attachment=attachment)
        reply = self.ask(payload)
        self.assertNotIn("do-not-share", str(self.model.seen))
        self.assertIn("Lunch", str(self.model.seen))
        self.assertIn("proposal", reply["assistant"], reply)
        url = "/api/trips/" + trip["id"]
        self.assertEqual(trip, self.c.get(url).json())
        return url, dict(thread_id=self.trip, turn_id=payload["turn_id"], revision=trip["revision"]), trip

    def change_day(self, *rounds, title="Lunch"):
        """One message: a lookup, then each list of edits in its own tool round."""
        trip = self.put(self.c, self.new(self.c), title=title, status="booked" if title == "Lunch" else "planned")
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-12")
        requests = [r if isinstance(r, AIMessage) or "calls" in r else {"calls": [], "edits": r} for r in rounds]
        self.model.responses += [DISCOVER, *requests, "Done."]
        payload = dict(self.payload("Change my day"), attachment=attachment)
        reply = self.ask(payload)
        body = dict(thread_id=self.trip, turn_id=payload["turn_id"], revision=trip["revision"])
        return reply, "/api/trips/" + trip["id"], body

    def outcome(self, call):
        report = json.loads(self.model.seen[call][-1].content)
        return report.get("ready"), report.get("changes", report.get("message"))

    def test_edit_trip_prepares_a_change_and_says_what_to_do_when_no_day_is_shared(self):
        edit = AIMessage(
            content="", tool_calls=[dict(id="e", name="edit_trip", args={"edits": [{"op": "add_to_ideas", "option": "r1.1"}]})]
        )
        reply, _, _ = self.change_day({"calls": []}, edit)
        change = reply["assistant"]["proposal"]["changes"][0]
        self.assertEqual((change["title"], change["day"]), ("Fort", None))
        self.assertNotIn("No trip day is shared", self.model.seen[-1][0].content)
        self.assertIn("Only the shared day is visible", self.model.seen[-1][0].content)
        self.model.responses += [edit, "Use Add to trip on the card."]
        reply = self.ask(self.payload("save the first one to my trip"))
        self.assertIn("No trip day is shared", self.model.seen[-1][0].content)
        self.assertIn("Add to trip on its card", self.outcome(-1)[1])
        self.assertNotIn("proposal", reply["assistant"])

    def test_a_result_named_like_a_web_selection_is_used_without_a_new_lookup(self):
        reply, _, _ = self.change_day([{"op": "add_to_ideas", "option": "Fort | Delhi | r1.1"}])
        self.assertEqual(reply["assistant"]["proposal"]["changes"][0]["title"], "Fort")
        self.lookup.assert_called_once()
        self.landmark_fixture()
        places = ["Fort | Delhi | r1.1", "Red Fort | Delhi | w1"]
        self.model.responses += [
            {"calls": [dict(tool="itinerary", action="schedule", places=places, days=1)]},
            "- [Fort | Delhi | r1.1] – first.",
        ]
        reply = self.ask(self.payload("Schedule the first one and Red Fort"))
        self.assertEqual(reply["reply"], "- Fort – first.")
        self.assertEqual([o["title"] for o in reply["sections"][0]["options"]], ["Fort", "Red Fort"])
        self.assertEqual(len(reply["sections"][0]["days"][0]["visits"]), 2)
        self.assertEqual(reply["assistant"]["notes"], [])

    def test_a_place_named_in_the_message_can_be_added_without_a_search(self):
        web, geo = self.landmark_fixture()
        self.model.responses.clear()  # the fixture's own search
        trip = self.put(self.c, self.new(self.c, destinations=["Delhi"]), title="Lunch", start="12:00", end="13:00")
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-12")

        def edit(*options):
            edits = [dict(op="add", option=o, start="09:00", end="10:00") for o in options]
            return AIMessage(content="", tool_calls=[dict(id="e", name="edit_trip", args={"edits": edits})])

        self.model.responses += [edit("Red Fort | Delhi"), edit("Red Fort | Delhi"), "Ready."]
        reply = self.ask(dict(self.payload("add red fort at 9 for an hour"), attachment=attachment))
        self.assertEqual([c["title"] for c in reply["assistant"]["proposal"]["changes"]], ["Red Fort"])
        self.assertEqual([o["title"] for s in reply["sections"] for o in s["options"]], ["Red Fort"])
        web.assert_not_called()
        geo.assert_called_once()
        self.trip = str(uuid4())  # a new chat
        # A place named in an earlier reply was seen by the traveler too.
        self.model.responses += ["Try the Red Fort in Delhi.", edit("Red Fort | Delhi"), "Ready."]
        self.ask(self.payload("one idea for the morning?"))
        reply = self.ask(dict(self.payload("ok add it at 9"), attachment=attachment))
        self.assertEqual([c["title"] for c in reply["assistant"]["proposal"]["changes"]], ["Red Fort"])
        # Never a place nobody named in this chat, nor one the map cannot place.
        self.model.responses += [edit("Lotus Temple | Delhi"), "I could not place it."]
        reply = self.ask(dict(self.payload("add something nice at 9"), attachment=attachment))
        self.assertNotIn("proposal", reply["assistant"])
        self.assertIn("by hand with Add a plan", self.outcome(-1)[1])

    def test_a_wrong_option_is_corrected_in_the_next_round(self):
        wrong, right = [{"op": "add", "option": "r9.1"}], [{"op": "add", "option": "r1.2"}]
        reply, _, _ = self.change_day(wrong, right)
        ready, message = self.outcome(2)
        self.assertFalse(ready)
        self.assertIn("r9.1", message)
        self.assertEqual(self.outcome(3), (True, [dict(title="Garden", day="2027-01-12", option="r1.2")]))
        self.assertEqual([c["title"] for c in reply["assistant"]["proposal"]["changes"]], ["Garden"])
        self.assertEqual(self.status_of(reply), ("complete", []))
        self.assertIn(REVIEW, self.model.seen[-1][-1].content)

    def test_the_same_edit_sent_twice_applies_once(self):
        add = [{"op": "add", "option": "r1.2"}]
        reply, url, body = self.change_day(add, add)
        self.assertEqual(len(reply["assistant"]["proposal"]["changes"]), 1)
        self.assertEqual(200, self.c.post(url + "/assistant/apply", json=body).status_code)
        self.assertEqual(sorted(i["title"] for i in self.c.get(url).json()["items"]), ["Garden", "Lunch"])

    def test_a_rejected_last_attempt_leaves_no_proposal(self):
        good = [{"op": "add", "option": "r1.2"}]
        for last, reason in (
            ([{"op": "add", "option": "r9.1"}], "r9.1"),
            ({"calls": [], "edits": good, "budget": "lots"}, "not previewed"),
        ):
            with self.subTest(reason=reason):
                reply, _, _ = self.change_day(good, last)
                self.assertNotIn("proposal", reply["assistant"])
                self.assertIn(reason, " ".join(reply["assistant"]["notes"]))
                self.assertNotIn(REVIEW, reply["assistant"]["notes"])

    def test_an_older_preview_offers_no_stop_references(self):
        reply, _, body = self.change_day([{"op": "move_to_ideas", "item": "s1"}], title="Walk")
        self.assertIn("proposal", reply["assistant"])
        self.model.responses.append("Sure.")
        trip = self.c.get("/api/trips/" + reply["assistant"]["proposal"]["trip_id"]).json()
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-13")
        self.ask(dict(self.payload("And tomorrow?"), attachment=attachment))
        self.assertIn('"last_unapplied_preview":[{"title":"Walk"', self.sent())
        context = next(m.content for m in self.model.seen[-1] if str(m.content).startswith("Context"))
        self.assertNotIn('"item"', context)
        self.assertNotIn('"s1"', context)

    def test_null_web_arguments_mean_not_given(self):
        page = {"results": [dict(title="Walks", content="Quiet.", url="https://tourism.example/walks")]}
        with patch("providers.tavily.request_json", return_value=page) as request:
            self.model.responses += [
                tool_call("web_search", {"queries": ["quiet walks"], "read": None}),
                "Try the river path.",
            ]
            self.ask(self.payload("Find a walk"))
        request.assert_called_once()
        self.assertEqual(json.loads(self.model.seen[1][-1].content)["errors"], [])

    @patch("providers.tavily.request_json", return_value={"results": []})
    def test_a_used_up_web_limit_is_named_as_a_limit(self, request):
        self.model.responses += [
            tool_call("web_search", {"queries": ["one", "two", "three"]}),
            tool_call("web_search", {"queries": ["four"]}),
            "Here is what I know.",
        ]
        reply = self.ask(self.payload("Research this"))
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertIn(LIMITED, reply["assistant"]["notes"])
        self.assertNotIn(REJECTED, reply["assistant"]["notes"])

    def sent(self):
        """What the model received in its latest call, without the fixed instructions."""
        return "\n".join(str(m.content) for m in self.model.seen[-1][1:])

    def test_removing_the_shared_day_keeps_conversation_but_not_the_day(self):
        self.propose()
        self.model.responses += [
            {"calls": [dict(tool="itinerary", action="reuse", refs=["s1"])]},
            "Garden was second.",
        ]
        self.ask(self.payload("Which was second?"))
        sent = self.sent()
        self.assertIn("Ideas", sent)
        self.assertIn("Try Garden.", sent)
        self.assertIn('"r1.2":{"title":"Garden"', sent)
        self.assertIn('"using_day":{}', sent)
        self.assertNotIn("last_unapplied_preview", sent)
        self.assertNotIn("Lunch", sent)
        self.assertEqual(json.loads(self.model.seen[-1][-1].content)["results"][0]["status"], "invalid")

    def test_followup_after_apply_keeps_conversation_and_undo_works(self):
        url, body, trip = self.propose()
        self.assertEqual(200, self.c.post(url + "/assistant/apply", json=body).status_code)
        self.model.responses.append("[r1.2] was second.")
        self.assertEqual(self.ask(self.payload("Which was second?"))["reply"], "Garden was second.")
        sent = self.sent()
        self.assertIn("Add the second", sent)
        self.assertIn('"r1.2":{"title":"Garden"', sent)
        self.assertNotIn("last_unapplied_preview", sent)
        body["revision"] += 1
        self.assertTrue(self.c.post(url + "/assistant/undo", json=body).json()["undone"])
        self.assertEqual(trip["items"], self.c.get(url).json()["items"])

    def switch_trips(self, detached):
        first, second = (
            dict(trip_id=t["id"], revision=t["revision"], day="2027-01-12")
            for t in (self.new(self.c), self.new(self.c))
        )
        self.model.responses += [DISCOVER, "Try [r1.2]."]
        self.ask(dict(self.payload("Ideas for the first trip"), attachment=first))
        if detached:
            self.model.responses.append("Sure.")
            self.ask(self.payload("Thanks"))
        self.model.responses.append("Nothing yet.")
        self.ask(dict(self.payload("And this one?"), attachment=second))
        sent = self.sent()
        self.assertNotIn("first trip", sent)
        self.assertNotIn("Garden", sent)

    def test_another_trip_starts_a_clean_conversation(self):
        self.switch_trips(detached=False)

    def test_another_trip_after_no_trip_starts_a_clean_conversation(self):
        self.switch_trips(detached=True)

    def test_unanswered_lookups_do_not_push_out_real_results(self):
        self.lookup.side_effect = [
            sample(),
            Result(status="needs_input", message="Which town?"),
            Result(status="error", message="Unavailable."),
            Result(status="needs_input", message="Which town?"),
            sample(),
        ]
        search = lambda area: {"calls": [dict(DISCOVER["calls"][0], area=area)]}
        self.model.responses += [DISCOVER, "Try [r1.2]."]
        self.ask(self.payload("Places in Delhi"))
        for area in ("Goa", "Kerala", "Assam"):
            self.model.responses += [search(area), "Which town?"]
            self.ask(self.payload("And " + area))
        self.model.responses.append("[r1.2] is the second.")
        self.assertEqual(self.ask(self.payload("Tell me about the second place"))["reply"], "Garden is the second.")
        self.assertIn('"r1.2":{"title":"Garden"', self.sent())
        # A dropped entry's number is never handed out again.
        self.model.responses += [search("Agra"), "Here."]
        reply = self.ask(self.payload("Places in Agra"))
        self.assertEqual(reply["sections"][0]["dataset_id"], "r5")

    def test_atomic_apply_replay_and_undo(self):
        url, body, trip = self.propose()
        post = lambda action: self.c.post(url + "/assistant/" + action, json=body)
        r = post("apply")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), post("apply").json())
        self.assertEqual({"Garden", "Lunch"}, {i["title"] for i in self.c.get(url).json()["items"]})
        body["revision"] += 1
        self.assertTrue(post("undo").json()["undone"])
        self.assertTrue(post("undo").json()["undone"])
        self.assertEqual(trip["items"], self.c.get(url).json()["items"])
        self.assertEqual(len(self.model.seen), 4)

    def test_stale_and_wrong_account(self):
        url, body, trip = self.propose()
        self.put(self.c, trip, title="New stop")
        self.assertEqual(409, self.c.post(url + "/assistant/apply", json=body).status_code)
        self.c.cookies.clear()
        self.c.headers.pop("X-Voyager-Account")
        self.access(self.c, "seconduser")
        self.assertEqual(404, self.c.post(url + "/assistant/apply", json=body).status_code)
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-12")
        self.assertEqual(
            404, self.c.post("/chat", json=dict(self.payload("Ideas"), attachment=attachment)).status_code
        )
        self.assertEqual(len(self.model.seen), 4)


def tool_call(name, args, ident="test"):
    return AIMessage(content="", tool_calls=[dict(id=ident, name=name, args=args)])


def rejection():
    request = httpx.Request("POST", "https://example.org/")
    return BadRequestError(
        "rejected",
        response=httpx.Response(400, request=request),
        body={"error": {"code": "tool_use_failed", "message": "Tool choice is none, but model called a tool"}},
    )


def many(*args):
    """A full page of long map results, about 6,000 characters in the model's view."""
    options = [
        ActivityOption(
            id=str(i), title=f"Sight {i} " + "x" * 160, source_url="", currency="INR",
            coordinates=(28.6, 77.2 + i / 100), details=["d" * 80, "e" * 80],
        )
        for i in range(12)
    ]
    return Result(sections=[SectionResult(section="activity", status="ok", options=options)])


def size(messages):
    return sum(len(str(m.content)) + len(str(getattr(m, "tool_calls", []))) for m in messages)


class BadDates(unittest.TestCase):
    def test_every_tool_says_what_is_wrong_with_a_date(self):
        inputs = Inputs(today=date(2026, 12, 30))
        for value, reason in (
            ("2027-02-30", "not a calendar date"),
            ("soon", "not a calendar date"),
            (10**12, "not a calendar date"),
            ("2026-01-01", "in the past"),
        ):
            jobs = (
                {"tool": "flights", "action": "quote", "origin": "Mumbai", "destination": "Delhi", "outbound": value},
                {"tool": "stays", "action": "quote", "destination": "Delhi", "check_in": value, "nights": 2},
                {"tool": "routes", "action": "journey", "origin": "Mumbai", "destination": "Delhi", "day": value},
                {"tool": "itinerary", "area": "Delhi", "require_open": True, "start_time": "10:00", "on": value},
            )
            for job in jobs:
                with self.subTest(value=value, tool=job["tool"]):
                    report = Turn(handlers(), inputs, Catalog({})).batch({"calls": [job]})["results"][0]
                    self.assertEqual(report["status"], "needs_input")
                    self.assertIn(reason, report["message"])


class Loop(unittest.TestCase):
    """The model keeps using tools until it answers. Code only sets limits."""

    setUp, ask, landmark_fixture = Chat.setUp, Chat.ask, Chat.landmark_fixture
    access, new, put, payload = Chat.access, Chat.new, Chat.put, Chat.payload

    def report(self, call=-1, message=-1):
        return json.loads(self.model.seen[call][message].content)

    def test_search_read_schedule_then_reply_in_one_turn(self):
        web, _ = self.landmark_fixture()
        page = {"results": [dict(url="https://tourism.example/red", raw_content="Red Fort opens daily.")]}
        web.side_effect = [web.return_value, page]
        job = dict(tool="itinerary", action="schedule", places=["Red Fort | Delhi | w1"], days=1)
        self.model.responses += [tool_call("web_search", {"read": ["w1"]}), {"calls": [job]}, "See [r1.1]."]
        reply = self.ask(self.payload("Plan a day in Delhi"))
        self.assertEqual(reply["reply"], "See Red Fort.")
        self.assertTrue(reply["sections"][0]["days"])
        self.assertEqual(self.model.choices, [None] * 4)
        self.assertNotIn("next_step", str(self.model.seen))

    def test_a_plain_answer_uses_one_model_call(self):
        self.model.responses.append("A stop between flights.")
        self.ask(self.payload("Explain a layover"))
        self.assertEqual(self.model.choices, [None])

    def test_a_rejected_argument_is_corrected_in_a_third_tool_round(self):
        bad = {"calls": [dict(DISCOVER["calls"][0], category="temples")]}
        self.model.responses += [bad, bad, DISCOVER, "Mornings are best."]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(reply["reply"], "Mornings are best.")
        self.assertEqual((reply["completion"]["status"], reply["assistant"]["notes"]), ("complete", []))

    def test_a_very_long_chain_ends_with_a_closing_reply(self):
        self.model.responses += [DISCOVER] * 7 + ["That is what I found."]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(reply["reply"], "That is what I found.")
        self.assertEqual(self.model.choices, [None] * 7 + ["none"])
        self.assertEqual(self.model.seen[-1][-1].content, WRAP_UP)
        self.lookup.assert_called_once()

    def test_a_rejected_closing_request_is_retried_with_the_note_and_keeps_cards(self):
        self.model.responses += [DISCOVER] * 7 + [rejection(), rejection()]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(self.model.choices[-3:], [None, "none", "none"])
        retried = self.model.seen[-1][0].content
        self.assertIn(WRAP_UP, retried)
        self.assertNotIn("Check the schema", retried)
        self.assertEqual(reply["reply"], "I couldn’t finish the summary. Here’s what I found.")
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertEqual(len(reply["sections"][0]["options"]), 3)

    def test_a_rejected_closing_request_with_nothing_found_still_answers(self):
        bad = {"calls": [dict(DISCOVER["calls"][0], category="temples")]}
        self.model.responses += [bad] * 7 + [rejection(), rejection()]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(reply["completion"]["status"], "failed")

    def empty_searches(self, request):
        """Two searches that find nothing and take so long that the next request is the closing one."""

        def nothing(*args, **kwargs):
            turn_limits.current.get().deadline -= 25
            return {"results": []}

        request.side_effect = nothing
        self.model.responses += [
            tool_call("web_search", {"queries": [query]}) for query in ("monsoon trains", "monsoon roads")
        ]

    @patch("providers.tavily.request_json")
    def test_empty_searches_then_a_rejected_closing_request_still_gets_an_answer(self, request):
        self.empty_searches(request)
        self.model.responses += [rejection(), "Monsoon travel is usually slower."]
        reply = self.ask(self.payload("Is monsoon travel fine?"))
        self.assertEqual(self.model.choices, [None, None, "none", "none"])
        self.assertEqual(reply["reply"], "Monsoon travel is usually slower.")
        self.assertEqual((reply["completion"]["status"], reply["assistant"]["notes"]), ("complete", [UNSOURCED]))

    @patch("providers.tavily.request_json")
    def test_empty_searches_then_a_twice_rejected_closing_request_is_no_error(self, request):
        self.empty_searches(request)
        self.model.responses += [rejection(), rejection()]
        reply = self.ask(self.payload("Is monsoon travel fine?"))
        self.assertEqual(reply["reply"], "I reached a limit. Please try again.")
        self.assertEqual(reply["completion"]["status"], "failed")

    def test_a_twice_rejected_first_request_is_no_error(self):
        self.model.responses += [rejection(), rejection()]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(reply["completion"]["status"], "failed")

    def test_provider_problems_with_nothing_found_are_still_errors(self):
        request = httpx.Request("POST", "https://example.org/")
        for error, status in (
            (RateLimitError("limit", response=httpx.Response(429, request=request), body=None), 429),
            (APIConnectionError(request=request), 503),
        ):
            with self.subTest(status=status):
                self.model.responses.append(error)
                response = self.c.post("/chat", json=self.payload("Places in Delhi"))
                self.assertEqual(response.status_code, status, response.text)

    def test_a_tool_call_while_closing_is_not_run_and_cards_stay(self):
        self.model.responses += [DISCOVER] * 7 + [search("Goa")]
        reply = self.ask(self.payload("Places in Delhi"))
        self.assertEqual(self.model.choices[-1], "none")
        self.lookup.assert_called_once()
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertEqual(len(reply["sections"][0]["options"]), 3)

    def test_little_time_left_closes_early(self):
        def slow(*args):
            turn_limits.current.get().deadline -= 50
            return sample()

        self.lookup.side_effect = slow
        self.model.responses += [DISCOVER, "Try [r1.1]."]
        self.assertEqual(self.ask(self.payload("Places in Delhi"))["reply"], "Try Fort.")
        self.assertEqual(self.model.choices, [None, "none"])
        self.assertEqual(self.model.seen[-1][-1].content, WRAP_UP)

    def test_a_second_lookup_still_shows_its_options(self):
        self.lookup.side_effect = many
        self.model.responses += [DISCOVER, search("Goa"), "Done."]
        self.ask(self.payload("Places in Delhi and Goa"))
        self.assertEqual(len(self.report()["results"][0]["options"]), 12)

    def test_the_ninth_travel_job_is_refused_as_a_fact_and_the_turn_answers(self):
        jobs = lambda *areas: {"calls": [dict(DISCOVER["calls"][0], area=a) for a in areas]}
        self.model.responses += [jobs(*"ABCDEF"), jobs(*"GHI"), "Done."]
        reply = self.ask(self.payload("Compare places"))
        self.assertEqual(reply["reply"], "Done.")
        self.assertEqual((reply["completion"]["status"], reply["assistant"]["notes"]), ("partial", [LIMITED]))
        self.assertEqual(self.report(1)["left"], {"travel_jobs": 2, "live_searches": 6})
        refused = self.report()
        self.assertEqual(refused["status"], "invalid")
        self.assertIn("2 left", refused["message"])
        self.assertEqual(self.lookup.call_count, 6)

    def test_oversized_history_is_shortened_oldest_first_and_still_answers(self):
        self.lookup.side_effect = many
        self.model.responses += [search(area) for area in "ABCDE"] + ["Done."]
        self.assertEqual(self.ask(self.payload("Compare five areas"))["reply"], "Done.")
        self.assertLessEqual(max(map(size, self.model.seen)), MAX_CONTEXT_CHARS)
        last = self.model.seen[-1]
        reports = [json.loads(m.content) for m in last if isinstance(m, ToolMessage)]
        trimmed = [bool(r.get("shortened")) for r in reports]
        self.assertEqual(trimmed, sorted(trimmed, reverse=True))
        self.assertEqual((trimmed[0], trimmed[-1]), (True, False))
        oldest = reports[0]["results"][0]
        self.assertEqual((oldest["source_ref"], oldest["status"]), ("r1", "ok"))
        self.assertTrue(oldest["options"]["r1.1"]["title"].startswith("Sight 0"))
        self.assertNotIn("details", oldest["options"]["r1.1"])
        self.assertEqual(last[0].content, self.model.seen[0][0].content)
        self.assertIn("Compare five areas", [m.content for m in last])

    def test_a_latest_round_too_big_for_the_model_still_ends_with_cards(self):
        self.lookup.side_effect = many
        calls = [dict(id=a, name="assist", args=search(a)) for a in "ABCD"]
        self.model.responses.append(AIMessage(content="", tool_calls=calls))
        reply = self.ask(self.payload("Compare four areas"))
        self.assertEqual(len(self.model.seen), 1)
        self.assertEqual(reply["completion"]["status"], "partial")
        self.assertEqual(len(reply["sections"]), 4)

    def test_reports_under_the_limit_are_left_alone(self):
        report = ToolMessage(content='{"results":[{"message":"kept"}]}', tool_call_id="a")
        messages = [HumanMessage(content="Hi"), tool_call("assist", {}, "a"), report, tool_call("assist", {}, "b")]
        before = list(messages)
        from assistant.engine import fit

        fit(messages)
        self.assertTrue(all(a is b for a, b in zip(messages, before)))

    def test_a_large_web_report_is_limited_and_keeps_every_source(self):
        sources = {f"w{i}": dict(site="example.org", title="t" * 100, text="y" * 1800) for i in range(1, 13)}
        report = json.loads(tool_text(dict(sources=sources, remaining=0, errors=[])))
        self.assertLess(len(json.dumps(report)), 8000)
        self.assertEqual(list(report["sources"]), [f"w{i}" for i in range(1, 13)])
        self.assertTrue(all(s["text"] for s in report["sources"].values()))


class Batches(unittest.TestCase):
    def test_reject_invalid_fields_without_dropping_valid_sibling(self):
        tools = {"itinerary": (handlers()["itinerary"][0], sample)}
        turn = Turn(tools, Inputs(today=date.today()), Catalog({}))
        job = DISCOVER["calls"][0]
        result = turn.batch(
            {"calls": [dict(job, **{"untrusted-field": 1}), dict(job, category="bad-value"), job]}
        )
        self.assertEqual(len(turn.shown), 1)
        self.assertIn("Allowed fields", result["results"][0]["message"])
        self.assertNotIn("Allowed fields", result["results"][1]["message"])
        self.assertIn("itinerary: category: Input should be 'sight', 'heritage'", result["results"][1]["message"])
        self.assertNotIn("untrusted-field", str(result))
        self.assertNotIn("bad-value", str(result))

    def test_parallel_order_and_dedup(self):
        ready = Barrier(2, timeout=2)

        def wait(job, ctx):
            ready.wait()
            return Result(message=job.tool)

        tools = {name: (cls, wait) for name, (cls, _) in handlers().items()}
        turn = Turn(tools, Inputs(today=date.today()), Catalog({}))
        a = dict(tool="flights", action="quote")
        b = dict(tool="stays", action="areas")
        result = turn.batch({"calls": [a, b, a, {"tool": "unknown"}, "malformed"]})
        self.assertEqual([r.get("message") for r in result["results"][:3]], ["flights", "stays", "flights"])
        self.assertEqual(len(turn.shown), 2)
        self.assertTrue(turn.errors)


class Arguments(unittest.TestCase):
    """A wrong call is told what was wrong. Only the two shapes models get wrong are read as meant."""

    CTX = Inputs(today=date(2027, 1, 1), attached={"items": [{"id": "s1"}]})

    def job(self, **call):
        return prepare(call, handlers(), self.CTX, Catalog({}))[2]

    def turn(self):
        self.ran = []
        tools = {
            name: (model, lambda job, ctx: self.ran.append(job) or Result())
            for name, (model, _) in handlers().items()
        }
        return Turn(tools, self.CTX, Catalog({}))

    def message(self, turn, **call):
        return turn.batch({"calls": [call]})["results"][0]["message"]

    def test_one_value_for_a_list_field_is_a_list_of_one(self):
        for tool, action, field, value in (
            ("flights", "quote", "outbound", "2027-02-10"),
            ("flights", "quote", "outbound", 3),
            ("flights", "quote", "child_ages", 4),
            ("stays", "quote", "facilities", "pool"),
            ("routes", "estimate", "modes", "cab"),
            ("routes", "estimate", "exclude_modes", "train"),
            ("routes", "estimate", "refs", "s1"),
            ("itinerary", "schedule", "places", "Fort | Delhi"),
        ):
            with self.subTest(field=field, value=value):
                job = self.job(tool=tool, action=action, **{field: value})
                self.assertEqual(getattr(job, field), [value])

    def test_values_and_limits_are_still_checked(self):
        for call, reason in (
            (dict(tool="stays", facilities="moat"), "facilities.0: Input should be 'pool'"),
            (dict(tool="itinerary", places=5), "places.0: Input should be a valid string"),
            (dict(tool="flights", child_ages=40), "child_ages.0: Input should be less than or equal to 17"),
            (dict(tool="flights", outbound=["1"] * 7), "outbound: List should have at most 6 items"),
            (dict(tool="itinerary", limit=0), "limit: Input should be greater than or equal to 1"),
        ):
            with self.subTest(call=call):
                self.assertIn(reason, self.message(self.turn(), **call))

    def test_an_impossible_date_still_fails(self):
        turn = Turn(handlers(), self.CTX, Catalog({}))
        call = dict(tool="flights", action="quote", origin="Delhi", destination="Mumbai", outbound="2027-02-30")
        with patch("providers.provider.requests.request", side_effect=AssertionError("external request")):
            self.assertEqual(turn.batch({"calls": [call]})["results"][0]["status"], "needs_input")

    def test_null_means_not_given(self):
        job = self.job(
            tool="flights", action=None, outbound=None, refs=None, sort=None, limit=None,
            refresh=None, preferences=None, child_ages=None, currency=None,
        )
        self.assertEqual((job.action, job.outbound, job.refs, job.refresh, job.sort), ("quote", [], [], False, None))
        turn = self.turn()
        turn.batch({"calls": [dict(tool="stays")], "edits": None, "draft": None, "budget": None, "currency": None})
        self.assertEqual((len(self.ran), turn.errors, turn.draft), (1, [], False))
        self.assertIn("action: Input should be 'estimate'", self.message(turn, tool="routes", action=None))  # required

    def test_one_call_needs_no_array(self):
        self.turn().batch({"calls": dict(tool="stays")})
        self.assertEqual(len(self.ran), 1)

    def test_a_budget_in_text_and_a_lower_case_currency_work(self):
        turn = self.turn()
        turn.batch({"calls": [dict(tool="stays")], "budget": "40000", "currency": "inr"})
        self.assertEqual((turn.budget, turn.currency, len(self.ran)), (40000, "INR", 1))

    def test_a_bad_top_level_value_names_the_field_and_why(self):
        turn = self.turn()
        report = turn.batch({"calls": [dict(tool="stays")], "budget": "lots", "currency": "rupees"})
        self.assertEqual(report["status"], "invalid")
        self.assertEqual(self.ran, [])
        self.assertIn("Nothing ran", report["message"])
        self.assertIn("budget: Input should be a valid integer, unable to parse", report["message"])
        self.assertIn("currency: String should match pattern", report["message"])
        self.assertNotIn("lots", report["message"])
        self.assertNotIn("rupees", report["message"])
        self.assertNotIn("Allowed fields", report["message"])
        report = turn.batch({"calls": [], "secret_note": "hidden-value"})
        self.assertIn("secret_note: Extra inputs are not permitted", report["message"])
        self.assertIn("Allowed fields: calls,", report["message"])
        self.assertNotIn("hidden-value", report["message"])

    def test_every_error_is_named_without_the_submitted_value(self):
        turn = self.turn()
        report = turn.batch(
            {
                "calls": [
                    dict(tool="flights", action="sell-private", adults="many-private"),
                    dict(tool="stays", **{"private value": "x-private", "stars": 5}),
                    dict(tool="teleport-private"),
                    dict(tool="stays"),
                ]
            }
        )
        first, unknown, tool, sibling = report["results"]
        self.assertIn("action: Input should be 'airports', 'quote' or 'reuse'", first["message"])
        self.assertIn("adults: Input should be a valid integer", first["message"])
        self.assertIn("stars: Extra inputs are not permitted", unknown["message"])
        self.assertIn("Allowed fields: ", unknown["message"])
        self.assertEqual(tool["message"], "tool: choose one of itinerary, stays, flights, routes.")
        self.assertEqual((sibling["status"], len(self.ran)), ("ok", 1))
        self.assertNotIn("private", str(report))

    def test_the_schema_groq_checks_accepts_null_exactly_where_we_do(self):
        def check(node):
            for name, field in node.get("properties", {}).items():
                kinds = field["type"] if isinstance(field["type"], list) else [field["type"]]
                self.assertEqual("null" in kinds, name not in node.get("required", []), name)
                if "null" in kinds and "enum" in field:
                    self.assertIn(None, field["enum"], name)
                check(field)
            if "items" in node:
                check(node["items"])

        for spec in (definition(handlers()), edit_definition(), web_definition()):
            check(spec["function"]["parameters"])

    def test_every_sort_choice_is_offered_and_works(self):
        choices = Job.model_json_schema()["properties"]["sort"]["anyOf"][0]["enum"]
        self.assertEqual(choices, ["price", "duration", "rating", "easiest"])
        self.assertEqual(instructions(handlers()).count(", ".join(choices)), 1)
        for choice in choices:
            self.assertEqual(self.job(tool="flights", sort=choice).sort, choice)
        flights = [
            FlightOption(
                id=name, title=name, price=price, currency="INR", source_url="", duration_minutes=minutes,
                departure="2027-02-01T06:00", arrival="2027-02-01T08:00",
            )
            for name, price, minutes in (("Cheap", 100, 300), ("Quick", 900, 60))
        ]
        hotels = [
            HotelOption(id=name, title=name, source_url="", currency="INR", rating=rating)
            for name, rating in (("Poor", 2.0), ("Good", 4.5))
        ]
        for choice, options, first in (
            ("price", flights, "Cheap"), ("duration", flights, "Quick"), ("rating", hotels, "Good")
        ):
            with self.subTest(choice=choice):
                value = Result(sections=[SectionResult(section=options[0].kind, status="ok", options=options)])
                order(value, choice)
                self.assertEqual(value.sections[0].options[0].title, first)
        message = self.message(self.turn(), tool="flights", sort="cheapest")
        self.assertIn("sort: Input should be 'price', 'duration', 'rating' or 'easiest'", message)
