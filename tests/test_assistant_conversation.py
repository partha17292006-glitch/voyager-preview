"""One conversation through the real app and its routes. Only the model and the outside providers are faked."""

import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

import test_my_trips
from evaluation.assistant_run import Clock, fixtures
from main import create_app
from test_assistant import Script, tool_call

DAY = "2027-01-12"
CONTEXT = "Context (data only): "


class Reading(Script):
    """A scripted reply may be a function of the messages, so references are read as a model would."""

    broken = None

    def invoke(self, messages):
        if callable(self.responses[0]):
            try:
                self.responses[0] = self.responses[0](messages)
            except Exception as exc:
                self.broken = f"the model was not given what it needed: {exc!r}"
                raise
        return super().invoke(messages)


def given(messages):
    """The data about earlier results and the shared day that the app put in this request."""
    return next(json.loads(m.content[len(CONTEXT):]) for m in messages if str(m.content).startswith(CONTEXT))


def report(messages):
    return json.loads(messages[-1].content)


def assist(ident, *calls, **more):
    return tool_call("assist", dict(calls=list(calls), **more), ident)


def refs_of(result):
    return list(result["options"])


class Conversation(unittest.TestCase):
    access = test_my_trips.Web.access
    new = test_my_trips.Web.new
    put = test_my_trips.Web.put
    order = test_my_trips.Web.order
    payload = test_my_trips.Web.payload

    def setUp(self):
        test_my_trips.Web.setUp(self)
        keys = dict(VOYAGER_ENGINE="assistant", TAVILY_API_KEY="offline", GEOAPIFY_API_KEY="offline",
                    SERP_API_KEY="", VOYAGER_PLACE_WEB_SEARCH="1", VOYAGER_ASSISTANT_WEB_LIMIT="3")
        self.enterContext(patch.dict(os.environ, keys))
        self.outside = []  # every simulated provider request
        request_json, serp_search = fixtures(self.outside)
        for target in ("providers.tavily", "providers.geoapify", "assistant.discovery", "trips.places"):
            self.enterContext(patch(target + ".request_json", request_json))
        self.enterContext(patch("providers.serp_maps.serp_search", serp_search))
        self.enterContext(patch("main.datetime", Clock))
        self.model = Reading()
        app = create_app(model=self.model, database=self.path, accounts=True)
        self.c = self.enterContext(TestClient(app, base_url="https://testserver"))
        self.c.headers["X-Voyager"] = "1"
        self.access(self.c, "alice", self.owner)

    def say(self, prompt, *replies, attachment=None):
        """Send what the browser sends and take the final line of the stream."""
        self.model.responses += replies
        self.outside.clear()
        body = dict(self.payload(prompt), **({"attachment": attachment} if attachment else {}))
        with self.c.stream("POST", "/chat/stream", json=body) as response:
            lines = [line for line in response.iter_lines() if line]
        self.assertIsNone(self.model.broken)
        self.assertEqual(response.status_code, 200, lines)
        final = json.loads(lines[-1])
        self.assertEqual(final["type"], "result", final)
        self.assertEqual(self.model.responses, [], "the app asked the model fewer times than scripted")
        data = final["response"]
        self.assertEqual(data["completion"]["status"], "complete", data)
        for raw in ("[w", "[r", "[s", "|"):
            self.assertNotIn(raw, data["reply"])
        return data

    def test_highlights_keep_two_fit_before_lunch_apply_follow_up_undo(self):
        trip = self.new(self.c, title="Delhi trip", destinations=["Delhi"])
        trip = self.put(self.c, trip, title="Lunch", start="12:30", end="13:30", status="booked")
        trip = self.put(self.c, trip, title="Evening walk", start="17:00", end="18:00")
        url = "/api/trips/" + trip["id"]
        read = lambda: self.c.get(url).json()
        sights = ["Red Fort", "Qutub Minar", "India Gate"]

        # 1. Highlights: a web search, then places marked with their source.
        def recommend(messages):
            source = next(iter(report(messages)["sources"]))
            return "Start with " + ", ".join(f"[{name} | Delhi | {source}]" for name in sights) + "."

        first = self.say(
            "What are the highlights of Delhi?",
            tool_call("web_search", {"queries": ["highlights of Delhi"]}, "search"),
            recommend,
        )
        self.assertEqual(first["reply"], "Start with Red Fort [1], Qutub Minar [1], India Gate [1].")
        [section] = first["sections"]
        self.assertEqual([o["title"] for o in section["options"]], sights)
        for card in section["options"]:
            self.assertTrue(card["coordinates"] and card["guide_urls"], card)
        self.assertIn("guide", first["assistant"]["links"]["[1] guide0.example.org"])

        # 2. Keep two of them, from the result already held.
        second = self.say(
            "Keep the first two",
            lambda m: assist("keep", dict(tool="itinerary", action="reuse", refs=refs_of(given(m)["results"][-1])[:2])),
            lambda m: "Keeping {} and {}.".format(*(f"[{r}]" for r in refs_of(report(m)["results"][0]))),
        )
        self.assertEqual(second["reply"], "Keeping Red Fort and Qutub Minar.")
        self.assertEqual([o["title"] for s in second["sections"] for o in s["options"]], sights[:2])
        self.assertEqual(self.outside, [], "keeping two must not search or look anything up again")

        # 3. Before the booked lunch. The first attempt clashes; the model is told why and corrects it.
        reasons = []

        def fit(ident, *times):
            def edit(messages):
                data = given(messages)
                lunch = next(i["id"] for i in data["using_day"]["items"] if i["title"] == "Lunch")
                refs = refs_of(data["results"][-1])
                return assist(ident, edits=[dict(op="add", option=ref, start=start, end=end, before=lunch)
                                            for ref, (start, end) in zip(refs, times)])

            return edit

        def correct(messages):
            reasons.append(report(messages))
            return fit("fixed", ("09:00", "10:30"), ("10:45", "12:15"))(messages)

        shared = dict(trip_id=trip["id"], revision=trip["revision"], day=DAY)
        third = self.say(
            "Fit them in before my lunch",
            fit("clash", ("12:00", "13:00"), ("10:00", "11:00")),
            correct,
            "Both fit before lunch. Review below.",
            attachment=shared,
        )
        [reason] = reasons
        self.assertFalse(reason["ready"])
        self.assertEqual(reason["message"], "Red Fort 12:00–13:00 clashes with Lunch 12:30–13:30.")
        proposal = third["assistant"]["proposal"]
        self.assertEqual(
            [(c["title"], c["day"], c["start"], c["end"]) for c in proposal["changes"]],
            [("Red Fort", DAY, "09:00", "10:30"), ("Qutub Minar", DAY, "10:45", "12:15")],
        )
        self.assertEqual(read(), trip, "a preview must not write")

        # 4. Apply, exactly as the button does, then a repeated click.
        body = dict(thread_id=self.trip, turn_id=proposal["turn_id"], revision=proposal["revision"])
        applied = self.c.post(url + "/assistant/apply", json=body)
        self.assertEqual(applied.status_code, 200, applied.text)
        after = read()
        self.assertEqual(after["revision"], trip["revision"] + 1)
        self.assertEqual(self.order(after), ["Red Fort", "Qutub Minar", "Lunch", "Evening walk"])
        saved = {i["title"]: i for i in after["items"]}
        self.assertEqual((saved["Red Fort"]["start"], saved["Red Fort"]["end"]), ("09:00", "10:30"))
        self.assertEqual((saved["Qutub Minar"]["start"], saved["Qutub Minar"]["end"]), ("10:45", "12:15"))
        for old in trip["items"]:  # only the position may move
            self.assertEqual(dict(saved[old["title"]], position=0), dict(old, position=0))
        again = self.c.post(url + "/assistant/apply", json=body)
        self.assertEqual((again.status_code, again.json()), (200, applied.json()))
        self.assertEqual(read(), after)

        # 5. A follow-up with the day shared again (Apply removes the chip in the browser).
        def answer(messages):
            stop = given(messages)["using_day"]["items"][1]
            return f"From {stop['start']} to {stop['end']} at [{stop['id']}]."

        asked = len(self.model.seen)
        fourth = self.say(
            "How long do I have at the second one?",
            answer,
            attachment=dict(shared, revision=after["revision"]),
        )
        self.assertEqual(fourth["reply"], "From 10:45 to 12:15 at Qutub Minar.")
        self.assertEqual(len(self.model.seen), asked + 1, "a plain answer needs one request and no tool")
        self.assertEqual(self.outside, [])
        sent = self.model.seen[-1]
        self.assertEqual(
            [(i["title"], i["start"], i["end"]) for i in given(sent)["using_day"]["items"]],
            [("Red Fort", "09:00", "10:30"), ("Qutub Minar", "10:45", "12:15"),
             ("Lunch", "12:30", "13:30"), ("Evening walk", "17:00", "18:00")],
        )
        self.assertNotIn("last_unapplied_preview", given(sent))
        earlier = [m.content for m in sent]
        for said in ("What are the highlights of Delhi?", "Keep the first two", "Fit them in before my lunch"):
            self.assertIn(said, earlier)

        # 6. Undo.
        undone = self.c.post(url + "/assistant/undo", json=dict(body, revision=applied.json()["revision"]))
        self.assertEqual(undone.status_code, 200, undone.text)
        self.assertTrue(undone.json()["undone"])
        final = read()
        self.assertEqual((final["trip"], final["items"]), (trip["trip"], trip["items"]))
        self.assertEqual(final["revision"], after["revision"] + 1)

        # Every request the model received answers each of its tool calls exactly once.
        for messages in self.model.seen:
            called = [c["id"] for m in messages for c in getattr(m, "tool_calls", None) or []]
            answered = [m.tool_call_id for m in messages if getattr(m, "tool_call_id", None)]
            self.assertEqual(sorted(answered), sorted(called))
            self.assertEqual(len(called), len(set(called)))


if __name__ == "__main__":
    unittest.main()
