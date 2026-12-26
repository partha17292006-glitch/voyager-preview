"""Dates and order, worked out in one place. Nothing here reads or writes the database."""
from datetime import timedelta


def ordered(items, day):
    """[(id, item)] of one day, or of the ideas, in the order shown."""
    return sorted(((key, item) for key, item in items.items() if item.day == day),
                  key=lambda pair: (pair[1].position, pair[0]))


def arrange(items, key, day, before=None):
    """Put one item in a day, before another or last. Returns the ids whose stored row changed."""
    others = [other for other, _ in ordered(items, day) if other != key]
    others.insert(others.index(before) if before in others else len(others), key)
    changed = {key}
    items[key].day = day
    for position, other in enumerate(others):
        if items[other].position != position:
            items[other].position = position
            changed.add(other)
    return changed


def by_time(items, key, day):
    """The item a new one should come before: the first one that starts later. None puts it last."""
    start = items[key].start
    return start and next((other for other, item in ordered(items, day)
                           if other != key and item.start and item.start > start), None)


def new_dates(trip, items, dates, shift):
    """What changing the dates does. Returns (the items that change, a summary of names for the person).

    A booked item always keeps its own date. Anything else that no longer fits becomes an idea.
    """
    move = dates.start - trip.start if shift else timedelta(0)
    changed, moved, to_ideas, outside = {}, [], [], []
    for key, item in items.items():
        if item.day is None:
            continue
        last = item.end_day or item.day
        if item.status == "booked":
            if item.day < dates.start or last > dates.end:
                outside.append(item.title)
            continue
        if item.day + move < dates.start or last + move > dates.end:
            to_ideas.append(item.title)
            changed[key] = item.model_copy(update={"day": None, "end_day": None})
        elif move:
            moved.append(item.title)
            changed[key] = item.model_copy(update={"day": item.day + move,
                                                   "end_day": item.end_day and item.end_day + move})
    return changed, dict(moved=moved, to_ideas=to_ideas, outside=outside)
