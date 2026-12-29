"""Turn-local web research. Only provider results can become links or page reads."""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from urllib.parse import urlsplit

from core import tracing
from core.capacity import setting
from providers.place_media import https
from providers.provider import ProviderError
from providers.tavily import _tavily_search, extract_page


def enabled():
    return bool(os.getenv("TAVILY_API_KEY")) and os.getenv("VOYAGER_PLACE_WEB_SEARCH", "1") != "0"


@dataclass(frozen=True)
class Guide:
    host: str
    url: str
    title: str
    snippet: str

    @property
    def body(self):
        return self.title + " | " + self.snippet


def guide(row):
    url = https(row["url"])
    if not url:
        return None
    host = urlsplit(url).hostname.removeprefix("www.").rstrip(".")
    if (
        "." not in host
        or host.endswith((".local", ".localhost", ".internal"))
        or host.replace(".", "").isdigit()
        or ":" in host
    ):
        return None
    if row["title"] or row["snippet"]:
        return Guide(host, url, row["title"][:160], row["snippet"])


def lookup(action, value):
    if action == "read":
        return extract_page(value)
    return [g for row in _tavily_search(value, 4, discovery=True) if (g := guide(row))]


def public_query(value):
    return (
        0 < len(value) <= 320
        and not tracing.SECRET.search(value)
        and not re.search(r"(?:\d[\s().+-]*){9}|[-+]?\d{1,3}\.\d{4,}\s*,\s*[-+]?\d{1,3}\.\d+", value)
    )


class Research:
    def __init__(self):
        self.left = setting("ASSISTANT_WEB_LIMIT", 3)
        self.pages = {}
        self.cache = {}
        self.failed = False
        self.used = False

    def run(self, args):
        self.used = True
        with tracing.step(None, "Web search", kind="tool") as trace:
            report = self.batch(args)
            trace.update(options=len(report.get("sources", {})), remaining=self.left)
            if report.get("errors"):
                trace["status"] = "partial" if report.get("sources") else "failed"
            return report

    def batch(self, args):
        if not enabled():
            return {"errors": ["Web search unavailable."]}
        if not isinstance(args, dict) or set(args) - {"queries", "read"}:
            return {"errors": ["Use queries or read arrays."]}
        jobs = {}
        errors = []
        for action in ("queries", "read"):
            items = args.get(action, [])
            if not isinstance(items, list) or len(items) > 3 or not all(isinstance(v, str) for v in items):
                return {"errors": ["Use up to three strings per array."]}
            for item in items:
                value = " ".join(item.split())
                if action == "queries" and not public_query(value):
                    errors.append("Use a short public query without personal details or URLs.")
                    continue
                if action == "read" and value not in self.pages:
                    errors.append("Read only a source ID already returned this turn.")
                    continue
                jobs.setdefault((action, value.casefold()), value)
        if not jobs:
            return {"errors": errors or ["Supply queries or source IDs to read."]}

        # Reserve before submitting so the model's order determines priority.
        pending = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            for key, value in jobs.items():
                if key in self.cache:
                    tracing.event(None, "Reused web result", "reused", kind="cache")
                elif self.left:
                    self.left -= 1
                    target = self.pages[value].url if key[0] == "read" else value
                    pending[key] = pool.submit(copy_context().run, lookup, key[0], target)
                else:
                    errors.append("Web request limit reached. Use available evidence.")
        sources, matches = {}, []
        by_url = {page.url: ref for ref, page in self.pages.items()}
        for key, value in jobs.items():
            if key in pending:
                try:
                    self.cache[key] = pending[key].result()
                except (ProviderError, TimeoutError, ValueError):
                    self.cache[key] = None
            if key not in self.cache:
                continue
            result = self.cache[key]
            if result is None:
                self.failed = True  # only the provider; a rejected request is for the model to fix
                errors.append("Web lookup unavailable. Retain other results.")
                continue
            if key[0] == "read":
                sources[value] = {"site": self.pages[value].host, "text": result}
                continue
            refs = []
            for page in result:
                ref = by_url.setdefault(page.url, f"w{len(by_url)+1}")
                self.pages.setdefault(ref, page)
                if ref not in refs:
                    refs.append(ref)
                sources.setdefault(ref, dict(site=page.host, title=page.title[:100], text=page.snippet[:350]))
            matches.append(dict(query=value, refs=refs))
        return dict(matches=matches, sources=sources, remaining=self.left, errors=list(dict.fromkeys(errors)))

    def cited(self, reply):
        """Text of the pages this reply cites, including any page read this turn."""
        return " ".join(
            self.pages[ref].body + " " + (self.cache.get(("read", ref)) or "")
            for ref in re.findall(r"\[(w\d+)\]", reply)
            if ref in self.pages
        )

    def citations(self, reply):
        """Only link public URLs resolved from this turn. Never trust model-supplied links."""
        links, numbers = {}, {}

        def resolve(match):
            ref = match[1]
            if ref not in self.pages:
                return ""
            page = self.pages[ref]
            number = numbers.setdefault(ref, len(numbers) + 1)
            links[f"[{number}] {page.host}"] = page.url
            return f"[{number}]"

        reply = re.sub(r"\[(w\d+)\]", resolve, reply)
        if self.used:
            reply = re.sub(r"https?://[^\s)]+", "", reply, flags=re.I)
        if not links:
            for index, page in enumerate(list(self.pages.values())[:4], 1):
                links[f"[{index}] {page.host}"] = page.url
        return reply, links
