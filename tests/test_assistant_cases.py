import unittest
from evaluation.assistant_cases import CASES, Observation, compare


class Evaluation(unittest.TestCase):
    def test_cases_are_complete_and_unobserved_effects_never_pass(self):
        self.assertEqual([c.number for c in CASES], list(range(1, 33)))
        for case in CASES:
            self.assertEqual(len(case.held_out), 2)
            for conversation in (case.reported, *case.held_out):
                self.assertEqual(len(conversation), len(case.rules), case.number)
            self.assertTrue(compare(case, ()), case.number)
            self.assertTrue(compare(case, tuple(Observation() for rule in case.rules)), case.number)

    def test_unrequested_search_is_reported(self):
        case = CASES[30]
        evidence = dict(
            providers=dict(total=0),
            clarification=dict(fields=[]),
            draft=dict(created=False),
            db=dict(trip_writes=0),
        )
        self.assertEqual(compare(case, (Observation((), evidence),)), [])
        self.assertTrue(compare(case, (Observation((dict(tool="flights"),), evidence),)))
