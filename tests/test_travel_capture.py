from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import requests

from scripts import capture_travel

KEYS = {"RAILCORE_API_KEY": "dummy-rail-key", "GEOAPIFY_API_KEY": "dummy-geo-key"}
NAMES = ["geoapify_place.json", "railcore_busy.json", "railcore_overnight.json", "railcore_stations.json"]


class Response:
    def __init__(self, body=None, status=200):
        self.status_code = status
        self.body = {"results": [1, 2]} if body is None else body
        self.headers = {"X-RailCore-RateLimit-Remaining": "9", "X-RailCore-RateLimit-Day-Remaining": "49"}

    def json(self):
        return self.body


class CaptureTests(unittest.TestCase):
    def run_capture(self, answers, env=KEYS):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out, self.printed = Path(folder.name), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(capture_travel, "load_dotenv"), \
                patch.object(capture_travel.requests, "get", side_effect=answers) as self.get, \
                redirect_stdout(self.printed):
            return capture_travel.main(["--date", "2027-01-05", "--later", "2027-01-20", "--out", folder.name])

    def saved(self):
        return {p.name: p.read_text(encoding="utf-8") for p in sorted(self.out.iterdir())}

    def assert_no_key(self):
        for text in [self.printed.getvalue(), *self.saved().values()]:
            for key in KEYS.values():
                self.assertNotIn(key, text)

    def test_good_run(self):
        self.assertEqual(self.run_capture([Response() for _ in range(4)]), 0)
        self.assertEqual(self.get.call_count, 4)
        files = self.saved()
        self.assertEqual(list(files), NAMES)
        busy = json.loads(files["railcore_busy.json"])
        self.assertEqual((busy["status"], busy["request"]["params"]["date"]), (200, "2027-01-05"))
        self.assertEqual(busy["limits"]["X-RailCore-RateLimit-Day-Remaining"], "49")
        self.assertNotIn("limits", json.loads(files["geoapify_place.json"]))
        self.assertTrue(all(c.kwargs["timeout"] == (5, 30) for c in self.get.call_args_list))
        self.assertEqual(self.get.call_args_list[0].kwargs["headers"], {"X-RailCore-Key": "dummy-rail-key"})
        self.assertEqual(self.get.call_args_list[3].kwargs["params"]["apiKey"], "dummy-geo-key")
        self.assert_no_key()

    def test_missing_key_makes_no_request(self):
        for name in KEYS:
            with self.subTest(name), self.assertRaises(SystemExit) as stopped:
                self.run_capture([], {k: v for k, v in KEYS.items() if k != name})
            self.assertIn(name, str(stopped.exception))
            self.get.assert_not_called()

    def test_one_timeout_keeps_the_others(self):
        timeout = requests.Timeout("url?apiKey=dummy-geo-key dummy-rail-key")
        self.assertEqual(self.run_capture([Response(), timeout, Response(), Response()]), 1)
        self.assertEqual(self.get.call_count, 4)
        self.assertEqual(list(self.saved()), NAMES)
        self.assertEqual(json.loads(self.saved()["railcore_busy.json"])["body"], {"error": "Timeout"})
        self.assert_no_key()

    def test_http_error_is_saved(self):
        limited = Response({"message": "slow down"}, 429)
        self.assertEqual(self.run_capture([limited, Response(), Response(), Response()]), 1)
        self.assertEqual(json.loads(self.saved()["railcore_stations.json"])["status"], 429)
        self.assertIn("slow down", self.printed.getvalue())

    def test_echoed_key_is_refused(self):
        echo = Response({"query": {"apiKey": "dummy-geo-key"}}, 401)
        self.assertEqual(self.run_capture([Response(), Response(), Response(), echo]), 1)
        self.assertNotIn("geoapify_place.json", self.saved())
        self.assertEqual(len(self.saved()), 3)
        self.assert_no_key()


if __name__ == "__main__":
    unittest.main()
