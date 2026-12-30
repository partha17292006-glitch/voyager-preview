"""Resolve only the supervisor's selected places, without a second model or web search."""

import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from unicodedata import category, normalize

from pydantic import ValidationError

from assistant import discovery
from assistant.catalog import MARKER, named_ref
from core import tracing
from providers.provider import ProviderError
from trips.models import Photo
from trips.places import landmark_photos


# An explicit annotation in the model response, never a parser for traveler messages.
PICK = re.compile(MARKER % r"w\d+", re.MULTILINE)
ALIAS = re.compile(r"\s*[(（][^()（）]*[)）]$")  # "Hawa Mahal (Palace of Winds)": maps know the main name
LIMIT = 12


def words(text):
    text = normalize("NFC", text).casefold()
    return " ".join("".join(c if c.isalnum() or category(c).startswith("M") else " " for c in text).split())


def mentions(text, name):
    return bool(words(name)) and f" {words(name)} " in f" {words(text)} "


def parallel(fn, values):
    """An unavailable geocoder must not erase the answer or its other verified cards."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {v: pool.submit(copy_context().run, fn, v) for v in values}
        for key, future in futures.items():
            try:
                yield key, future.result()
            except (ProviderError, TimeoutError, ValueError, TypeError, KeyError):
                yield key, None


class Enrichment:
    def __init__(self, research, user_text, catalog=None):
        self.research = research
        self.catalog = catalog
        self.user_text = user_text
        self.points = {}

    def held(self, value):
        """The place already found that a selection points at with r1.2 instead of a web source."""
        ref = named_ref(value)
        try:
            option = self.catalog.option(ref) if self.catalog and ref else None
        except KeyError:
            return None
        return option if getattr(option, "kind", None) == "activity" else None

    def select(self, value):
        parts = [" ".join(part.strip("[] ").split()) for part in value.strip().strip("[]").split("|")]
        if len(parts) not in (2, 3):
            return None
        name, area = ALIAS.sub("", parts[0]) or parts[0], parts[1]
        if any(not words(p) or len(p) > 150 or tracing.SECRET.search(p) for p in (name, area)):
            return None
        if len(parts) == 2:
            # Explicit stops can be scheduled without web research.
            if mentions(self.user_text, name) and mentions(self.user_text, area):
                return name, area, None
            return None
        ref = parts[2]
        pages = self.research.pages
        if ref not in pages:
            return None
        regions = [part.strip() for part in area.split(",")]
        for source in (ref, *(other for other in pages if other != ref)):  # it may cite the page next to the right one
            body = pages[source].body + " " + (self.research.cache.get(("read", source)) or "")
            if mentions(body, name) and all(mentions(body, p) or mentions(self.user_text, p) for p in regions):
                return name, ", ".join(regions), pages[source].url
        return None

    def resolve(self, selections):
        """Preserve model order and enforce the same unique-place limit across the turn."""
        with tracing.step(None, "Enrich places", kind="tool", requested=len(selections)) as trace:
            picks, missed = {}, []
            for value in selections:
                if option := self.held(value):
                    self.points[option.id, ""] = option
                    picks[option.id, ""] = option.title, "", option.guide_urls
                    continue
                pick = self.select(value)
                if not pick:
                    missed.append(" ".join(value.strip().strip("[]").split("|")[0].strip("[] ").split()))
                    continue
                name, area, url = pick
                key = words(name), words(area)
                if (
                    key not in self.points
                    and key not in picks
                    and len(set(self.points) | set(picks)) >= LIMIT
                ):
                    missed.append(name)
                    continue
                _, _, links = picks.setdefault(key, (name, area, []))
                if url and url not in links and len(links) < 6:
                    links.append(url)

            def locate(key):
                name, area, _ = picks[key]
                return discovery.named_landmark(area, name)

            fresh = [k for k in picks if k not in self.points]
            self.points.update(parallel(locate, fresh))
            if lost := {k: picks[k][:2] for k in fresh if not self.points[k]}:
                try:
                    placed = discovery.articles(list(lost.values()))
                    self.points.update({k: placed.get(pick) for k, pick in lost.items()})
                except (ProviderError, TimeoutError, ValidationError, TypeError, KeyError, ValueError):
                    tracing.event(None, "Optional place articles unavailable", "skipped")
            found = [self.points[k] for k in fresh if self.points[k]]
            if found:
                try:
                    for point, photo in zip(found, landmark_photos(found)):
                        if photo:
                            point.photo = Photo.model_validate(photo).model_dump()
                except (ProviderError, TimeoutError, ValidationError, TypeError, KeyError, ValueError):
                    tracing.event(None, "Optional place photos unavailable", "skipped")
            results = {}
            for key, (name, _, links) in picks.items():
                point = self.points[key]
                if point:
                    results.setdefault(point.id, point.model_copy(update={"guide_urls": links}))
                else:
                    missed.append(name)
            trace.update(options=len(results), unmatched=len(missed))
            if missed:
                trace["status"] = "partial" if results else "skipped"
            return list(results.values()), missed

    def from_reply(self, reply):
        picks = []

        def unpack(match):
            lead, name, area, ref, bold = match.groups()
            # A bare list entry may include a heading before its annotated name.
            # Keep the heading in the reply, never in the provider query.
            page = self.research.pages.get(ref)
            label = name
            if page and not mentions(page.body, name):
                label = re.split(r"\s+[–—-]\s+|:\s+", name)[-1]
            picks.append(f"{label} | {area} | {ref}")
            line = match.string[match.string.rfind("\n", 0, match.start()) + 1 : match.start()]
            shown = f"[{ref}]" if mentions(line, name) else f"{name.strip()} [{ref}]"  # already named there
            return f"{lead.strip('[')}{shown}{bold or ''}"  # bullets and bold stay as written

        reply = PICK.sub(unpack, reply)
        options, missed = self.resolve(picks) if picks else ([], [])
        return reply, options, missed
