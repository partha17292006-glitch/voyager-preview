"""The route planner has one name. The page's own heading is the reference."""
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VOID = {"meta", "link", "img", "input", "br", "source"}


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class Page(HTMLParser):
    """The heading, the title and the words of everything that opens /travel."""
    def __init__(self, path):
        super().__init__()
        self.open, self.h1, self.title, self.entries = [], "", "", []
        self.feed(read(path))

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        opens = ("a" == tag and dict(attrs).get("href") == "/travel") or any(
            "/travel" == action for _, action in self.open) and tag == "button"
        if opens:
            self.entries.append("")
        action = dict(attrs).get("action") if tag == "form" else "entry" if opens else None
        self.open.append((tag, action))

    def handle_endtag(self, tag):
        while self.open and self.open.pop()[0] != tag:
            pass

    def handle_data(self, data):
        tags = [tag for tag, _ in self.open]
        if "h1" in tags:
            self.h1 += data
        if "title" in tags:
            self.title += data
        if any(action == "entry" for _, action in self.open):
            self.entries[-1] += data


class Names(unittest.TestCase):
    def test_every_place_uses_the_heading(self):
        page = Page("web/travel.html")
        name = page.h1.strip()
        self.assertTrue(name)
        self.assertEqual(page.title, f"{name} · Voyager")
        entries = [entry.strip() for entry in Page("web/index.html").entries]
        self.assertEqual(len(entries), 1, "one card, and no copy in the menu")
        self.assertEqual(set(entries), {name})
        self.assertEqual(read("docs/TRAVEL_OPTIONS.md").splitlines()[0], f"# {name}")
        self.assertIn(f"{name}, all invented:", read("evaluation/plan_site.py"))
        self.assertIn(name.lower(), read("web/assets/travel.js").lower())
        for path in ("web/travel.html", "web/index.html", "web/assets/travel.js", "web/assets/travel.css",
                     "docs/TRAVEL_OPTIONS.md", "evaluation/plan_site.py"):
            self.assertNotIn("travel options", read(path).lower().replace("web/assets/travel", ""), path)


if __name__ == "__main__":
    unittest.main()
