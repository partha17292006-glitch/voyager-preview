"""The measurement runner, driven by a scripted model. No network, no quota."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from groq import RateLimitError
from langchain_core.messages import AIMessage

from evaluation import assistant_run
from test_assistant import Script


def search(query):
    return AIMessage(content="", tool_calls=[dict(id="s", name="web_search", args={"queries": [query]})])


def run(*responses, case=(1,), wordings=1, questions=False):
    model = Script()
    model.responses = list(responses)
    out = io.StringIO()
    totals = assistant_run.run(model, case, wordings, questions, pause=0, streams=[out])
    return totals, [json.loads(line) for line in out.getvalue().splitlines()]


class Runner(unittest.TestCase):
    def test_search_then_answer(self):
        totals, (line, _) = run(search("Delhi sights"), "Start at the [Red Fort | Delhi | w1].")
        turn = line["turns"][0]
        self.assertEqual([(c["tool"], c["action"]) for c in turn["calls"]], [("web_search", "search")])
        self.assertEqual((turn["cards"], turn["model_calls"], totals["model_calls"]), (1, 2, 2))
        self.assertEqual((turn["places_marked"], turn["places_mapped"], turn["places_missed"]), (1, 1, []))
        self.assertEqual((line["outcome_problems"], line["route_differences"], turn["leaked"]), ([], [], []))

    def test_missing_search_is_a_route_difference_and_unmeasured_never_passes(self):
        totals, (line, _) = run("Red Fort, Qutub Minar.")
        self.assertIn("missing call", " ".join(line["route_differences"]))
        self.assertEqual(line["outcome_problems"], [])
        unmeasured = " ".join(line["unmeasured"])
        for effect in ("result.place", "clarification.fields"):
            self.assertIn(effect, unmeasured)
        self.assertEqual(totals["unmeasured"], 2)

    def test_missed_place_has_a_reason_and_leaks_are_outcome_problems(self):
        _, (line, _) = run(search("Delhi sights"), "See [Moon Palace | Delhi | w1], 【1】 and [ w1.")
        self.assertIn("name not in source", line["turns"][0]["places_missed"][0])
        self.assertIn("leaked markers", " ".join(line["outcome_problems"]))
        self.assertEqual(len(line["turns"][0]["leaked"]), 2)
        self.assertTrue(assistant_run.geocode_row("Humayun’s Tomb, Delhi"))
        self.assertEqual(assistant_run.geocode_row("Meghalaya, India")["result_type"], "state")
        self.assertEqual(assistant_run.geocode_row("Delhi")["result_type"], "city")

    def test_two_turns_keep_one_thread(self):
        model = Script()
        model.responses = ["When would you like to fly?", "Noted."]
        out = io.StringIO()
        assistant_run.run(model, (12,), 1, False, pause=0, streams=[out])
        self.assertEqual(len(json.loads(out.getvalue().splitlines()[0])["turns"]), 2)
        self.assertIn("When would you like to fly?", [m.content for m in model.seen[1]])

    def test_questions_record_the_full_reply_without_a_score(self):
        answer = "Pack layers. " * 200
        _, lines = run(*[answer] * len(assistant_run.QUESTIONS), case=(), questions=True)
        self.assertEqual(lines[0]["turns"][0]["reply"].strip(), answer.strip())
        self.assertNotIn("outcome_problems", lines[0])
        self.assertEqual(lines[-1]["totals"]["finished"], len(assistant_run.QUESTIONS))
        self.assertEqual(assistant_run.search_pages("how much to tip a houseboat crew"), [])

    def test_unknown_url_raises(self):
        calls = []
        request_json, _ = assistant_run.fixtures(calls)
        with self.assertRaises(AssertionError):
            request_json("X", "GET", "https://unknown.example/api")
        self.assertEqual(calls[0][0], "unknown")

    def test_quota_error_stops_cleanly(self):
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com"))
        quota = RateLimitError("tokens per day, try again in 14m", response=response, body=None)
        totals, lines = run("A wait between flights.", quota, case=(31,), wordings=3)
        self.assertEqual((totals["finished"], totals["not_run"], len(lines)), (1, 2, 2))
        self.assertIn("daily token", totals["stopped"])

    def test_minute_limit_is_recorded_and_the_run_continues(self):
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com"))
        text = "organization org_abc on tokens per minute (TPM): Limit 8000, Used 7000, Requested 3000. try again in 12s"
        quota = RateLimitError(text, response=response, body=None)
        totals, lines = run(quota, "A wait between flights.", case=(31,), wordings=2)
        self.assertEqual((totals["finished"], totals["not_run"], totals["model_failures"]), (2, 0, 1))
        found = lines[0]["turns"][0]["model_failures"][0]
        self.assertEqual(found["numbers"], {"Limit": "8000", "Used": "7000", "Requested": "3000"})
        self.assertNotIn("org_abc", json.dumps(lines))

    def test_rupees_and_hindi_are_written(self):
        console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with tempfile.TemporaryDirectory() as folder, patch("sys.stdout", console):
            path = Path(folder) / "out.jsonl"
            model = Script()
            model.responses = ["लेओवर: उड़ानों के बीच रुकना। किराया ₹ में दिखता है।"]
            with patch.object(assistant_run, "make_model", return_value=model), \
                    patch.object(assistant_run, "load_dotenv"), patch.dict("os.environ"):
                assistant_run.main(["--case", "31", "--wordings", "1", "--pause", "0", "--out", str(path)])
            written = path.read_text(encoding="utf-8")
            console.flush()
            printed = console.buffer.getvalue().decode("utf-8")
        for text in (written, printed):
            self.assertIn("₹ में", text)
            self.assertIn("लेओवर", text)


if __name__ == "__main__":
    unittest.main()
