"""Behavior at the boundaries between search, preview, persistence and the model."""

from datetime import date
from unittest import TestCase
from unittest.mock import patch

from assistant.catalog import Catalog, grounded, rows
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
        self.assertEqual(grounded("[r1.1] [r1.1.price]", c, {"r1"}), "North INR 6,100")
        for bad in ("[r1.1] [r1.2.price]", "[r1.2] ₹6100", "[r9.1] [r9.1.price]"):
            self.assertNotIn("INR", grounded(bad, c, {"r1"}))
            self.assertNotIn("₹", grounded(bad, c, {"r1"}))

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
