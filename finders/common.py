"""Checks shared by the finder forms. No searches."""
from travel.limits import MAX_DAYS_AHEAD, MAX_PEOPLE


def day_error(day, today):
    if day < today:
        return "This date has already passed. Choose today or a later date."
    if (day - today).days > MAX_DAYS_AHEAD:
        return f"We can only search up to {MAX_DAYS_AHEAD} days ahead. Choose an earlier date."
    return None


def people_error(adults, child_ages):
    if adults + len(child_ages) > MAX_PEOPLE:
        return f"We can search for up to {MAX_PEOPLE} people, adults and children together."
    return None


def search_name(place):
    """The confirmed place, kept inside India."""
    return place.label if place.label.casefold().endswith("india") else place.label + ", India"


def step(emit, node, title, status, **data):
    emit(dict(type="step", node=node, title=title, status=status, kind=node, parent=None, data=data))
