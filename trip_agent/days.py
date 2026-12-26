"""Turn day drafts into real, timed and priced days, and re-check them. No AI, no network.

Times are minutes after midnight and money is integer paise, named _minor.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from agents.budget import minor
from agents.routes import car_cost
from agents.schedule import WEEK, clock, minutes, windows
from schemas.planner import ActivityOption, DayPlan, Visit

from trip_agent.models import DayStop, Hours, TripDay

USUAL = Hours()
DAY = 24 * 60
LATEST_END = DAY + 5 * 60  # the next day begins
NIGHT_SLEEP = 8 * 60  # after a night past midnight, when the traveler gives no time for the morning
LATEST_UNKNOWN = 22 * 60  # a place with no listed hours is never planned later than this
AFTERNOON_FROM, EVENING_FROM = 12 * 60, 17 * 60
LANDING_MINUTES, BAG_DROP_MINUTES, AIRPORT_MINUTES = 60, 30, 120
UNKNOWN_TRANSFER_MINUTES, UNKNOWN_LEG_MINUTES = 60, 20
ASSUMED_VISIT_KM = 12  # the same as trip_agent.build.ASSUMED_VISIT_KM
CHECK_IN, CHECK_OUT = 15 * 60, 11 * 60  # when the hotel lists none
MEAL_MINUTES, MEAL_REACH_MINUTES, DAY_TRIP_MINUTES = 60, 30, 60
ROUND_TO = 5  # stops start at a time people would write down
CODE_VISITS = {"relaxed": 1, "balanced": 2, "packed": 4}  # a day, only for days written by code

FREE = {"free", "free entry", "free admission"}
TICKET_LOW, TICKET_HIGH = 20_000, 50_000  # per person, as agents.budget.ledger
MEALS_LOW, MEALS_HIGH = 50_000, 90_000  # per person per day, as agents.budget.ledger
MEAL_COVERED = 30_000  # one rule: each meal is covered up to a third of the ₹900 a day, per person
LUNCH, DINNER, NIGHT = 1, 4, 5  # order of the parts of a day
PARTS = {"morning": 0, "afternoon": 2, "evening": 3, "night": NIGHT}


@dataclass
class Arranged:
    days: list[TripDay]
    left_out: list[ActivityOption]
    notes: list[str]


def read_hours(times) -> Hours:
    """The usual hours, changed only where the traveler's words ask for it. A time that makes no sense is ignored."""
    if not times:
        return USUAL

    def at(name):
        value = minutes(getattr(times, name) or "")
        return value + DAY if value is not None and value < LATEST_END - DAY and name != "leave_from" else value

    def meal(name, usual):
        if getattr(times, f"no_{name}"):
            return None
        first, last = at(f"{name}_from"), at(f"{name}_by")
        if first is None and last is None:
            return usual
        if first is None:
            first = min(usual[0], last - MEAL_MINUTES)
        if last is None or last < first:
            last = max(usual[1], first + 90)
        return first, last

    lunch, dinner = meal("lunch", USUAL.lunch), meal("dinner", USUAL.dinner)
    leave, back = minutes(times.leave_from or ""), minutes(times.back_by or "")
    if back is None:  # late enough for the dinner they want
        end = max(USUAL.end, dinner[0] + MEAL_MINUTES + 2 * MEAL_REACH_MINUTES) if dinner else USUAL.end
    else:
        end = back + DAY if back <= (USUAL.start if leave is None else leave) else back
    end = min(end, LATEST_END)
    start = max(USUAL.start, end - DAY + NIGHT_SLEEP) if leave is None else leave
    return Hours(start=start, floor=leave or 0, end=end, lunch=lunch, dinner=dinner)


def show(value):
    """A time of day, also for minutes after midnight. 24:00 stays the end of a day."""
    return clock(value - DAY if value > DAY else value)


def span(stop):
    """(begin, finish) of a finished stop in minutes, or None when its times are not real."""
    begin, finish = minutes(stop.start), DAY if stop.end == "24:00" else minutes(stop.end)
    if begin is None or finish is None:
        return None
    if stop.next_day:
        begin, finish = begin + DAY, finish + DAY
    elif finish <= begin:
        finish += DAY
    return (begin, finish) if begin < finish <= begin + 600 else None


def hours_note(hours) -> str | None:
    """Tell the traveler how their words changed the days, so that a wrong reading is easy to see."""
    said = []
    if hours.floor:
        said.append(f"out from {clock(hours.start)}")
    if hours.end != USUAL.end:
        said.append(f"back at the hotel by {show(hours.end)}")
    for name in ("lunch", "dinner"):
        window = getattr(hours, name)
        if window != getattr(USUAL, name):
            said.append(f"{name} from {show(window[0])}" if window else f"no {name}")
    return f"From your words we planned your days like this: {', '.join(said)}." if said else None


def openings(raw) -> tuple[list | None, str | None]:
    """(intervals, note). None is unknown and [] is closed. Closing after midnight is above 1440."""
    if not raw:
        return None, None
    note = "; ".join(found.strip() for found in re.findall(r"\(([^)]*)\)", raw) if found.strip()) or None
    ranges = []
    for part in re.split(r"[,;]", " ".join(re.sub(r"\([^)]*\)", " ", raw).lower().split())):
        ends = [end.strip() for end in re.split(r"[-–—−]", part)]
        if len(ends) == 2 and (suffix := re.search("[ap]m", ends[1])) and not re.search("[ap]m", ends[0]):
            start = f"{ends[0]} {suffix[0]}"
            opens, closes = minutes(start), minutes(ends[1])
            if None not in (opens, closes) and opens > closes:  # "11:30–3 PM" opens in the morning
                start = f"{ends[0]} {'am' if suffix[0] == 'pm' else 'pm'}"
            ends[0] = start
        ranges.append("–".join(ends))
    slots, late = windows(", ".join(ranges)), {}
    if slots == [(0, DAY)]:  # open 24 hours
        return [(0, 2 * DAY)], note
    for part in ranges:
        ends = [minutes(end) for end in part.split("–")]
        if len(ends) == 2 and None not in ends and ends[1] < ends[0]:
            late[ends[0]] = ends[1] + DAY
    return slots and [(opens, late.get(opens, closes)) for opens, closes in slots], note


def _transfer(flight, name):
    value = getattr(flight.journey, name) if flight.journey else None
    return UNKNOWN_TRANSFER_MINUTES if value is None else value


def _ready(flight):
    """When the traveler can first leave the hotel on the arrival day."""
    landing = flight.arrival
    return (landing.hour * 60 + landing.minute + LANDING_MINUTES + _transfer(flight, "arrival_transfer_minutes")
            + BAG_DROP_MINUTES)


def window(flight, stay, day, first, last, hours=USUAL) -> tuple[int, int, list[str]]:
    """The usable part of one date. No window is given as end == start."""
    start, end, notes = hours.start, hours.end, []
    if day == first:
        start = max(start, _ready(flight))
    takeoff = flight.return_departure
    # Minutes from the start of the departure date; negative means the evening before.
    leave = takeoff.hour * 60 + takeoff.minute - AIRPORT_MINUTES - _transfer(flight, "return_transfer_minutes")
    if day == last:
        end = min(end, leave)
        if leave >= 0:
            notes.append(f"Leave for the airport by {clock(leave)}.")
        else:
            before = last - timedelta(days=1)
            notes.append(f"Leave for the airport by {clock(leave + 1440)} on {before.day} {before:%b}, "
                         "the evening before the flight.")
    elif day == last - timedelta(days=1):
        end = min(end, leave + DAY)
        if leave < 0:
            notes.append(f"Leave for the airport by {clock(leave + DAY)} tonight for your early flight.")
    if end <= start:
        start = end = min(max(end, 0), hours.end) if day == last else min(start, hours.end)
    return start, end, notes


def ticket_minor(option, people) -> tuple[int, int]:
    """(low, high) for the whole group, read as agents.budget.ledger reads it."""
    price = (option.price_text or "").strip()
    if price.casefold() in FREE:
        return 0, 0
    if listed := re.fullmatch(r"(?:₹|INR\s*)(\d+(?:,\d{3})*(?:\.\d{1,2})?)", price, re.I):
        cost = minor(listed[1].replace(",", "")) * people
        return cost, cost
    return TICKET_LOW * people, TICKET_HIGH * people


def meal_excess_minor(option, people) -> tuple[int, int]:
    """What a listed rupee price per person adds above ₹300 a meal; "₹₹" adds nothing."""
    amount = r"(\d+(?:,\d{2,3})*)"
    found = re.fullmatch(rf"(?:₹|INR)\s*{amount}(?:\s*[-–—]\s*(?:₹|INR)?\s*{amount})?\+?",
                         (option.price_text or "").strip(), re.I)
    if not found:
        return 0, 0
    low, high = (minor(value.replace(",", "")) for value in (found[1], found[2] or found[1]))
    return max(0, low - MEAL_COVERED) * people, max(0, high - MEAL_COVERED) * people


def _people(trip):
    return trip.adults + len(trip.child_ages)


def _ticket(option, trip):
    if (option.price_text or "").strip().casefold() not in FREE and trip.ticket_per_visit is not None:
        low, high = ticket_minor(option, _people(trip))
        if low != high:  # not listed, so the traveler's own allowance counts
            cost = minor(trip.ticket_per_visit) * _people(trip)
            return cost, cost
    return ticket_minor(option, _people(trip))


def meal_estimate(trip):
    """(low, high) of one date's meal estimate, or None without a rupee estimate."""
    if trip.currency != "INR":
        return None
    if trip.food_per_day is not None:
        return (minor(trip.food_per_day) * _people(trip),) * 2
    return MEALS_LOW * _people(trip), MEALS_HIGH * _people(trip)


def _drive(matrix, base, a, b):
    """(km, minutes, assumed). An unknown drive is never shorter than the way from the hotel to its known end,
    so a place without a location cannot make a far one look near."""
    if found := matrix.get((a, b)):
        return found.km, found.minutes, False
    known = [leg for end in (a, b) if (leg := matrix.get((base, end)))]
    return (max([ASSUMED_VISIT_KM, *(leg.km for leg in known)]),
            max([UNKNOWN_LEG_MINUTES, *(leg.minutes for leg in known)]), True)


def _leg(matrix, base, a, b):
    """(minutes, assumed)."""
    return _drive(matrix, base, a, b)[1:]


def _car_minor(trip, matrix, base, ids):
    if not ids:
        return 0
    route = [base, *ids, base]
    km = sum(_drive(matrix, base, *leg)[0] for leg in zip(route, route[1:]))
    return (car_cost(trip, km) or 0) * 100


def _about(option):
    """Google's description, or else the type. details are description, type, address, reviews."""
    parts = [d for d in option.details if not re.fullmatch(r"[\d,]+ reviews", d)]
    if not parts:
        return None
    if len(parts) >= 3 or parts[0].endswith((".", "…")) or not re.search(r"[,\d]", parts[0]):
        return parts[0]
    return None  # most likely an address


@dataclass(eq=False)
class _Item:
    order: int | None  # the part of the day; None is a place code may put anywhere
    option: ActivityOption | None  # None is a meal with no named restaurant
    minutes: int
    index: int = 0  # position inside an AI part

    @property
    def meal(self):
        return self.order in (LUNCH, DINNER)


@dataclass(eq=False)
class _Day:
    number: int
    on: date
    floor: int  # the earliest possible leaving time
    leave: int
    end: int
    notes: list
    draft: object = None
    limit: int = 0
    drafted: int = 0
    items: list = field(default_factory=list)
    wanted: set = field(default_factory=set)  # places the AI put on this day
    flawed: bool = False

    def visits(self):
        return [i for i in self.items if not i.meal]


class _Planner:
    def __init__(self, trip, stay, matrix, money_left, costed, hours):
        self.trip, self.base, self.matrix, self.money_left, self.costed = trip, stay.id, matrix, money_left, costed
        self.spent = 0
        self.wanted, self._hours = hours, {}
        self.earliest = {2: AFTERNOON_FROM, 3: EVENING_FROM, NIGHT: EVENING_FROM}
        self.latest = {}
        for order, meal in ((LUNCH, hours.lunch), (DINNER, hours.dinner)):
            if meal:
                self.earliest[order], self.latest[order] = meal

    def hours(self, option, day):
        """(raw text, intervals, note) for one weekday."""
        key = option.id, day.weekday()
        if key not in self._hours:
            raw = option.operating_hours.get(WEEK[key[1]])
            self._hours[key] = (raw, *openings(raw))
        return self._hours[key]

    def timetable(self, day, items):
        """([(item, begin, finish, travel, assumed)], minutes back to the hotel), or None."""
        now, here, rows = day.leave, self.base, []
        for item in items:
            travel, assumed, slots = 0, False, [(0, 2 * DAY)]
            if item.option:
                travel, assumed = _leg(self.matrix, self.base, here, item.option.id)
                slots = self.hours(item.option, day.on)[1]
                here = item.option.id
            elif here != self.base and self.hotel_dinner(day, items, item, now, here):
                (travel, assumed), here = _leg(self.matrix, self.base, here, self.base), self.base
            ready = max(now + travel, self.earliest.get(item.order, 0))
            for opens, closes in ([(0, LATEST_UNKNOWN)] if slots is None else slots):
                begin = -(-max(ready, opens) // ROUND_TO) * ROUND_TO
                if begin + item.minutes <= min(closes, day.end):
                    break
            else:
                return None
            if begin > self.latest.get(item.order, 2 * DAY):
                return None
            now = begin + item.minutes
            rows.append((item, begin, now, travel, assumed))
        back = _leg(self.matrix, self.base, here, self.base)[0] if here != self.base else 0
        return (rows, back) if not rows or now + back <= day.end else None

    def hotel_dinner(self, day, items, item, now, here):
        """Whether an unnamed dinner is near the hotel. With something planned after it, the traveler stays out."""
        if item.order != DINNER or items[-1] is not item:
            return False
        home = _leg(self.matrix, self.base, here, self.base)[0] if here != self.base else 0
        return dines_at_hotel(now, home, day.end, self.wanted.dinner[0])

    def cost(self, items):
        named = [i for i in items if i.option]
        extra = sum(meal_excess_minor(i.option, _people(self.trip))[1] if i.meal and self.costed
                    else 0 if i.meal else _ticket(i.option, self.trip)[1] for i in named)
        return extra + _car_minor(self.trip, self.matrix, self.base, [i.option.id for i in named])

    def affordable(self, old, new):
        delta = self.cost(new) - self.cost(old)
        return self.money_left is None or delta <= 0 or self.spent + delta <= self.money_left

    def commit(self, day, items):
        self.spent += self.cost(items) - self.cost(day.items)
        day.items = items

    def best_slot(self, day, item, base):
        """The best way to add item to base: (((crowd, travel), position), items), money_short.

        crowd is 1 when a visit the AI wrote ends up on the other side of lunch, which beats losing it or lunch.
        On days written by code it is how many visits that side of lunch has, so both sides are used.
        """
        low, high = 0, len(base)
        slots = self.hours(item.option, day.on)[1]
        late = bool(slots) and all(opens >= EVENING_FROM for opens, _ in slots)  # such a place can also follow dinner
        for at, other in enumerate(base):
            if other.order in (DINNER, NIGHT) and item.order != NIGHT and not late:
                high = min(high, at)
            if other.order == LUNCH or late and other.order == DINNER and item.order != NIGHT:
                continue
            if item.order is not None and other.order is not None:
                if (other.order, other.index) <= (item.order, item.index):
                    low = max(low, at + 1)
                else:
                    high = min(high, at)
        best, short = None, False
        lunch = next((n for n, i in enumerate(base) if i.order == LUNCH), None)
        before = self.timetable(day, base)
        travelled = sum(r[3] for r in before[0]) + before[1] if before else 0
        for at in range(low, high + 1):
            items = [*base[:at], item, *base[at:]]
            if not (timed := self.timetable(day, items)):
                continue
            if not self.affordable(day.items, items):
                short = True
                continue
            crowd = 0
            if lunch is not None and item.order is not None:
                crowd = int((at <= lunch) != (item.order < LUNCH))
            elif lunch is not None and not day.draft:
                crowd = sum(not i.meal for i in (base[:lunch] if at <= lunch else base[lunch:]))
            score = crowd, sum(r[3] for r in timed[0]) + timed[1] - travelled
            if best is None or score < best[0][0]:
                best = (score, at), items
        return best, short

    def put(self, days, item, key, must=False):
        """Add a visit to the day with the smallest key, then the least added travel.

        A meal gives way only to a must or to a day's only visit, and only if no day can keep it.
        Returns (day or None, whether money was what stopped it).
        """
        short = False
        for give_way in (False, True):
            group, found = None, []
            for day in sorted(days, key=lambda d: (key(d), d.number)):
                if found and key(day) != group:
                    break
                if give_way and not (must or not day.visits()):
                    continue
                bases = [day.items]
                if give_way:
                    bases = [[i for i in day.items if i.order not in drop]
                             for drop in ((LUNCH,), (DINNER,), (LUNCH, DINNER))]
                for base in bases:
                    best, money = self.best_slot(day, item, base)
                    short |= money
                    if best:
                        group = key(day)
                        found.append((best[0][0], day.number, day, best[1]))
                        break
            if found:
                _, _, day, items = min(found, key=lambda f: f[:2])
                self.commit(day, items)
                return day, False
        return None, short


def dines_at_hotel(now, home, end, dinner_from):
    """A dinner without a chosen restaurant is near the hotel when the traveler can be back before it starts,
    or when a dinner near the last stop would bring them back too late."""
    return now + home <= dinner_from or max(now, dinner_from) + MEAL_MINUTES + home > end


def _leave_at(draft, floor, start, end, lunch):
    """The AI's leaving time when the window allows it, also before the usual start.

    A start after lunch time begins counts as that time, so that the day keeps its lunch. Later visits have their
    own part of the day.
    """
    wanted = minutes(draft.start) if draft and draft.start else None
    if wanted is not None and lunch:
        wanted = min(wanted, max(lunch[0], start))
    return wanted if wanted is not None and floor <= wanted < end else start


def _visits(draft):
    return [stop for part in PARTS for stop in getattr(draft, part)]


def arrange(trip, flight, stay, drafts, rows, waiting, must, food, matrix, money_left, made_by, why=None,
            costed=True, hours=USUAL) -> Arranged:
    """Build one plan's days. made_by is the label of days that have a draft; others are "code"."""
    plan = _Planner(trip, stay, matrix, money_left, costed, hours)
    why = why or {}
    first, last = flight.arrival.date(), flight.return_departure.date()
    by_day = {}
    for draft in drafts:
        by_day.setdefault(draft.day, draft)

    days = []
    for number in range(1, (last - first).days + 2):
        on = first + timedelta(days=number - 1)
        start, end, notes = window(flight, stay, on, first, last, hours)
        # Nobody leaves before landing, or before the latest end of the night before.
        floor = max(hours.floor, _ready(flight) if on == first else hours.end - DAY)
        draft = by_day.get(number)
        day = _Day(number, on, floor, _leave_at(draft, floor, start, end, hours.lunch), end, notes, draft)
        day.limit = CODE_VISITS[trip.pace]
        if draft:
            count = len(_visits(draft))
            # A middle day takes more only for a fuller pace, so chosen places are not left out beside an empty day.
            fill = trip.pace != "relaxed" and on not in (first, last) and not draft.rest_for
            day.limit = max(count, day.limit) if fill else count
        for order in plan.latest:
            items = [*day.items, _Item(order, None, MEAL_MINUTES)]
            if end > start and plan.timetable(day, items):
                day.items = items
        days.append(day)

    food = {o.id: o for o in food}
    musts = {p.id: p for p in must if p.id not in food}
    known = {**musts, **{p.id: p for p in waiting if p.id not in food}}
    for draft in drafts:  # also those for a day outside the trip, so no place is silently lost
        for stop in _visits(draft):
            option = rows.get(stop.place)
            if isinstance(option, ActivityOption) and option.id not in food:
                known.setdefault(option.id, option)
    planned, unknown, mixed, repeated = [], 0, 0, 0  # planned: (day, order, index, option, minutes)
    for day in days:
        draft = day.draft
        if not draft:
            continue
        for part, order in PARTS.items():
            for index, stop in enumerate(getattr(draft, part)):
                option = rows.get(stop.place)
                if not isinstance(option, ActivityOption):
                    unknown += 1
                    day.flawed = True
                elif option.id in food:
                    mixed += 1
                    day.flawed = True
                else:
                    day.wanted.add(option.id)
                    planned.append((day, order, index, known[option.id], stop.minutes))
    day_of_stops = {}  # AI restaurants: (day number, order) -> (option, minutes)
    for day in days:
        for order, stop in ((LUNCH, day.draft and day.draft.lunch), (DINNER, day.draft and day.draft.dinner)):
            if not stop:
                continue
            option = rows.get(stop.place)
            if not isinstance(option, ActivityOption):
                unknown += 1
            elif option.id not in food:
                mixed += 1
                known.setdefault(option.id, option)
            else:
                day_of_stops[day.number, order] = food[option.id], stop.minutes

    used, short = set(), set()

    def place_drafted(entry):
        nonlocal repeated
        day, order, index, option, length = entry
        if option.id in used:
            repeated += 1
            return
        # A must may take a day past the AI's count; a normal place may not.
        if option.id not in musts and len(day.visits()) >= day.limit:
            return
        found, money = plan.put([day], _Item(order, option, length, index), lambda d: 0, option.id in musts)
        if found:
            used.add(option.id)
        elif money:
            short.add(option.id)

    for day in days:
        day.drafted = sum(1 for entry in planned if entry[0] is day and entry[3].id not in musts)
    for entry in planned:
        if entry[3].id in musts:
            place_drafted(entry)

    def add(option, candidates, key):
        found, money = plan.put(candidates, _Item(None, option, option.visit_minutes), key, option.id in musts)
        if found:
            used.add(option.id)
        elif money:
            short.add(option.id)

    open_days = [d for d in days if d.end > d.leave]
    for option in musts.values():
        if option.id not in used:
            def load(d):
                count = d.drafted + len(d.visits())
                return count >= d.limit, count
            add(option, open_days, load)
    for entry in planned:
        if entry[3].id not in musts:
            place_drafted(entry)
    dropped = dict.fromkeys(entry[3].id for entry in planned)
    for key in dict.fromkeys([*dropped, *known]):
        if key not in used and key not in musts:
            add(known[key], [d for d in open_days if len(d.visits()) < d.limit], lambda d: len(d.visits()))

    _name_meals(plan, days, day_of_stops, food)
    left_out = [p for key, p in known.items() if key not in used]
    built = [_trip_day(plan, day, flight, stay, len(days), made_by, why) for day in days]
    for day, result in zip(days, built):
        if result.kind == "rest" and not left_out:
            result.notes.append("No more places from the search are left for this day.")

    notes = []
    if unknown:
        notes.append(f"Stops not found in the search results and not used: {unknown}.")
    if mixed:
        notes.append(f"Stops that mixed up a restaurant and a sight and were changed: {mixed}.")
    if repeated:
        notes.append(f"Repeated visits removed: {repeated}.")
    if names := [p.title for p in left_out if p.id in short]:
        notes.append(f"Not enough money left for: {', '.join(names)}.")
    if names := [p.title for p in left_out if p.id not in short]:
        notes.append(f"Not planned, because your days are full or they are closed then: {', '.join(names)}.")
    return Arranged(built, left_out, notes)


def _name_meals(plan, days, chosen, food):
    """The AI's restaurants first, then the nearest open one. Only days with a visit drive to a meal.

    Code never picks one whose lowest price is above the meal estimate. That is for the AI to justify.
    """
    used, people = set(), _people(plan.trip)

    def swap(day, at, option, length):
        items = [*day.items]
        items[at] = _Item(items[at].order, option, length)
        if option.id in used or not plan.timetable(day, items) or not plan.affordable(day.items, items):
            return False
        plan.commit(day, items)
        used.add(option.id)
        return True

    slots = [(day, at) for day in days if day.visits() for at, item in enumerate(day.items) if item.meal]
    for day, at in slots:
        if found := chosen.get((day.number, day.items[at].order)):
            swap(day, at, *found)
    for day, at in slots:
        if day.items[at].option:
            continue
        here = next((i.option.id for i in reversed(day.items[:at]) if i.option), plan.base)
        clear = plan.timetable(day, day.items)[0][at - 1][2] if at else day.leave
        if plan.hotel_dinner(day, day.items, day.items[at], clear, here):
            here = plan.base
        near = sorted((_leg(plan.matrix, plan.base, here, key)[0], number, o) for number, (key, o) in enumerate(food.items())
                      if key not in used and not meal_excess_minor(o, people)[0])
        for travel, _, option in near:
            if travel > MEAL_REACH_MINUTES or swap(day, at, option, MEAL_MINUTES):
                break


def _title(day, kind, names):
    # The AI's title only when every place it planned for the day is still there.
    if (day.draft and day.draft.title and not day.flawed and (day.wanted or not names)
            and day.wanted <= {i.option.id for i in day.visits()}):
        return day.draft.title
    listed = " and ".join(names[:2]) + (" and more" if len(names) > 2 else "")
    if kind == "rest":
        return "Free day to rest and explore on your own"
    if kind in ("arrival", "departure"):
        return f"{kind.title()} day" + (f": {listed}" if names else "")
    return listed


def _trip_day(plan, day, flight, stay, count, made_by, why):
    trip, people = plan.trip, _people(plan.trip)
    timed, back = plan.timetable(day, day.items)
    stops, notes, near, away = [], list(day.notes), "your hotel", {}
    lunch_at, dinner_at = (next((n for n, i in enumerate(day.items) if i.order == meal), None)
                           for meal in (LUNCH, DINNER))
    for number, (item, begin, finish, travel, assumed) in enumerate(timed):
        option = item.option
        if item.meal:
            part = "lunch" if item.order == LUNCH else "dinner"
        elif item.order == NIGHT or dinner_at is not None and number > dinner_at:
            part = "night"
        elif lunch_at is not None and number < lunch_at:
            part = "morning" if begin < AFTERNOON_FROM else "afternoon"
        elif begin >= EVENING_FROM:
            part = "evening"
        else:
            part = "afternoon" if lunch_at is not None or begin >= AFTERNOON_FROM else "morning"
        stop = DayStop(kind="meal" if item.meal else "visit", part=part, start=show(begin) if begin != DAY else "00:00",
                       end=show(finish), next_day=begin >= DAY,
                       name=option.title if option else f"{part.title()} near {near}, your choice")
        if option:
            raw, slots, holiday = plan.hours(option, day.on)
            low, high = ((meal_excess_minor(option, people) if plan.costed else (0, 0)) if item.meal
                         else _ticket(option, trip))
            stop = stop.model_copy(update={
                "id": option.id, "travel_minutes": travel, "travel_assumed": assumed, "about": _about(option),
                "media": option.media,
                "why": why.get(option.id), "hours": raw, "price": option.price_text, "rating": option.rating,
                "low_minor": low, "high_minor": high})
            near = option.title
            if not item.meal and (minutes_away := _leg(plan.matrix, plan.base, plan.base, option.id)[0]) > DAY_TRIP_MINUTES:
                away[option.title] = minutes_away
            if holiday:
                notes.append(f"{option.title}: {holiday}.")
            if slots is None:
                notes.append(f"{option.title}: opening hours are not known. Check before you go.")
        elif travel:
            stop = stop.model_copy(update={"name": f"{part.title()} near your hotel, your choice",
                                           "travel_minutes": travel, "travel_assumed": assumed})
        stops.append(stop)
    if away:
        low, high = min(away.values()), max(away.values())
        far = f"{low} minutes" if low == high else f"{low} to {high} minutes"
        *others, final = away
        listed = f"{', '.join(others)} and {final} are" if others else f"{final} is"
        notes.append(f"Day trip: {listed} about {far} from your hotel.")

    if stops and day.number == 1:
        check_in = minutes(stay.check_in_time or "")
        check_in = CHECK_IN if check_in is None else check_in
        if timed[0][1] < check_in:
            notes.append(f"Ask the hotel to keep your bags until check-in at {clock(check_in)}.")
    if stops and day.number == count:
        check_out = minutes(stay.check_out_time or "")
        check_out = CHECK_OUT if check_out is None else check_out
        if timed[-1][2] > check_out:
            notes.append(f"Ask the hotel to keep your bags after checkout at {clock(check_out)}.")

    visits = [s.name for s in stops if s.kind == "visit"]
    kind = ("arrival" if day.number == 1 else "departure" if day.number == count
            else "full" if visits else "rest")
    low = high = None
    if plan.costed and (meals := meal_estimate(trip)):
        car = _car_minor(trip, plan.matrix, plan.base, [s.id for s in stops if s.id])
        low = car + meals[0] + sum(s.low_minor for s in stops)
        high = car + meals[1] + sum(s.high_minor for s in stops)
    return TripDay(number=day.number, on_date=day.on, kind=kind, title=_title(day, kind, visits),
                   made_by=made_by if day.draft else "code", stops=stops, return_minutes=back,
                   travel_minutes=back + sum(s.travel_minutes for s in stops), low_minor=low, high_minor=high,
                   notes=list(dict.fromkeys(notes)))


def day_plans(days, trip, matrix, stay=None) -> list[DayPlan]:
    """The visits of finished days, as agents.budget.ledger reads them.

    With stay, the car cost is worked out from the route. Without it, it is what remains of the day's
    cost after tickets, meals and restaurant excess, so uncosted days then have none.
    """
    plans, meals = [], meal_estimate(trip)
    for day in days:
        visits = [s for s in day.stops if s.kind == "visit"]
        ids = [s.id for s in day.stops if s.id]
        missing = any(s.travel_assumed for s in day.stops)
        local = None
        if stay is not None:
            route = [stay.id, *ids, stay.id]
            missing = bool(ids) and any(leg not in matrix for leg in zip(route, route[1:]))
            if ids and trip.currency == "INR":
                local = _car_minor(trip, matrix, stay.id, ids) // 100
        elif ids and day.low_minor is not None:
            local = (day.low_minor - meals[0] - sum(s.low_minor for s in day.stops)) // 100
        plans.append(DayPlan(
            day=day.number, on_date=day.on_date, notes=list(day.notes), incomplete_route=missing,
            travel_minutes=day.travel_minutes, return_minutes=day.return_minutes,
            activity_ids=[s.id for s in visits], local_cost=local,
            visits=[Visit(activity_id=s.id, start=s.start, end=s.end, travel_minutes=s.travel_minutes,
                          hours=s.hours, provisional=s.travel_assumed or openings(s.hours)[0] is None)
                    for s in visits]))
    return plans


def faults(days, flight, stay, places, food, matrix, trip, costed=True, hours=USUAL) -> list[str]:
    """Check finished days against the search results, the flights and the money rules."""
    found, seen = [], set()
    places, food = {p.id: p for p in places}, {o.id: o for o in food}
    first, last = flight.arrival.date(), flight.return_departure.date()
    dates = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    if [(d.number, d.on_date) for d in days] != list(enumerate(dates, 1)):
        found.append("The days do not match the dates of the trip.")
    ready = flight.arrival.replace(tzinfo=None) + timedelta(
        minutes=LANDING_MINUTES + _transfer(flight, "arrival_transfer_minutes") + BAG_DROP_MINUTES)
    gone = flight.return_departure.replace(tzinfo=None) - timedelta(
        minutes=AIRPORT_MINUTES + _transfer(flight, "return_transfer_minutes"))
    meals, night_over = meal_estimate(trip), None
    meal_times = {"lunch": hours.lunch, "dinner": hours.dinner}

    for day in days:
        def wrong(text):
            found.append(f"Day {day.number}: {text}")

        midnight = datetime.combine(day.on_date, time())
        limit = min(midnight + timedelta(minutes=hours.end), gone)
        here, clear, ids = stay.id, None, []
        goes_out = any(s.part == "night" for s in day.stops)
        for stop in day.stops:
            if not (times := span(stop)):
                wrong(f"{stop.name} has bad times.")
                continue
            begin, finish = times
            option = (food if stop.kind == "meal" else places).get(stop.id)
            travel = 0
            if stop.id is None:
                if stop.kind != "meal":
                    wrong(f"{stop.name} is a visit with no place.")
                if stop.low_minor or stop.high_minor:
                    wrong(f"{stop.name} has a cost but no place.")
                home = _leg(matrix, stay.id, here, stay.id)[0] if here != stay.id else 0
                last_minute = int((limit - midnight).total_seconds() // 60)
                if (stop.part == "dinner" and clear is not None and hours.dinner and not goes_out
                        and dines_at_hotel(clear, home, last_minute, hours.dinner[0])):
                    travel, here = home, stay.id
            elif option is None or option.title != stop.name:
                wrong(f"{stop.name} is not a real {'restaurant' if stop.kind == 'meal' else 'place'}.")
                continue
            else:
                if stop.id in seen:
                    wrong(f"{stop.name} is repeated.")
                seen.add(stop.id)
                ids.append(stop.id)
                travel = _leg(matrix, stay.id, here, stop.id)[0]
                here = stop.id
                slots = openings(option.operating_hours.get(WEEK[day.on_date.weekday()]))[0]
                if slots is not None and not any(a <= begin and finish <= b for a, b in slots):
                    wrong(f"{stop.name} is outside its opening hours.")
                if slots is None and finish > LATEST_UNKNOWN:
                    wrong(f"{stop.name} is late although its opening hours are not known.")
                if stop.kind == "visit":
                    cost = _ticket(option, trip)
                else:
                    cost = meal_excess_minor(option, _people(trip)) if costed else (0, 0)
                if (stop.low_minor, stop.high_minor) != cost:
                    wrong(f"{stop.name} has the wrong cost.")
            if stop.travel_minutes != travel:
                wrong(f"{stop.name} has the wrong travel time.")
            if clear is not None and begin < clear + travel:
                wrong(f"{stop.name} starts before the traveler can get there.")
            clear = finish
            earliest = {"afternoon": AFTERNOON_FROM, "evening": EVENING_FROM, "night": EVENING_FROM}.get(stop.part, 0)
            low, high = meal_times.get(stop.part, (earliest, 2 * DAY)) or (2 * DAY, 0)  # an unwanted meal never fits
            if not low <= begin <= high:
                wrong(f"{stop.name} is at the wrong time for {stop.part}.")
            leaving = midnight + timedelta(minutes=begin - travel)
            if day.on_date == first and leaving < ready:
                wrong(f"{stop.name} is before the traveler has arrived.")
            if night_over and leaving < night_over:
                wrong(f"{stop.name} is before the night before is over.")
            if begin - travel < (hours.start if day.made_by == "code" else hours.floor):
                wrong(f"{stop.name} is before the day starts.")

        back = _leg(matrix, stay.id, here, stay.id)[0] if here != stay.id else 0
        if clear is not None and midnight + timedelta(minutes=clear + back) > limit:
            wrong("the day ends too late.")
        night_over = midnight + timedelta(minutes=clear + back) if clear is not None else night_over
        if (day.return_minutes, day.travel_minutes) != (back, back + sum(s.travel_minutes for s in day.stops)):
            wrong("the travel total is wrong.")
        visited = any(s.kind == "visit" for s in day.stops)
        if ids and not visited:
            wrong("a day without a visit names a restaurant, so its car is not counted.")
        kind = ("arrival" if day.on_date == first else "departure" if day.on_date == last
                else "full" if visited else "rest")
        if day.kind != kind:
            wrong(f"it should be a {kind} day.")
        expected = (None, None)
        if costed and meals:
            car = _car_minor(trip, matrix, stay.id, ids)
            expected = (car + meals[0] + sum(s.low_minor for s in day.stops),
                        car + meals[1] + sum(s.high_minor for s in day.stops))
        if (day.low_minor, day.high_minor) != expected:
            wrong("the day's cost is wrong.")
    return found
