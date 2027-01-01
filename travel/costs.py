"""What a cab ride and a train journey cost. Money is whole rupees."""
import math
import re

from travel import limits

NO_BOOKING = ("NOT_AVAILABLE", "REGRET")


def cab_cost(km, people):
    """(low, high) for the whole group. Tolls and parking are extra."""
    small = (limits.CAB_SMALL_RATE, limits.CAB_MINIMUM)
    big = (limits.CAB_BIG_RATE, limits.CAB_MINIMUM)
    if people <= limits.CAB_SMALL_SEATS:
        cars = [small]
    elif people <= limits.CAB_BIG_SEATS:
        cars = [big]
    else:
        cars = [small, big]
    billed = max(km, limits.LONG_CAB_BILLED_KM) if km > limits.LONG_CAB_KM else km
    # round() first, so float noise does not add a rupee
    return tuple(sum(math.ceil(round(max(minimum[end], (km, billed)[end] * rate[end]), 6))
                     for rate, minimum in cars) for end in (0, 1))


def berths(form):
    """People who pay a train fare and need a berth."""
    return form.adults + sum(age >= limits.FULL_FARE_AGE for age in form.child_ages)


def seat_count(text):
    found = re.search(r"AVAILABLE\D*(\d+)", text)
    return int(found[1]) if found else None


def _seats(option, needed):
    if option.status == "AVAILABLE":
        count = seat_count(option.text)
        return "few" if count is not None and count < needed else "yes"
    return {"RAC": "yes", "WAITLIST": "waiting", "UNCHECKED": "unchecked"}.get(option.status, "unknown")


def cancelled(service):
    return any(option.status == "TRAIN_CANCELLED" for option in service.classes)


def with_estimates(service, fares):
    """The train with its missing fares filled from a fare table, {class: fare}."""
    return service.model_copy(update={"classes": [
        option.model_copy(update={"fare": fares[option.code], "estimated": True})
        if option.fare is None and option.code in fares else option for option in service.classes]})


def train_choice(service, form):
    """(class, low, high, seats) for the class to show, or None when nothing is left."""
    if cancelled(service):
        return None
    needed = berths(form)
    usable = [(option, _seats(option, needed)) for option in service.classes
              # a train nobody asked about may still have the class
              if option.status not in NO_BOOKING and (option.status == "UNCHECKED"
                                                      or form.train_class in (None, option.code))]
    if not usable:
        return None
    option, seats = min(usable, key=lambda pair: (
        pair[1] != "yes", pair[0].fare is None, pair[0].fare or 0))
    total = None if option.fare is None else option.fare * needed
    return option, total, total, seats
