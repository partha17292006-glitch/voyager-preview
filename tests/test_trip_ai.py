"""The AI caller against small fake models. Nothing is sent anywhere and nothing really sleeps."""
import json
import os
import unittest
from unittest.mock import patch

import groq
import httpx
import openai
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from config.models import FallbackModel
from core.capacity import MeteredModel, ModelBudgetExceeded, current
from trip_agent import ai


class Answer(BaseModel):
    city: str
    nights: int


GOOD = '{"city": "Jaipur", "nights": 4}'
REQUEST = httpx.Request("POST", "https://example.invalid")


def status(kind, code, headers=None, body=None):
    response = httpx.Response(code, request=REQUEST, headers=headers or {})
    return kind("private org_123 sk-secret", response=response, body=body or {})


class Fake:
    """Replies with each prepared item in turn; an exception is raised, a string becomes a message."""

    def __init__(self, *replies):
        self.replies, self.sent, self.options = list(replies), [], []

    def bind(self, **options):
        self.options.append(options)
        return self

    def invoke(self, messages):
        self.sent.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(reply) if isinstance(reply, str) else reply


class AskTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"OPENAI_BASE_URL": ""}))
        self.now, self.waits = 1000.0, []
        self.enterContext(patch.object(ai, "monotonic", lambda: self.now))
        self.enterContext(patch.object(ai, "pause", self.pause))

    def pause(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    def ask(self, model, check=lambda value: [], seconds=100, settle=None):
        return ai.ask(model, "Plan the trip.", {"destination": "Jaipur"}, Answer, check, self.now + seconds, settle)

    def fails(self, model, calls, **kwargs):
        with self.assertRaises(ai.AIFailed) as caught:
            self.ask(model, **kwargs)
        self.assertEqual(caught.exception.calls, calls)
        self.assertEqual(len(model.sent), calls)
        for private in ("private", "org_123", "sk-secret"):
            self.assertNotIn(private, str(caught.exception))
        return str(caught.exception)

    def test_one_call_with_rules_schema_and_payload(self):
        model = Fake(GOOD)
        value, calls = self.ask(model)
        self.assertEqual((value, calls), (Answer(city="Jaipur", nights=4), 1))
        system, human = model.sent[0]
        self.assertEqual((system.type, human.type), ("system", "human"))
        self.assertIn("Plan the trip.", system.content)
        self.assertIn(json.dumps(Answer.model_json_schema()), system.content)
        self.assertIn("Reply with one JSON object only", system.content)
        self.assertEqual(json.loads(human.content), {"destination": "Jaipur"})
        self.assertEqual(model.options, [{"timeout": 30}])

    def test_custom_address_settings(self):
        model = Fake(GOOD)
        with patch.dict(os.environ, OPENAI_BASE_URL="https://example.invalid/v1"):
            self.ask(model)
        self.assertEqual(model.options[0]["temperature"], 0)
        self.assertFalse(model.options[0]["extra_body"]["chat_template_kwargs"]["enable_thinking"])

    def test_answers_wrapped_in_other_things(self):
        parts = [{"type": "reasoning", "text": "{"}, {"type": "text", "text": GOOD[:9]}, GOOD[9:]]
        for reply in (f"```json\n{GOOD}\n```", f"Here is the plan:\n```\n{GOOD}\n```\nEnjoy.",
                      f"Sure, here it is: {GOOD} Have fun.", f"<think>maybe {{\"city\": 1}}</think>\n{GOOD}",
                      AIMessage(parts)):
            with self.subTest(reply=reply):
                self.assertEqual(self.ask(Fake(reply)), (Answer(city="Jaipur", nights=4), 1))

    def test_two_temporary_errors_then_success(self):
        model = Fake(status(openai.InternalServerError, 503), openai.APITimeoutError(request=REQUEST), GOOD)
        self.assertEqual(self.ask(model)[1], 3)
        self.assertEqual(self.waits, [1, 3])

    def test_three_temporary_errors_fail(self):
        for error in (status(openai.InternalServerError, 503), status(groq.APIStatusError, 408),
                      groq.APIConnectionError(request=REQUEST)):
            with self.subTest(error=type(error).__name__):
                self.waits.clear()
                self.fails(Fake(error, error, error, GOOD), 3)
                self.assertEqual(self.waits, [1, 3])

    def test_short_rate_limit_waits_as_asked(self):
        for kind in (openai.RateLimitError, groq.RateLimitError):
            self.waits.clear()
            self.assertEqual(self.ask(Fake(status(kind, 429, {"Retry-After": "45"}), GOOD))[1], 2)
            self.assertEqual(self.waits, [45])

    def test_long_rate_limit_quota_key_and_bad_request_fail_at_once(self):
        for error, word in (
                (status(groq.RateLimitError, 429, {"Retry-After": "46"}), "rate limit"),
                (status(openai.RateLimitError, 429), "rate limit"),  # no wait given means a minute
                (status(openai.RateLimitError, 429, {"Retry-After": "1"}, {"code": "insufficient_quota"}), "credit"),
                (status(openai.AuthenticationError, 401), "access key"),
                (status(groq.AuthenticationError, 401), "access key"),
                (status(openai.BadRequestError, 400), "could not handle")):
            with self.subTest(word=word):
                self.assertIn(word, self.fails(Fake(error, GOOD), 1))
                self.assertEqual(self.waits, [])

    def test_bad_json_is_repaired(self):
        for bad in ("no idea", "", '{"city": "Jaipur"}', "[1]"):
            with self.subTest(bad=bad):
                model = Fake(bad, GOOD)
                self.assertEqual(self.ask(model)[1], 2)
                system, human, answer, fix = model.sent[1]
                self.assertEqual((system, human), tuple(model.sent[0]))
                self.assertEqual(answer.type, "ai")
                self.assertIn("Fix these problems", fix.content)

    def test_failed_check_is_sent_back_twice_at_most(self):
        check = lambda value: [] if value.nights == 4 else ["Nights must be 4."]
        wrong = GOOD.replace("4", "9")
        model = Fake(wrong, GOOD)
        self.assertEqual(self.ask(model, check)[1], 2)
        self.assertIn("Nights must be 4.", model.sent[1][-1].content)
        self.assertEqual(model.sent[1][-2].content, wrong)
        others = [GOOD.replace("4", nights) for nights in "78"]
        self.fails(Fake(wrong, *others, GOOD), 3, check=check)

    def test_the_same_answer_again_is_not_asked_a_third_time(self):
        check = lambda value: [] if value.nights == 4 else ["Nights must be 4."]
        nine = GOOD.replace("4", "9")
        self.fails(Fake(nine, nine, GOOD), 2, check=check)
        self.assertEqual(self.ask(Fake(nine, nine, GOOD), check, settle=lambda value, _: value.nights), (9, 2))

    def test_anything_after_the_object_is_ignored(self):
        for text in (GOOD + "}", GOOD + "\n" + GOOD, "Here it is: " + GOOD + " Enjoy!", "```json\n" + GOOD + "}\n```"):
            with self.subTest(text):
                self.assertEqual(self.ask(Fake(text))[1], 1)

    def test_the_caller_can_allow_fewer_repairs(self):
        check = lambda value: [] if value.nights == 4 else ["Nights must be 4."]
        nine = GOOD.replace("4", "9")
        for repairs, calls in ((0, 1), (1, 2)):
            model = Fake(nine, nine, nine)
            value = ai.ask(model, "Plan.", {}, Answer, check, self.now + 100, lambda v, _: v, repairs=repairs)
            self.assertEqual((9, calls, calls), (value[0].nights, value[1], len(model.sent)))

    def test_temporary_errors_and_repairs_are_counted_separately(self):
        down = status(openai.InternalServerError, 503)
        self.assertEqual(self.ask(Fake(down, down, "bad", down, down, "worse", GOOD))[1], 7)

    def test_length_cut_asks_for_a_shorter_answer(self):
        model = Fake(AIMessage('{"city": "Jaipur", "nights": 4', response_metadata={"finish_reason": "length"}), GOOD)
        self.assertEqual(self.ask(model)[1], 2)
        self.assertIn("shorter", model.sent[1][-1].content)

    def test_settle_only_after_the_last_round(self):
        seen = []
        def settle(value, problems):
            seen.append((value.nights, problems))
            return "settled"
        check = lambda value: [] if value.nights == 4 else [f"{value.nights} is wrong."]
        nine = GOOD.replace("4", "9")
        self.assertEqual(self.ask(Fake(nine, GOOD), check, settle=settle)[1], 2)
        self.assertEqual(seen, [])
        replies = (nine, GOOD.replace("4", "8"), GOOD.replace("4", "7"))
        self.assertEqual(self.ask(Fake(*replies), check, settle=settle), ("settled", 3))
        self.assertEqual(seen, [(7, ["7 is wrong."])])
        # An unreadable, refused or late repair falls back to the last readable answer.
        self.assertEqual(self.ask(Fake(nine, "not json", "still not json"), check, settle=settle), ("settled", 3))
        self.assertEqual(self.ask(Fake(nine, status(openai.AuthenticationError, 401)), check, settle=settle),
                         ("settled", 2))
        self.assertEqual([(9, ["9 is wrong."])] * 2, seen[1:])
        self.fails(Fake("not json", "still not json", "no json"), 3, check=check, settle=settle)
        self.fails(Fake(nine, GOOD.replace("4", "8"), "not json"), 3, check=check)

    def test_no_call_with_under_eight_seconds(self):
        self.fails(Fake(GOOD), 0, seconds=7.9)
        self.assertEqual(self.ask(Fake(GOOD), seconds=8)[1], 1)
        self.fails(Fake(status(openai.InternalServerError, 503), GOOD), 1, seconds=8.5)
        self.assertEqual(self.waits, [])  # no point waiting when no call can follow

    def test_timeout_shrinks_towards_the_deadline(self):
        model = Fake("bad", "worse", GOOD)
        def check(value):
            return []
        original = model.invoke
        def slow(messages):
            self.now += 30
            return original(messages)
        model.invoke = slow
        self.ask(model, check, seconds=90)
        self.assertEqual([options["timeout"] for options in model.options], [30, 30, 28])
        model = Fake("bad", GOOD)
        original, model.invoke = model.invoke, slow
        self.fails(model, 1, seconds=37)

    def test_wrapped_models(self):
        primary, backup = Fake(status(groq.RateLimitError, 429, {"Retry-After": "60"})), Fake(GOOD)
        self.assertEqual(self.ask(FallbackModel(primary, backup))[1], 1)
        self.assertEqual(primary.options, backup.options)

        class Customer:
            def tokens(self, used=0):
                pass

            def provider(self, name):
                pass

        token = current.set(Customer())
        self.addCleanup(current.reset, token)
        self.assertEqual(self.ask(MeteredModel(Fake(GOOD)))[1], 1)

    def test_usage_budget_becomes_ai_failed(self):
        error = ModelBudgetExceeded(429, "private")
        model = Fake(error)
        with self.assertRaises(ai.AIFailed) as caught:
            self.ask(model)
        self.assertIn("usage limit", str(caught.exception))
        self.assertEqual(caught.exception.calls, 0)  # refused before reaching the provider


if __name__ == "__main__":
    unittest.main()
