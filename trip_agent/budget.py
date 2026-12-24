"""Budget limits, removal of options that can never fit, and the reasons when nothing fits."""
from math import inf

from agents.budget import minor
from agents.routes import car_cost

from trip_agent.form import amount_minor, budget_lines, limit_minor, minimum_spend_minor, rupees


FACILITY_NAMES = {"wifi": "Wi-Fi", "air_conditioning": "air conditioning", "airport_shuttle": "airport shuttle",
                  "pets": "pets allowed", "kids": "child-friendly rooms", "accessible": "accessible rooms"}
CABIN_NAMES = {"economy": "economy", "premium_economy": "premium economy", "business": "business", "first": "first"}


def fixed_minor(form, trip, legs):
    """The least the itinerary of any plan can cost. daily_spend already covers the airport cars."""
    least = minimum_spend_minor(form)
    if form.daily_spend:
        return least
    return least + minor(car_cost(trip, sum(leg.km for leg in legs)))


def limits(form):
    return {line.name: line.limit_minor for line in budget_lines(form)}


def cheapest(options):
    return min((minor(o.price) for o in options), default=None)


def priced(options, what, removed):
    found = [o for o in options if o.price is not None]
    if missing := len(options) - len(found):
        removed.append(f"Left out {what} with no price: {missing}.")
    return found


def within(options, fits, what, removed):
    found = [o for o in options if fits(minor(o.price))]
    if over := len(options) - len(found):
        removed.append(f"Left out {what} that cannot fit your budget: {over}.")
    return found


def either(words):
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


def every(words):
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def no_flights(form, start, end, day, window, found):
    """Why one direction has no priced flight, naming only what the traveler asked for."""
    cabin = f" in {CABIN_NAMES[form.cabin]} class" if form.cabin else ""
    asked = [f"from {start} to {end} on {day.day} {day:%b}{cabin}"]
    if form.nonstop:
        asked.append("nonstop only")
    if window:
        asked.append("leaving at night" if window == "night" else f"leaving in the {window}")
    asked = ", ".join(asked)
    change = either([word for word, filled in (("cabin", form.cabin), ("time", window)) if filled]
                    + ["airport", "date"])
    stops = ", or allow stops" if form.nonstop else ""
    what = f"Flights were found {asked}, but none had a price." if found else f"No flights found {asked}."
    return f"{what} Try another {change}{stops}."


def no_hotels(form, city, found):
    kind = f"{form.hotel_type or 'hotel'}s"
    facilities = [FACILITY_NAMES.get(name, name) for name in form.facilities]
    asked = f"in {city}" + (f" with {every(facilities)}" if facilities else "") + " for your dates"
    change = either((["hotel type"] if form.hotel_type else []) + ["date", "destination"])
    fewer = ", or tick fewer facilities" if facilities else ""
    what = (f"{kind.capitalize()} were found {asked}, but none had a price." if found
            else f"No {kind} found {asked}.")
    return f"{what} Try another {change}{fewer}."


def nothing_priced(form, trip, outbound, returning, hotels):
    """The sentences for outbound, return and hotel, used where no price was found."""
    start = f"{trip.origin} ({trip.departure_airport})"
    end = f"{trip.destination} ({trip.arrival_airport})"
    return (no_flights(form, start, end, form.leave, form.leave_window, bool(outbound)),
            no_flights(form, end, start, form.back, form.back_window, bool(returning)),
            no_hotels(form, trip.destination, bool(hotels)))


def find_blockers(limit, out, back, stay, fixed, not_counted, missing):
    """out, back and stay are lowest prices in paise, or None. missing holds the sentence for each None."""
    found = [sentence for price, sentence in zip((out, back, stay), missing) if price is None]

    def over(box, cost, sentence):
        if box in limit and cost > limit[box]:
            found.append(sentence.format(limit=rupees(limit[box]), cost=rupees(cost)) + f" Raise the {box} budget.")

    if out is not None and back is not None:
        over("flights", out + back, "No pair of flights within {limit}. The cheapest found is {cost} for both ways.")
    if stay is not None:
        over("hotel", stay, "No hotel within {limit}. The cheapest found is {cost}.")
    over("itinerary", fixed, "No itinerary within {limit}. The lowest cost found is {cost}.")
    if None not in (out, back, stay):
        over("total", out + back + stay + fixed,
             "No trip within {limit} in total. The lowest cost found is {cost}" + not_counted + ".")
    return found


def keep_possible(form, trip, outbound, returning, hotels, fixed):
    """Drop only options that are over a limit even beside the cheapest partners."""
    removed, limit = [], limits(form)
    missing = nothing_priced(form, trip, outbound, returning, hotels)
    outbound = priced(outbound, "outbound flights", removed)
    returning = priced(returning, "return flights", removed)
    hotels = priced(hotels, "hotels", removed)
    out, back, stay = cheapest(outbound), cheapest(returning), cheapest(hotels)
    not_counted = "" if form.daily_spend else ", before tickets and sightseeing cars"
    blockers = find_blockers(limit, out, back, stay, fixed, not_counted, missing)
    flights_limit, hotel_limit, total_limit = (limit.get(k, inf) for k in ("flights", "hotel", "total"))

    def flight_fits(partner):
        other = partner or 0
        return lambda cost: cost + other <= flights_limit and cost + other + (stay or 0) + fixed <= total_limit

    return (within(outbound, flight_fits(back), "outbound flights", removed),
            within(returning, flight_fits(out), "return flights", removed),
            within(hotels, lambda cost: cost <= hotel_limit and (out or 0) + (back or 0) + cost + fixed <= total_limit,
                   "hotels", removed),
            removed, blockers)
