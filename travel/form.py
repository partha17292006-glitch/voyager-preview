"""Check what the field types cannot. No searches."""
from agents.routes import distance

from travel.limits import MAX_DAYS_AHEAD, MAX_PEOPLE, SKIP_CAB_KM


def form_errors(form, today) -> dict[str, str]:
    errors = {}
    if form.date < today:
        errors["date"] = "The travel date has already passed. Choose today or a later date."
    elif (form.date - today).days > MAX_DAYS_AHEAD:
        errors["date"] = f"We can only search up to {MAX_DAYS_AHEAD} days ahead. Choose an earlier date."
    if form.people > MAX_PEOPLE:
        errors["child_ages"] = f"We can plan for up to {MAX_PEOPLE} people, adults and children together."
    if distance((form.start.lat, form.start.lon), (form.end.lat, form.end.lon)) < SKIP_CAB_KM:
        errors["end"] = "The start and the destination are less than 1 km apart. Choose a different destination."
    if form.arrive_by and form.arrive_by.date() < form.date:
        errors["arrive_by"] = "The arrival time is before the travel date. Choose a later arrival or an earlier date."
    return errors
