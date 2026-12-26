"""The separate checker: the maps pass, it really catches wrong answers, and travel/ names no town."""
import json
import re
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from io import TextIOWrapper, BytesIO
from pathlib import Path
from unittest.mock import patch

from evaluation import travel_eval as checker
from travel import limits

ROOT = Path(__file__).resolve().parent.parent


def hand_map(name):
    return next(raw for raw in checker.hand_maps() if raw["name"] == name)


class Maps(unittest.TestCase):
    def test_the_maps_pass(self):
        output = TextIOWrapper(BytesIO(), encoding="utf-8")
        with redirect_stdout(output):
            code = checker.main([])
            output.flush()
            text = output.buffer.getvalue().decode("utf-8")
        self.assertEqual(code, 0, text)
        self.assertIn("102 maps, 102 passed", text)
        share = int(re.search(r"random maps \((\d+)%\) showed a route with 2 or more rides", text)[1])
        self.assertGreaterEqual(share, 25)

    def test_the_numbers_match_the_app(self):
        """The checker writes each number again from the plan. A difference is named."""
        pairs = {name: (getattr(checker, name), getattr(limits, name)) for name in (
            "CAB_ONLY_MAX", "CAB_START", "HUB_CAB_MAX", "HUB_REACH_KM", "CAB_SHARE_MAX", "CAB_DELAY",
            "SKIP_CAB_KM", "WALK_MINUTES_PER_KM", "NIGHT_START", "NIGHT_END", "CAB_SMALL_SEATS",
            "CAB_SMALL_RATE", "CAB_BIG_SEATS", "CAB_BIG_RATE", "CAB_MINIMUM", "LONG_CAB_KM",
            "LONG_CAB_BILLED_KM", "FULL_FARE_AGE", "SAME_CITY_KM", "FLIGHT_MUST_SAVE", "FLIGHT_KMH",
            "FLIGHT_OVERHEAD", "FAST_ROAD_KMH", "SHOWN", "PER_KIND", "RAIL_REQUESTS", "STATION_REQUESTS",
            "FARE_REQUESTS", "FLIGHT_REQUESTS", "MAX_RIDES", "CHANGE_KM", "CHANGE_WAIT_MAX",
            "ROUGH_ROAD_FACTOR", "ROUGH_ROAD_KMH")}
        pairs["late"] = (checker.LATE["train"], checker.LATE["flight"]), (limits.LATE_TRAIN, limits.LATE_FLIGHT)
        pairs["train wait"] = checker.WAIT["train"], (limits.TRAIN_BEFORE, limits.TRAIN_AFTER)
        pairs["flight wait"] = checker.WAIT["flight"], (limits.FLIGHT_BEFORE, limits.FLIGHT_AFTER)
        different = [f"{name}: plan {plan}, app {app}" for name, (plan, app) in pairs.items() if plan != app]
        self.assertEqual(different, [])


class Catches(unittest.TestCase):
    """A right answer is changed in one way, and the checker must say so."""
    @classmethod
    def setUpClass(cls):
        cls.world, cls.response = checker.run(hand_map("trains and flights"))

    def errors(self, change=None, world=None):
        response = self.response.model_copy(deep=True)
        if change:
            change(response)
        return " | ".join(checker.check(world or self.world, response))

    def train(self, response):
        return next(r for r in response.options if r.kind == "train")

    def test_the_unchanged_answer_is_right(self):
        self.assertEqual(self.errors(), "")

    def test_a_wrong_cost(self):
        def change(response):
            self.train(response).legs[0].high += 1
            self.train(response).high += 1
        self.assertIn("leg 1 high", self.errors(change))

    def test_a_wrong_time(self):
        def change(response):
            self.train(response).legs[2].start -= timedelta(minutes=5)
        self.assertIn("leg 3 start", self.errors(change))

    def test_a_wrong_total_time(self):
        def change(response):
            self.train(response).minutes -= 1
        self.assertIn("minutes is", self.errors(change))

    def test_a_wrong_order(self):
        self.assertIn("not in order", self.errors(lambda response: response.options.reverse()))

    def test_a_wrong_label(self):
        def change(response):
            for route in response.options:
                route.labels = [label for label in route.labels if label != "Cheapest"]
            response.options[-1].labels.append("Cheapest")
        self.assertIn("Cheapest is marked on the wrong route", self.errors(change))

    def test_a_cheaper_route_removed(self):
        self.assertIn("missed:", self.errors(lambda response: response.options.pop(0)))

    def test_the_fastest_route_removed(self):
        def change(response):
            response.options.remove(min(response.options, key=lambda r: r.minutes))
        self.assertIn("missed:", self.errors(change))

    def test_a_missing_left_out_line(self):
        world, response = checker.run(hand_map("tight maximum price"))
        self.assertTrue(response.left_out)
        response.left_out.pop()
        self.assertIn("left-out counts wrong", " ".join(checker.check(world, response)))

    def test_a_wrong_left_out_count(self):
        world, response = checker.run(hand_map("all trains cancelled"))
        response.left_out = [line.replace("2 trains", "1 train") for line in response.left_out]
        self.assertIn("left-out counts wrong", " ".join(checker.check(world, response)))

    def test_a_missing_failure_message(self):
        world, response = checker.run(hand_map("train service failing"))
        self.assertTrue(response.missing)
        response.missing = []
        self.assertIn("train failure not stated", " ".join(checker.check(world, response)))

    def test_a_cancelled_train_shown(self):
        world, response = checker.run(hand_map("trains and flights"))
        number = self.train(response).legs[1].details[0].split()[0]
        for _, _, _, found in world.calls:
            for service in found:
                if service.number == number:
                    service.classes[0].status = "TRAIN_CANCELLED"
        self.assertIn("a train route shown that is not valid", " ".join(checker.check(world, response)))

    def test_a_connection_one_minute_too_short(self):
        """The app is told a late train costs one minute less, so it offers a change that cannot be relied on."""
        with patch.object(limits, "LATE_TRAIN", limits.LATE_TRAIN - 1):
            world, response = checker.run(hand_map("connection one minute under"))
        self.assertEqual([route.kind for route in response.options], ["train+train"])
        self.assertIn("a train+train route shown that is not valid", " ".join(checker.check(world, response)))

    def test_a_missing_cheaper_chain(self):
        world, response = checker.run(hand_map("change at the same station"))
        self.assertEqual([route.kind for route in response.options], ["train+train"])
        response.options.pop()
        response.status = "nothing"
        self.assertIn("missed: train+train", " ".join(checker.check(world, response)))

    def test_a_wrong_sum_over_legs(self):
        world, response = checker.run(hand_map("change at the same station"))
        response.options[0].high += 1
        self.assertIn("the high money of the legs does not add up", " ".join(checker.check(world, response)))

    def test_a_seventh_train_request(self):
        world, response = checker.run(hand_map("train requests used up"))
        self.assertEqual(checker.check(world, response), [])
        kind, a, b, found = world.calls[-1]
        world.calls.append((kind, a, b, found))
        world.asks.append(world.asks[-1] | {"day": world.asks[-1]["day"] + timedelta(days=1)})
        world.requests["trains"] += 1
        response.requests["trains"] += 1
        self.assertIn("7 rail requests, at most 6", " ".join(checker.check(world, response)))

    def test_a_wrong_request_count(self):
        def change(response):
            response.requests["trains"] += 1
        self.assertIn("requests say", self.errors(change))


class NoTownsInTheCode(unittest.TestCase):
    """The app must work anywhere in India, so travel/ may not name a town or an airport."""
    def test_no_town_is_written_in_travel(self):
        def read(name):
            return json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))

        names = set(read("cities.json"))
        for *_, name in read("airports.json").values():
            for part in name.split("/"):
                names.add(part)
                # "Agra Airport / ..." also names the town
                names.add(re.split(r"(?i)\b(?:international|domestic|airport|air|airfield)\b", part)[0])
        names = {name.strip().casefold() for name in names if len(name.strip()) >= 5}
        longest = max(len(re.findall(r"\w+", name)) for name in names)
        found = []
        for path in sorted((ROOT / "travel").glob("*.py")):
            words = re.findall(r"\w+", path.read_text(encoding="utf-8").casefold())
            runs = {" ".join(words[i:i + n]) for n in range(1, longest + 1) for i in range(len(words) - n + 1)}
            found += [f"{path.name}: {name}" for name in sorted(names & runs)]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
