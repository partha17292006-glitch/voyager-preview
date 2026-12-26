"""The practice page says its data is simulated. The real page says nothing about it."""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from evaluation.plan_fixtures import PLACES, Script, simulated
from evaluation.plan_site import add_banner
from main import create_app


class Site(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "RENDER": "", "RENDER_EXTERNAL_URL": "", "VOYAGER_HTTPS": "",
            "VOYAGER_PROVIDER": "openai"}))
        self.enterContext(simulated())

    def page(self, practice):
        app = create_app(model=Script(), database=":memory:", accounts=False, engine="legacy")
        if practice:
            add_banner(app)
        with TestClient(app) as client:
            response = client.get("/plan")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(int(response.headers["content-length"]), len(response.content))
        return response

    def test_practice_page_has_the_banner(self):
        response = self.page(practice=True)
        for part in ("practice page", "simulated", "from Delhi to", "DXB", *PLACES):
            self.assertIn(part, response.text)
        self.assertEqual(response.text.count('<p class="notice warning">This is a practice page.'), 1)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("default-src 'self'", response.headers["content-security-policy"])
        self.assertNotIn("style=", response.text)

    def test_real_page_says_nothing_about_simulation(self):
        text = self.page(practice=False).text.casefold()
        for word in ("simulated", "simulation", "practice"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
