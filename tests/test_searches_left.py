"""The free check that stops a web search when the month's searches are used up."""
import os
import unittest
from unittest.mock import Mock, patch

import requests

from providers import provider
from providers.provider import ProviderError, SearchesFinished, serp_search


class SearchesLeft(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"SERP_API_KEY": "offline-key"}))
        self.enterContext(patch.dict(provider._quota, clear=True))
        self.search = self.enterContext(patch.object(provider, "request_json", return_value={"local_results": []}))

    def account(self, **answer):
        return self.enterContext(patch.object(provider.requests, "get", return_value=Mock(json=lambda: answer)))

    def test_none_left_sends_nothing_and_says_when(self):
        check = self.account(total_searches_left=0, plan_renewal_date="2027-01-03")
        for _ in range(3):
            with self.assertRaises(SearchesFinished) as failed:
                serp_search({"engine": "google_maps"})
        self.assertEqual(failed.exception.message,
                         "Our free searches for this month are finished. They renew on 3 January.")
        self.assertIsInstance(failed.exception, ProviderError)
        self.search.assert_not_called()
        self.assertEqual(check.call_count, 1)  # remembered for a few minutes

    def test_some_left_searches(self):
        self.account(total_searches_left=1, plan_renewal_date="2027-01-03")
        serp_search({"engine": "google_maps"})
        self.search.assert_called_once()

    def test_a_missing_date_still_explains(self):
        self.account(total_searches_left=0)
        with self.assertRaises(SearchesFinished) as failed:
            serp_search({"engine": "google_maps"})
        self.assertIn("Please try again later", failed.exception.message)

    def test_a_failed_check_never_blocks(self):
        for problem in (dict(side_effect=requests.ConnectionError), dict(return_value=Mock(json=lambda: []))):
            provider._quota.clear()
            with patch.object(provider.requests, "get", **problem):
                serp_search({"engine": "google_maps"})
        self.assertEqual(self.search.call_count, 2)


if __name__ == "__main__":
    unittest.main()
