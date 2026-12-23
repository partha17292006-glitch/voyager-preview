import json
import unittest
from collections import Counter
from types import SimpleNamespace

from evaluation.benchmark import exercise, offline
from evaluation.scenarios import FULL, scenarios


class AcceptanceTests(unittest.TestCase):
    def test_streaming_does_not_add_searches(self):
        with offline() as (client, provider):
            def stream(path, **kwargs):
                response = client.post(path + "/stream", **kwargs)
                self.assertEqual(response.status_code, 200)
                final = json.loads(response.text.splitlines()[-1])
                self.assertEqual(final["type"], "result")
                return SimpleNamespace(status_code=200, json=lambda: final["response"])

            for case in scenarios():
                with self.subTest(case=case.name):
                    exercise(client, provider, case, {"ms": []})
                    expected = Counter(k for k, _ in provider.calls)
                    exercise(SimpleNamespace(post=stream), provider, case, {"ms": []})
                    self.assertEqual(Counter(k for k, _ in provider.calls), expected)

    def test_benchmark_coverage(self):
        cases = list(scenarios())
        self.assertGreaterEqual(len(cases), 50)
        self.assertEqual(len({case.name for case in cases}), len(cases))
        self.assertEqual({case.sections for case in cases}, {FULL, *((k,) for k in FULL)})
