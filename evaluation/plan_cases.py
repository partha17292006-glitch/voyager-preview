"""The sixteen trips of the acceptance test (docs/PLAN_MY_TRIP.md, section 7) and what is right for each.

Everything here is written by hand. evaluation/plan_eval.py works the endings out again from the tables.
"""
from dataclasses import dataclass, field
from datetime import date

from trip_agent.models import Money, PlanForm

TODAY = date(2026, 12, 19)
AIRPORTS = {"Delhi": "DEL", "Jaipur": "JAI", "Goa": "GOI", "Kochi": "COK", "Dubai": "DXB"}

FORTS = ("Amber Fort", "Jaigarh Fort", "Nahargarh Fort")
MUSEUMS = ("Jantar Mantar", "Albert Hall Museum", "Anokhi Museum of Hand Printing", "Jawahar Kala Kendra")
BEACHES = ("Calangute Beach", "Baga Beach", "Anjuna Beach", "Palolem Beach", "Colva Beach")
BEACH_HOTELS = ("Azure Bay Beach Resort", "Anjuna Surf Hostel", "Calangute Sands Hotel", "Vagator Cliff Resort",
                "Palolem Huts and Rooms", "Candolim Family Apartments", "Baga Lane Inn", "Benaulim Green Resort",
                "Morjim Turtle Retreat", "The Old Goa Grand", "Arambol Shack Dorms")
NIGHT_OUT = ("Club Cubana Hill", "Tito's Lane Club", "Riverside Jazz Room", "Saturday Night Bazaar")
VEGETARIAN = ("Laxmi Misthan Bhandar", "Rawat Mishtan Bhandar", "Old City Thali House", "Tapri Central",
              "Anokhi Cafe")
WATERFALL_HOTELS = ("Athirappilly Rainforest Resort", "Vazhachal Forest Homestay", "Chalakudy River Retreat")


@dataclass(frozen=True)
class Wish:
    places: tuple = ()  # visiting any of these meets the wish
    hotels: tuple = ()  # and so does staying at any of these
    avoid: bool = False  # then visiting none of `places` meets it


@dataclass(frozen=True)
class Case:
    number: int
    name: str
    form: PlanForm
    ending: str = "plans"
    boxes: tuple = ()  # for nothing_fits: the budget boxes the answer may ask to change
    wish: Wish | None = None
    best_must_meet: bool = False
    lowest_total: bool = False  # the total budget is exactly the lowest possible cost
    cheapest_pair: bool = False  # the flights budget is exactly the cheapest pair of fares
    prepared: tuple = field(default=())  # first answers of the fake AI
    ticket_prices: bool = True  # False: no place lists a ticket price, as in real results
    back_after: int | None = None  # the words ask for days that end later than this, in minutes
    dinner_from: int | None = None  # and for no dinner before this
    eats: tuple = ()  # with a diet, the only restaurants a plan may name


def form(destination, leave, back, **changes):
    values = dict(origin="Delhi", destination=destination, leave=date(2027, 1, leave), back=date(2027, 1, back),
                  adults=2)
    return PlanForm(**values | changes)


CASES = {case.number: case for case in (
    Case(1, "Jaipur, nothing optional", form("Jaipur", 10, 14)),
    # 11,400 flights + 1,400 dorm beds + 9,000 meals + 1,359 airport cars + 76 to drive to one free place
    Case(2, "Jaipur, total exactly the lowest possible", form("Jaipur", 10, 14, total=Money(amount=23_235)),
         lowest_total=True),
    Case(3, "Jaipur, hotel only at 5%, old forts",
         form("Jaipur", 17, 21, hotel=Money(amount=12_000, percent=5), interests="we love old forts"),
         wish=Wish(places=FORTS)),
    Case(4, "Goa, flights per person, exactly the cheapest pair",
         form("Goa", 10, 14, flights=Money(amount=9_900, basis="person")), cheapest_pair=True),
    Case(5, "Goa, total at 10% and hotel strict, evening return, beach",
         form("Goa", 15, 19, total=Money(amount=70_000, percent=10), hotel=Money(amount=14_000),
              back_window="evening", interests="we want time on the beach"),
         wish=Wish(places=BEACHES, hotels=BEACH_HOTELS)),
    Case(6, "Kochi, itinerary only", form("Kochi", 14, 18, itinerary=Money(amount=16_000))),
    Case(7, "Goa, two children, total per person at 20%",
         form("Goa", 17, 21, child_ages=[7, 13], total=Money(amount=20_000, basis="person", percent=20))),
    Case(8, "Jaipur, total too low", form("Jaipur", 10, 14, total=Money(amount=12_000)),
         ending="nothing_fits", boxes=("total",)),
    Case(9, "Jaipur, hotel too low for nine nights", form("Jaipur", 10, 19, hotel=Money(amount=3_000)),
         ending="nothing_fits", boxes=("hotel",)),
    Case(10, "Kochi, hotel near a waterfall", form("Kochi", 21, 25, notes="A hotel near a waterfall."),
         wish=Wish(hotels=WATERFALL_HOTELS), best_must_meet=True,
         prepared=({"wishes": [{"text": "A hotel near a waterfall"}], "hotel_search": "near a waterfall"},)),
    Case(11, "Jaipur, three limits over the total, own 7%, avoid museums",
         form("Jaipur", 24, 28, total=Money(amount=40_000, percent=7), flights=Money(amount=20_000),
              hotel=Money(amount=15_000), itinerary=Money(amount=20_000), notes="Please avoid museums."),
         wish=Wish(places=MUSEUMS, avoid=True)),
    Case(12, "Dubai, daily spending, nonstop, total at 15%",
         form("Dubai", 24, 28, destination_airport="DXB", daily_spend=6_000, nonstop=True,
              total=Money(amount=150_000, percent=15))),
    Case(13, "Jaipur, nine nights, packed, forts and markets",
         form("Jaipur", 10, 19, pace="packed", interests="we love old forts and busy markets"),
         wish=Wish(places=(*FORTS, "Johari Bazaar", "Bapu Bazaar", "Tripolia Bazaar"))),
    Case(14, "Jaipur, no ticket prices listed", form("Jaipur", 17, 21, total=Money(amount=45_000)),
         ticket_prices=False),
    Case(15, "Goa, nightlife", form("Goa", 14, 18, interests="I love nightlife and clubs"),
         wish=Wish(places=NIGHT_OUT), best_must_meet=True, back_after=24 * 60,
         prepared=({"wishes": [{"text": "I love nightlife and clubs"}], "place_search": "nightlife clubs",
                    "times": {"back_by": "02:00"}},)),
    Case(16, "Jaipur, late dinner, vegetarian only",
         form("Jaipur", 10, 14, notes="Dinner after 10 pm please. Only vegetarian food."),
         back_after=22 * 60, dinner_from=22 * 60, eats=VEGETARIAN,
         prepared=({"wishes": [{"text": "Dinner after 10 pm"}, {"text": "Only vegetarian food", "about": "food",
                                                                 "strict": True}],
                    "food_search": "vegetarian", "times": {"dinner_from": "22:00"}},)),
)}
