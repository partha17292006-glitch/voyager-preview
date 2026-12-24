"""True sentences that compare the finished plans. Code writes them, the AI only picks which ones matter."""
from agents.budget import minor
from agents.routes import city, distance

from trip_agent.form import rupees
from trip_agent.search import FACILITY_WORDS, has_facilities

NAMES_SHOWN = 4
SMALL_COST = 0.01  # a gap under 1% is smaller than the estimates in the totals
# Smaller gaps than these are left out: minutes, km, points and counts.
SMALLEST_GAP = {"rating": 0.1, "visits": 1, "time_there": 360, "flying_time": 30, "stops": 1, "centre": 1}
FACILITY_NAMES = {"wifi": "Wi-Fi", "pets": "pets allowed", "kids": "child-friendly", "accessible": "accessible rooms"}


def spoken(parts):
    return " and ".join(filter(None, [", ".join(parts[:-1]), parts[-1]]))


def named(titles):
    """At most four names, then how many more."""
    more = len(titles) - NAMES_SHOWN
    return spoken(titles) if more <= 0 else f"{', '.join(titles[:NAMES_SHOWN])} and {more} more"


def hours(minutes):
    return f"{minutes // 60} h {minutes % 60:02d} min"


def days(minutes):
    return f"{minutes // 1440} days {minutes % 1440 // 60} hours"


def measures(plans, trip):
    """(kind, value per plan, lower is better, better words, worse words, how to show a value)."""
    centre = city(trip.destination)

    def each(value):
        return {letter: value(built) for letter, built in plans.items()}

    def flying(built):
        both = (built.out.duration_minutes, built.back.duration_minutes)
        return None if None in both else sum(both)

    def there(built):
        stay = built.back.departure.replace(tzinfo=None) - built.out.arrival.replace(tzinfo=None)
        return int(stay.total_seconds() // 60)

    def from_centre(built):
        return round(distance(centre, built.stay.coordinates), 1) if centre and built.stay.coordinates else None

    return [
        ("rating", each(lambda b: b.stay.rating), False, "Its hotel is rated higher", "Its hotel is rated lower",
         "{:.1f}".format),
        ("visits", each(lambda b: len(visited(b))), False, "It has more visits", "It has fewer visits", str),
        ("time_there", each(there), False, "It gives you more time there", "It gives you less time there", days),
        ("flying_time", each(flying), True, "Its flights take less time both ways",
         "Its flights take more time both ways", hours),
        ("stops", each(lambda b: b.out.stops + b.back.stops), True, "Its flights have fewer stops",
         "Its flights have more stops", lambda n: str(n) if n else "none"),
        ("centre", each(from_centre), True, "Its hotel is closer to the centre", "Its hotel is farther from the centre",
         "{:.1f} km".format),
    ]


def visited(built):
    return [built.plan.places[visit.activity_id] for day in built.plan.days for visit in day.visits]


def _add_measures(found, plans, trip):
    for kind, values, low, better, worse, show in measures(plans, trip):
        for letter, mine in values.items():
            others = {p: v for p, v in values.items() if p != letter and None not in (mine, v)
                      and round(abs(v - mine), 6) >= SMALLEST_GAP[kind]}
            for side, words, wins in (("better", better, True), ("worse", worse, False)):
                against = [f"{show(v)} for plan {p}" for p, v in others.items() if ((mine < v) == low) == wins]
                if against:
                    found[letter][side][kind] = f"{words}: {show(mine)}, against {spoken(against)}."


def _add_cost(found, plans):
    for letter, built in plans.items():
        mine = built.plan.high_minor
        gaps = {p: other.plan.high_minor - mine for p, other in plans.items() if p != letter
                and abs(other.plan.high_minor - mine) >= SMALL_COST * mine}
        for side, word, sign in (("better", "less", 1), ("worse", "more", -1)):
            if not (near := {p: gap for p, gap in gaps.items() if gap * sign > 0}):
                continue
            text = f"It costs {spoken([f'{rupees(abs(gap))} {word} than plan {p}' for p, gap in near.items()])}."
            untaxed = [p for p in sorted([letter, *near]) if not plans[p].stay.tax_inclusive]
            if untaxed and len(untaxed) <= len(near):  # the prices compared are not alike
                text += f" Hotel taxes are not included yet for plan {spoken(untaxed)}."
            found[letter][side]["cost"] = text


def _add_sets(found, plans, kind, items, only, missing):
    for letter, mine in items.items():
        elsewhere = list(dict.fromkeys(name for p, names in items.items() if p != letter for name in names))
        if own := [name for name in mine if name not in elsewhere]:
            found[letter]["better"][kind] = only.format(named(own))
        if lost := [name for name in elsewhere if name not in mine]:
            found[letter]["worse"][kind] = missing.format(named(lost))


def facts(plans, trip):
    """{letter: {"better": {kind: sentence}, "worse": {kind: sentence}}} for {letter: Built}."""
    found = {letter: {"better": {}, "worse": {}} for letter in plans}
    if len(plans) < 2:
        return found
    _add_cost(found, plans)
    _add_measures(found, plans, trip)
    _add_sets(found, plans, "places", {p: visited(b) for p, b in plans.items()},
              "Only this plan visits {}.", "It does not visit {}.")
    _add_sets(found, plans, "facilities", {p: [FACILITY_NAMES.get(name, name.replace("_", " "))
                                               for name in FACILITY_WORDS if has_facilities(b.stay, [name])]
                                           for p, b in plans.items()},
              "Only its hotel lists: {}.", "Its hotel does not list: {}.")
    return found


def chosen(kinds, sentences, most=3, default=2):
    """The sentences the AI picked, or the first few when it picked none that exist."""
    return [sentences[k] for k in dict.fromkeys(kinds) if k in sentences][:most] or list(sentences.values())[:default]


def reasons(better, worse):
    """The first plan's sentences as one text, with its biggest drawback last."""
    drawback = worse[:1]
    if better and drawback:
        drawback = ["But " + drawback[0][0].lower() + drawback[0][1:]]
    return " ".join([*better, *drawback])


def extra_used(built):
    """What the plan takes from the traveler's flexibility, or None."""
    used = [f"{rupees(c.over_amount_minor)} of your extra on the {c.name} budget"
            for c in built.checks if c.over_amount_minor]
    return f"It uses {spoken(used)}." if used else None


def wish_sentence(letter, met, wanted):
    """`met` is the number of wishes met for each plan, `wanted` how many there are."""
    if not wanted:
        return ""
    mine, others = met[letter], {p: n for p, n in met.items() if p != letter and n != met[letter]}
    if wanted == 1 and not mine:
        return "We could not confirm your wish for this plan."
    if wanted == 1:
        return "It meets your wish." + (f" We could not confirm it for plan {spoken(list(others))}." if others else "")
    against = f", against {spoken([f'{n} for plan {p}' for p, n in others.items()])}" if others else ""
    return f"It meets {mine} of your {wanted} wishes{against}."
