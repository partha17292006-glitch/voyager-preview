"""Changing a drafted plan, and telling a draft apart from a trip change."""

import json
import unittest
from datetime import date

import test_assistant as chat

from assistant.catalog import Catalog, named_ref, tidy
from assistant.contracts import Inputs, Result
from assistant.dispatch import Turn, handlers
from assistant.engine import tool_text
from assistant.enrichment import Enrichment
from assistant.places import itinerary, result
from schemas.planner import ActivityOption

NAMES = ("Fort", "Garden", "Gallery", "Temple", "Market", "Museum", "Tower", "Lake")


def cards():
    return [ActivityOption(id=n.lower(), title=n, source_url="", currency="INR") for n in NAMES]


def found(job, ctx):
    return result("ok", "Places.", cards()) if job.action == "local" else itinerary(job, ctx)


def call(**fields):
    return {"calls": [dict(tool="itinerary", action="schedule", **fields)]}


def refs(*numbers, source="r1"):
    return [f"{source}.{n}" for n in numbers]


class Plans(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog({})
        self.catalog.add("itinerary", result("ok", "", cards()))  # r1

    def turn(self, *items, shared=True):
        items = list(items)
        data = {"day": "2027-01-12", "items": [dict(i, id=f"s{n}") for n, i in enumerate(items, 1)]}
        saved = dict(
            id="t",
            revision=1,
            trip=dict(start="2027-01-10", end="2027-01-20", title="Trip"),
            items=[dict(i, id=f"k{n}") for n, i in enumerate(items, 1)],
        )
        context = dict(data=data, saved=saved, keys={f"s{n}": f"k{n}" for n in range(1, len(items) + 1)})
        inputs = Inputs(today=date(2027, 1, 1), attached=data if shared else {})
        turn = Turn(handlers(), inputs, self.catalog, context if shared else {})
        turn.enrichment = Enrichment(None, "", self.catalog)
        return turn

    def plan(self, numbers=range(1, 7), days=2, **fields):
        """A drafted plan and its ref."""
        report = self.turn(shared=False).batch(call(refs=refs(*numbers), days=days, **fields))
        return report["results"][0]["source_ref"]

    def days(self, ref):
        value = self.catalog.read(ref)
        titles = {o.id: o.title for o in value.sections[0].options}
        return [[titles[k] for k in d.activity_ids] for d in value.sections[0].days]

    def stop(self, ref, title):
        """The reference the model is shown for a stop of a plan."""
        options = self.catalog.preview(ref, 4)["options"]
        return next(k for k, o in options.items() if o["title"] == title)

    def change(self, ref, **fields):
        report = self.turn(shared=False).batch(call(**fields))["results"][0]
        self.assertEqual(report["status"], "partial", report)  # no weekly hours: provisional
        self.assertNotEqual(report["source_ref"], ref)
        return report

    def test_a_bare_reference_is_a_place_and_replies_are_tidied_as_before(self):
        for value in ("r1.2", " [r1.2] ", "Garden | Delhi | r1.2"):
            self.assertEqual(named_ref(value), "r1.2", value)
        for value in ("r1", "w1", "s1", "Garden r1.2"):
            self.assertIsNone(named_ref(value), value)
        self.assertEqual(tidy("See r1.2 and [r1.3]."), "See r1.2 and [r1.3].")
        report = self.turn().batch(call(places=["r1.2", "[r1.3]"]))["results"][0]
        self.assertEqual([o["title"] for o in report["options"].values()], ["Garden", "Gallery"])

    def test_refs_and_places_are_one_list_with_refs_first(self):
        report = self.turn().batch(call(refs=["r1.3"], places=["r1.1", "r1.3"]))["results"][0]
        self.assertEqual([o["title"] for o in report["options"].values()], ["Gallery", "Fort"])
        report = self.turn().batch(call(refs=["r9.1"], places=["r1.1"]))["results"][0]
        self.assertEqual(report["status"], "invalid")
        report = self.turn().batch(call(source_ref="r1", places=["r1.1"]))["results"][0]
        self.assertIn("without source_ref", report["message"])

    def test_without_for_trip_a_shared_day_gets_only_a_draft(self):
        turn = self.turn()
        report = turn.batch(call(refs=refs(1, 2)))
        self.assertNotIn("ready", report)
        self.assertIsNone(turn.proposal)
        self.assertIn("only a draft in this chat", report["results"][0]["message"])
        self.assertNotIn("preview", report["results"][0]["facts"])

    def test_for_trip_without_a_shared_day_says_so(self):
        report = self.turn(shared=False).batch(call(refs=refs(1), for_trip=True))
        self.assertFalse(report["ready"])
        self.assertIn("No trip day is shared", report["message"])

    def test_for_trip_dates_every_visit_and_a_later_schedule_replaces_it(self):
        turn = self.turn()
        report = turn.batch(call(refs=refs(1, 2, 3, 4), days=2, for_trip=True))
        self.assertTrue(report["ready"], report["message"])
        self.assertEqual(
            [(c["title"], c["day"]) for c in report["changes"]],
            [("Fort", "2027-01-12"), ("Garden", "2027-01-12"), ("Gallery", "2027-01-13"), ("Temple", "2027-01-13")],
        )
        turn.next_round()
        report = turn.batch(call(refs=refs(2), for_trip=True))
        self.assertEqual([c["title"] for c in report["changes"]], ["Garden"])
        self.assertEqual([c["title"] for c in turn.proposal[0]["changes"]], ["Garden"])
        report = turn.batch(call(refs=refs(2), for_trip=True, start_time="09:00", end_time="09:30"))
        self.assertFalse(report["ready"])
        self.assertIsNone(turn.proposal[0])
        self.assertIn("pace packed", report["results"][0]["message"])

    def test_edits_and_a_for_trip_schedule_in_one_call_are_both_kept(self):
        turn = self.turn(dict(title="Walk", kind="place", day="2027-01-12", start="16:00", end="17:00"))
        report = turn.batch(dict(call(refs=refs(1), for_trip=True), edits=[dict(op="move_to_ideas", item="s1")]))
        self.assertEqual([c["title"] for c in report["changes"]], ["Walk", "Fort"])

    def test_a_booked_stop_is_never_moved(self):
        booked = dict(title="Lunch", kind="food", day="2027-01-12", start="09:00", end="12:00", status="booked")
        report = self.turn(booked).batch(call(refs=refs(1, 2), for_trip=True))
        self.assertTrue(report["ready"], report["message"])
        self.assertEqual([c["title"] for c in report["changes"]], ["Fort", "Garden"])
        self.assertTrue(all(c["start"] >= "12:00" and "item" not in c for c in report["changes"]))

    def test_one_stop_is_replaced_and_the_others_keep_their_day(self):
        ref = self.plan()
        before = self.days(ref)
        target = before[1][1]
        report = self.change(ref, replace_ref=self.stop(ref, target), places=["r1.7", "r1.1"])
        after = self.days(report["source_ref"])
        self.assertEqual(after[0], before[0])
        self.assertEqual(sorted(after[1]), sorted([*(t for t in before[1] if t != target), "Tower"]))
        self.assertIn("Stops not named were kept", report["message"])

    def test_a_replacement_already_in_the_plan_asks_again(self):
        ref = self.plan()
        for new in ({}, {"places": ["r1.1"]}):
            report = self.turn().batch(call(replace_ref=f"{ref}.2", **new))["results"][0]
            self.assertEqual(report["status"], "needs_input")
            self.assertIn("Which other place", report["message"])

    def test_removal_and_adding_to_a_day(self):
        ref = self.plan()
        before = self.days(ref)
        gone = self.change(ref, plan=ref, remove=self.stop(ref, before[0][0]))
        self.assertEqual(self.days(gone["source_ref"]), [before[0][1:], before[1]])
        added = self.change(ref, plan=f"[{ref}]", refs=["r1.7"], day=2)
        self.assertEqual(self.days(added["source_ref"])[0], before[0])
        self.assertIn("Tower", self.days(added["source_ref"])[1])
        # Without a day, the one with the fewest stops takes it. days is ignored.
        fewest = self.change(ref, plan=gone["source_ref"], refs=["r1.8"], days=5)
        self.assertEqual(len(self.days(fewest["source_ref"])), 2)
        self.assertIn("Lake", self.days(fewest["source_ref"])[0])

    def test_replace_ref_may_name_the_whole_plan(self):
        ref = self.plan()
        before = self.days(ref)
        report = self.change(ref, replace_ref=ref, remove=[self.stop(ref, before[0][1])], places=["r1.7"])
        after = self.days(report["source_ref"])
        self.assertEqual((sorted(after[0]), after[1]), (sorted([before[0][0], *before[0][2:], "Tower"]), before[1]))

    def test_dates_times_and_buffer_come_from_the_plan_unless_given(self):
        ref = self.plan(range(1, 4), days=1, on="2027-02-01", start_time="11:00", end_time="20:00", pace="packed")
        report = self.change(ref, plan=ref, refs=["r1.7"])
        value = self.catalog.read(report["source_ref"])
        (day,) = value.sections[0].days
        self.assertEqual((str(day.on_date), day.visits[0].start, value.facts["buffer_minutes"]), ("2027-02-01", "11:05", 5))
        report = self.change(ref, plan=ref, refs=["r1.7"], start_time="08:00", pace="relaxed")
        value = self.catalog.read(report["source_ref"])
        self.assertEqual(value.sections[0].days[0].visits[0].start, "08:45")

    def test_a_wrong_plan_reference_is_explained(self):
        ref = self.plan()
        for fields, reason in (
            (dict(plan="r9", refs=["r1.7"]), "drafted schedule"),
            (dict(plan="r1", refs=["r1.7"]), "drafted schedule"),
            (dict(plan=ref, remove=["r1.1"]), f"stops of plan {ref}"),
            (dict(plan=ref, remove=[f"{ref}.99"]), f"stops of plan {ref}"),
            (dict(remove=["r1.1"]), "remove needs a drafted plan"),
            (dict(plan=ref, refs=["r1.7"], day=3), "has 2 days"),
        ):
            with self.subTest(fields=fields):
                self.assertIn(reason, self.turn().batch(call(**fields))["results"][0]["message"])

    def test_a_plan_change_can_change_the_trip(self):
        ref = self.plan()
        turn = self.turn()
        report = turn.batch(call(plan=ref, remove=[f"{ref}.1"], for_trip=True))
        self.assertTrue(report["ready"], report["message"])
        self.assertEqual(len(report["changes"]), 5)
        self.assertEqual({c["day"] for c in report["changes"]}, {"2027-01-12", "2027-01-13"})

    def test_every_stop_of_a_plan_is_seen_in_the_next_turn(self):
        ref = self.plan(range(1, 8), days=2)
        data = {"using_day": {}, "results": [self.catalog.preview(r, 4, old=True) for r in ("r1", ref)]}
        report = json.loads(tool_text(data))["results"][1]
        self.assertEqual(list(report["options"]), [f"{ref}.{i}" for i in range(1, 8)])
        self.assertEqual([v["option"] for d in report["days"] for v in d["visits"]], list(report["options"]))

    def test_option_details_are_dropped_before_days(self):
        option = {"title": "x" * 100, "details": ["d" * 600]}
        report = {"results": [dict(options={f"r1.{i}": option for i in range(12)}, days=[{"day": 1}])]}
        (shortened,) = json.loads(tool_text(report))["results"]
        self.assertEqual((shortened["days"], list(shortened["options"]["r1.1"])), ([{"day": 1}], ["title"]))


class Applied(unittest.TestCase):
    setUp, ask = chat.Chat.setUp, chat.Chat.ask
    access, new, put, payload = chat.Chat.access, chat.Chat.new, chat.Chat.put, chat.Chat.payload

    def test_two_for_trip_schedules_apply_once_through_the_apply_endpoint(self):
        self.lookup.side_effect = found
        trip = self.new(self.c)
        attachment = dict(trip_id=trip["id"], revision=trip["revision"], day="2027-01-12")
        self.model.responses += [
            chat.DISCOVER,
            call(refs=refs(1, 2), for_trip=True),
            call(refs=refs(1, 2, 3, 4), days=2, for_trip=True),
            "Review below.",
        ]
        payload = dict(self.payload("Put these in my trip"), attachment=attachment)
        reply = self.ask(payload)
        self.assertEqual(len(reply["assistant"]["proposal"]["changes"]), 4)
        url = "/api/trips/" + trip["id"]
        self.assertEqual(self.c.get(url).json()["items"], [])
        body = dict(thread_id=self.trip, turn_id=payload["turn_id"], revision=trip["revision"])
        self.assertEqual(200, self.c.post(url + "/assistant/apply", json=body).status_code)
        self.assertEqual(
            sorted((i["title"], i["day"]) for i in self.c.get(url).json()["items"]),
            [("Fort", "2027-01-12"), ("Gallery", "2027-01-13"), ("Garden", "2027-01-12"), ("Temple", "2027-01-13")],
        )


if __name__ == "__main__":
    unittest.main()
