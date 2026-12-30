"""Behavior at the boundaries between search, preview, persistence and the model."""

from copy import deepcopy
from datetime import date
from unittest import TestCase
from unittest.mock import patch

from assistant.catalog import Catalog, grounded, prose, rows, tidy
from assistant.contracts import Inputs, Result
from assistant.dispatch import Turn, handlers, prepare
from assistant.edits import apply_commands, preview
from assistant.places import Itinerary, itinerary
from assistant.discovery import Area
from evaluation.assistant_cases import CASES, Observation, compare
from providers.provider import SearchBatch, ProviderError
from providers import provider
from schemas.planner import ActivityOption, DayPlan, FlightOption, HotelOption, SectionResult
from trips.models import Kept
from trips.rules import ordered
from voyager.plan import TripPlan, missing

DAY = date(2027, 2, 1)
CTX = Inputs(today=DAY)


def option(name):
    return ActivityOption(
        id=name,
        title=name,
        source_url="https://example.org/",
        details=["heritage"],
        coordinates=(28.6, 77.2),
        currency="INR",
    )


def stay(name, price):
    return HotelOption(
        id=name,
        title=name,
        source_url="https://example.org/",
        price=price,
        currency="INR",
        coordinates=(28.61, 77.21),
    )


def result(options, **basis):
    return Result(
        sections=[SectionResult(section=options[0].kind, options=options, status="ok")],
        facts={"basis": basis},
    )


class Evidence(TestCase):
    def test_same_destination_only_input(self):
        old = TripPlan(scope=["activity"], brief={"destination": "Delhi"})
        self.assertIn("days", dict(missing(old)))
        call = dict(tool="itinerary", action="local", area="Delhi")
        with patch("assistant.discovery.resolve_area", return_value=Area("Delhi", (28.6, 77.2))), patch(
            "assistant.discovery.nearby", return_value=[option("Fort")]
        ), patch("assistant.discovery.landmarks", return_value=[]), patch(
            "providers.provider.requests.request", side_effect=AssertionError("unexpected API")
        ):
            value = itinerary(Itinerary(**call), CTX)
        self.assertEqual(value.status, "ok")
        self.assertEqual(rows(value)[0].title, "Fort")
        effects = dict(
            result=dict(place=value.facts["area"], scheduled_days=len(value.sections[0].days)),
            providers=dict(flight=0, hotel=0),
            clarification=dict(fields=[]),
        )
        self.assertEqual(effects["result"]["scheduled_days"], 0)

    def test_display_order_and_more(self):
        c = Catalog({})
        items = [option(str(n)) for n in range(18)]
        c.add("places", result(items), limit=3)
        t = Turn(handlers(), CTX, c)
        t.batch(dict(calls=[dict(tool="itinerary", action="reuse", source_ref="r1")]))
        self.assertEqual(len(rows(c.read("r2", True))), 18)
        self.assertRaises(KeyError, c.option, "r1.4")
        scheduled = result(items)
        scheduled.sections[0].days = [DayPlan(day=1, activity_ids=["3", "0"])]
        c.add("places", scheduled)
        self.assertEqual(c.option("r3.1").id, "3")
        self.assertEqual(c.option("r3.2").id, "0")

    def test_bound_amounts_and_wrong_item(self):
        c = Catalog({})
        c.add("stays", result([stay("North", 6100), stay("South", 7200)]))
        for text, expected in (
            ("[r1.1] [r1.1.price]", "North INR 6,100"),
            # Swapped references and swapped typed prices each name the row the amount belongs to.
            ("[r1.1] costs [r1.2.price] and [r1.2] costs [r1.1.price].",
             "North costs INR 7,200 (South) and South costs INR 6,100 (North)."),
            ("North costs ₹7,200 and South costs ₹6,100.",
             "North costs ₹7,200 (South) and South costs ₹6,100 (North)."),
            ("[r1.1] and [r1.2] cost [r1.1.price] and [r1.2.price].",
             "North and South cost INR 6,100 (North) and INR 7,200."),
            ("For [r1.2.price] you get [r1.2].\nOnly ₹6,100 for North.",
             "For INR 7,200 you get South.\nOnly ₹6,100 for North."),
            ("[r1.1] is [r1.1.price]. Yes, [r1.1.price].", "North is INR 6,100. Yes, INR 6,100."),
            ("It costs [r1.1.price].", "It costs INR 6,100 (North)."),
            ("| Stay | Price |\n|---|---|\n| [r1.1] | [r1.1.price] |\n| South | ₹7,200 |",
             "| Stay | Price |\n|---|---|\n| North | INR 6,100 |\n| South | ₹7,200 |"),
            ("North aside, ₹7,200 (South) works.", "North aside, ₹7,200 (South) works."),
        ):
            with self.subTest(text=text):
                self.assertEqual(grounded(text, c, {"r1"}), (expected, False))

    def test_a_marker_without_a_source_reads_as_a_phrase(self):
        for text, expected in (
            ("**Taj Mahal | Agra** — 09:45", "**Taj Mahal, Agra** — 09:45"),
            ("- [Taj Mahal | Agra]", "- [Taj Mahal, Agra]"),
            ("| Stay | Price |\n|---|---|\n| North | 5 |", "| Stay | Price |\n|---|---|\n| North | 5 |"),
            ("Stay | Price\n--- | ---\nNorth | 5", "Stay | Price\n--- | ---\nNorth | 5"),
        ):
            with self.subTest(text=text):
                self.assertEqual(prose(text), expected)

    def test_references_are_read_however_the_model_spaces_them(self):
        for text, expected in (
            ("Warm [\u202fw1\u202f].", "Warm [w1]."),
            ("Warm [w1, w2] and 【r1.2】.", "Warm [w1][w2] and [r1.2]."),
            ("[ r1.1 ] costs [r1.1.price ].", "[r1.1] costs [r1.1.price]."),
            ("Lunch (s1), Walk (s2, r1.1) (w1). (note)", "Lunch ([s1]), Walk ([s2], [r1.1]) [w1]. (note)"),
            ("[Red Fort | Delhi | w1] [note] [2027]", "[Red Fort | Delhi | w1] [note] [2027]"),
            ("- [Red Fort | Delhi | r1.1] – big", "- Red Fort [r1.1] – big"),
            ("- **Red Fort | Delhi | [r1.1]** – big", "- **Red Fort [r1.1]** – big"),
            ("| Red Fort | Delhi | [r1.1] |", "| Red Fort | Delhi | [r1.1] |"),
        ):
            with self.subTest(text=text):
                self.assertEqual(tidy(text), expected)

    def test_only_the_unsupported_part_is_hidden(self):
        c = Catalog({})
        c.add("stays", result([stay("North", 6100), stay("South", 7200)]))
        c.add("places", result([option("Fort")]))
        items = {"s2": "Lunch"}
        for text, allowed, expected, unverified in (
            ("North costs ₹999 a night.", {"r1"}, "North costs … a night.", True),
            ("The Fort costs ₹999 [w1].", {"r2"}, "The Fort costs ₹999 [w1].", True),
            # An unrelated amount beside priced cards stays, and arithmetic on two named rows is not a claim.
            ("A metro ticket is ₹60.", {"r1"}, "A metro ticket is ₹60.", True),
            ("North saves you ₹1,100 over South.", {"r1"}, "North saves you ₹1,100 over South.", False),
            ("North and South are ₹9,900 together.", {"r1"}, "North and South are … together.", True),
            ("[r1.1] is ₹[r1.1.price] or INR [r1.1.price].", {"r1"}, "North is INR 6,100 or INR 6,100.", False),
            ("Tickets are ₹999.", set(), "Tickets are ₹999.", True),
            ("[r2.1] costs [r2.1.price].", {"r2"}, "Fort costs price unavailable.", False),
            ("Then [s2], then [r2.1].", {"r2"}, "Then Lunch, then Fort.", False),
            ("**Fort** [r2.1] and Lunch ([s2]).", {"r2"}, "**Fort** and Lunch.", False),
            ("**Fort** is quiet. [r2.1]\nGo early. [r2.1]", {"r2"}, "**Fort** is quiet.\nGo early. Fort", False),
            ("- **Fort** — Old Road, Delhi [r2.1]", {"r2"}, "- **Fort** — Old Road, Delhi", False),
            ("After s2 ends (s2 is booked), see r2.1. Terminal s9.", {"r2"},
             "After Lunch ends (Lunch is booked), see Fort. Terminal s9.", False),
            ("My stop ([s2]) first.", {"r2"}, "My stop (Lunch) first.", False),
            ("Skip [r9.1] today [r9.1.price].", {"r1"}, "Skip today.", True),
            ("[s3] [r1] is gone. [r1.1]", set(), "is gone.", True),
            ("आपका बजट ₹40,000 है।  \r\n\n  - ठीक है ", {"r1"},
             "आपका बजट ₹40,000 है।  \r\n\n  - ठीक है ", False),
            ("Carry  40k in cash, [not a reference]. ", {"r1"},
             "Carry  40k in cash, [not a reference]. ", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    grounded(text, c, allowed, known={40000.0}, items=items), (expected, unverified)
                )

    def test_locations_from_different_results_are_isolated(self):
        c = Catalog({})
        c.add("stays", result([stay("North", 6100)]))
        c.add("places", result([option("Fort")]))
        _, _, job, ctx, _ = prepare(
            dict(tool="routes", action="estimate", refs=["r1.1", "r2.1"]), handlers(), CTX, c
        )
        self.assertEqual([o["title"] for o in ctx.attached["items"]], ["North", "Fort"])
        self.assertFalse(CTX.attached)

    def test_draft_party_coverage_and_over_budget(self):
        c = Catalog({})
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
        c.add("flights", result([flight], price_basis="party_fare", **party))
        c.add(
            "stays",
            result(
                [stay("North", 6100)],
                price_basis="whole_stay",
                nights=2,
                check_in="2027-02-01",
                check_out="2027-02-03",
                **party
            ),
        )
        turn = Turn(handlers(), CTX, c)
        turn.shown = ["r1", "r2"]
        report = turn.batch(dict(calls=[], draft=True, budget=15000, currency="INR"))["draft"]
        self.assertEqual(report["known_minor"], 1510000)
        self.assertEqual(report["balance_minor"], -10000)
        self.assertIn("admission", report["unknown"])
        shared = dict(
            saved=dict(id="trip", revision=1, items=[], trip=dict(start="2027-02-01", end="2027-02-03")),
            data=dict(day="2027-02-01"),
        )
        proposal, note = preview(turn, shared, set(turn.shown))
        self.assertIsNotNone(proposal, note)
        self.assertEqual([c["add"]["kind"] for c in proposal["changes"]], ["travel", "travel", "stay"])
        for k, v in (("check_out", "2027-02-05"), ("destination", "Agra"), ("adults", 3)):
            with patch.dict(c.entries["r2"]["data"]["facts"]["basis"], {k: v}):
                self.assertNotIn("known_minor", turn.batch(dict(calls=[], draft=True))["draft"])

    def test_overnight_clash_is_not_saved(self):
        items = dict(
            train=Kept(
                kind="travel",
                title="Overnight",
                start="23:00",
                end="08:00",
                day=DAY,
                end_day="2027-02-02",
                status="booked",
            )
        )
        stop = Kept(title="Breakfast", start="07:30", end="08:30", day="2027-02-02")
        with self.assertRaises(ValueError):
            apply_commands(items, [dict(day=stop.day, key="breakfast", add=stop.model_dump())], DAY, stop.day)

    def test_one_budget_for_repeated_queries(self):
        batch = SearchBatch(1)

        def fake(params):
            batch.take()
            return {"test": 1}

        with patch("providers.provider._serp_search", side_effect=fake) as search:
            batch.run(dict(a=1, b=2))
            batch.run(dict(b=2, a=1))
            self.assertEqual(search.call_count, 1)
            self.assertRaises(ProviderError, batch.run, dict(a=2))

    def test_quota_block_is_visible_without_tracing_keys_or_making_a_search(self):
        with patch.dict(provider._quota, clear=True), patch.object(
            provider.requests, "get"
        ) as account, patch.object(provider.requests, "request") as request, patch.object(
            provider.workflow, "event"
        ) as event, patch.dict(
            provider.os.environ, {"SERP_API_KEY": "offline-private-key"}
        ):
            account.return_value.json.return_value = dict(
                total_searches_left=0, plan_renewal_date="2027-02-12"
            )
            with self.assertRaises(provider.SearchesFinished):
                provider.serp_search(dict(engine="google_maps", q="private-location"))
            request.assert_not_called()
            event.assert_called_once_with(
                None, "SerpApi search skipped", "skipped", reason="Monthly search allowance exhausted"
            )

    def test_limit_prevents_transport_and_preserves_remaining_quota(self):
        batch = SearchBatch(1)
        token = provider.search_batch.set(batch)
        self.addCleanup(provider.search_batch.reset, token)
        with patch.dict(provider.os.environ, {"SERP_API_KEY": "offline"}), patch.dict(
            provider._quota, clear=True
        ), patch.object(provider.requests, "get") as account, patch.object(
            provider.requests, "request"
        ) as request:
            account.return_value.json.return_value = dict(
                total_searches_left=5, plan_renewal_date="2027-02-12"
            )
            request.return_value.status_code = 200
            request.return_value.json.return_value = {"local_results": []}
            provider.serp_search(dict(engine="google_maps", q="Garden"))
            self.assertRaises(ProviderError, provider.serp_search, dict(engine="google_maps", q="Fort"))
            self.assertEqual(request.call_count, 1)
            self.assertEqual(next(iter(provider._quota.values()))[1], 4)


class Changes(TestCase):
    """Each refused change says which item and why. Nothing is written."""

    def setUp(self):
        self.catalog = Catalog({})
        self.catalog.add("itinerary", result([option("Fort"), option("Garden")]))
        self.catalog.add("stays", result([stay("North", 6100)], check_in="2027-02-02"))

        def item(key, title, day="2027-02-01", position=0, **more):
            return dict(id=key, title=title, day=day, position=position, **more)

        self.shared = dict(
            saved=dict(
                id="trip",
                revision=4,
                trip=dict(start="2027-02-01", end="2027-02-03"),
                items=[
                    item("a", "Walk", start="09:00", end="10:00"),
                    item("b", "Lunch", position=1, start="12:00", end="13:00", status="booked"),
                    item("c", "Tea", position=2, start="16:00", end="17:00"),
                    item("d", "Night bus", position=3, end_day="2027-02-02", kind="travel"),
                    item("e", "Surprise party", day="2027-02-02", start="10:00", end="11:00"),
                ],
            ),
            data=dict(day="2027-02-01"),
            keys=dict(s1="a", s2="b", s3="c", s4="d"),
        )

    def run_edits(self, *edits):
        turn = Turn(handlers(), CTX, self.catalog)
        turn.edits = list(edits)
        before = deepcopy(self.shared)
        outcome = preview(turn, self.shared, {"r1", "r2"})
        self.assertEqual(self.shared, before)
        return outcome

    def day_after(self, proposal, day=DAY):
        items = {
            i["id"]: Kept.model_validate({k: v for k, v in i.items() if k != "id"})
            for i in self.shared["saved"]["items"]
        }
        apply_commands(items, proposal["changes"], DAY, date(2027, 2, 3))
        lunch = items["b"]
        self.assertEqual((lunch.day, lunch.start, lunch.end, lunch.status), (DAY, "12:00", "13:00", "booked"))
        return [item.title for _, item in ordered(items, day)]

    def test_each_refusal_names_what_is_wrong(self):
        add = dict(op="add", option="r1.1")
        for edits, expected in (
            ([dict(add, option="r9.1")], ["r9.1 is not one of the results"]),
            ([dict(add, option="r1.99")], ["r1.99 is not one of the results"]),
            ([dict(add, option="Red private Fort")], ["result reference"]),
            ([dict(op="add")], ["result reference"]),
            ([dict(op="move", item="s9")], ["s9 is not a stop on the shared day"]),
            ([dict(op="move", item="the private lunch")], ["stop on the shared day"]),
            ([dict(add, before="s9")], ["s9 is not a stop on the shared day"]),
            ([dict(add, day="2027-03-01")], ["Fort", "2027-02-01 to 2027-02-03"]),
            ([add, add], ["Fort is already on 2027-02-01"]),
            ([dict(add, start="12:30", end="13:30")], ["Fort", "clashes with Lunch 12:00"]),
            ([dict(add, day="2027-02-02", start="10:30", end="11:30")], ["clashes with a stop that was not shared"]),
            ([dict(op="move", item="s2", day="2027-02-02")], ["Lunch is booked"]),
            ([dict(op="move_to_ideas", item="s4")], ["Night bus", "several days"]),
            ([dict(op="add", option="r2.1")], ["North", "check-in on 2027-02-02"]),
            ([dict(op="move_to_ideas", item="s1"), dict(add, before="s1")], ["Walk is in Ideas"]),
            ([dict(add, day="2027-02-02", before="s1")], ["Walk is on another day"]),
            ([dict(add, op="add_to_ideas", start="10:00")], ["Fort", "Ideas"]),
            ([dict(add, start="11:00", end="10:00")], ["Fort", "end time is before the start time"]),
            ([dict(op="move", item="s1", start="11:00", end="10:00")], ["Walk", "end time is before"]),
            ([add, dict(add, option="r1.2", start="9am-private")], ["edits.1.start: String should match"]),
            ([dict(add, op="swap-private")], ["edits.0.op: Input should be 'add'"]),
        ):
            with self.subTest(edits=edits):
                proposal, note = self.run_edits(*edits)
                self.assertIsNone(proposal)
                for part in expected:
                    self.assertIn(part, note)
                self.assertNotIn("private", note)
                self.assertNotIn("Surprise", note)

    def test_before_places_the_added_item(self):
        for edit, expected in (
            (dict(op="add", option="r1.1", before="s2"), ["Walk", "Fort", "Lunch", "Tea", "Night bus"]),
            (dict(op="add", option="r1.1", before=None, start=None, day=None), None),
            (dict(op="replace", item="s1", option="r1.1", before="s3"), ["Lunch", "Fort", "Tea", "Night bus"]),
        ):
            with self.subTest(edit=edit):
                proposal, note = self.run_edits(edit)
                self.assertIsNotNone(proposal, note)
                day = self.day_after(proposal)
                if expected:
                    self.assertEqual(day, expected)

    def test_an_older_result_no_longer_offers_its_stop_references(self):
        value = result([option("Fort")])
        value.facts = {"preview": {"changes": [{"op": "move_to_ideas", "item_ref": "s2"}]}}
        ref = self.catalog.add("itinerary", value)
        self.assertIn("item_ref", str(self.catalog.preview(ref)))
        self.assertNotIn("item_ref", str(self.catalog.preview(ref, old=True)))
