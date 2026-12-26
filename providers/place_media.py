"""Normalize only media attached to this provider result. No lookups by title."""
from urllib.parse import urlencode, urlsplit

from providers.provider import objects, text
from schemas.planner import PlaceMedia, PlacePhoto

# Keep this list in sync with web/assets/place-media.js.
PHOTO_HOSTS = ("googleusercontent.com", "gstatic.com", "bstatic.com")


def https(value, *, photo=False):
    url = text(value)
    if photo and url.startswith("//"):
        url = "https:" + url
    if not url or len(url) > 2048 or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme != "https" or not host or parsed.username is not None or parsed.port not in (None, 443):
            return None
    except ValueError:
        return None
    if photo and not any(host == root or host.endswith("." + root) for root in PHOTO_HOSTS):
        return None
    return url


def place_media(row, name, location, *, hotel=False):
    query = {"api": 1, "query": f"{name} {location}"}
    if place_id := text(row.get("place_id")):
        query["query_place_id"] = place_id
    photos, seen = [], set()
    # Google Hotels keeps property photos in images[]. A top-level image
    # may be a logo. Maps sights can supply a single top-level thumbnail.
    entries = objects(row.get("images"))
    for entry in entries if hotel else [row, *entries]:
        original = https(entry.get("original_image"), photo=True)
        thumb = https(entry.get("thumbnail"), photo=True)
        if not hotel and not thumb:
            thumb = https(entry.get("image"), photo=True)
        thumb = thumb or original
        if not thumb or thumb in seen or original in seen:
            continue
        photos.append(PlacePhoto(thumbnail=thumb, original=original if original != thumb else None))
        seen.add(thumb)
        if original:
            seen.add(original)
        if len(photos) == 5:
            break
    return PlaceMedia(
        photos=photos, website_url=https(row.get("website")), source_url=https(row.get("link")),
        maps_url="https://www.google.com/maps/search/?" + urlencode(query),
    )
