"""Every limit used for travel options. Times are in minutes unless the name says otherwise. Money is rupees."""
import os
from datetime import time

from core import turn_limits

# Form
MAX_PEOPLE = 9  # adults and children together
MAX_DAYS_AHEAD = 330  # how far ahead a date can be
PLACE_MATCHES = 5  # places offered for one typed name
KNOWN_CITY_KM = 50  # a match this near a city of our own list is that city

# Cab only, and cabs to a station or airport
CAB_ONLY_MAX = 12 * 60  # a longer drive is not offered as cab only
CAB_START = time(8, 0)  # when a cab-only trip starts if no time was asked for
HUB_CAB_MAX = 6 * 60  # longest cab to or from a station or airport
HUB_REACH_KM = 200  # farthest station or airport, in a straight line
CAB_SHARE_MAX = 0.70  # both cabs together, as a share of the direct road distance
CAB_DELAY = 0.20  # extra time for traffic on a cab to a train or flight
SKIP_CAB_KM = 1  # anything shorter is walked
WALK_MINUTES_PER_KM = 15

# Time for changes
FLIGHT_BEFORE = 120
FLIGHT_AFTER = 30
TRAIN_BEFORE = 45
TRAIN_AFTER = 20

# Night, for night cabs and arrivals
NIGHT_START = time(23, 0)
NIGHT_END = time(5, 0)

# Cab price estimate. Each pair is (low, high).
CAB_SMALL_SEATS = 4
CAB_SMALL_RATE = (12, 18)  # per km
CAB_BIG_SEATS = 6
CAB_BIG_RATE = (15, 22)  # per km; a group too big for one car takes a small and a big one
CAB_MINIMUM = (150, 250)  # per car, an assumption
LONG_CAB_KM = 150  # a longer cab is a long cab
LONG_CAB_BILLED_KM = 250  # the high price of a long cab bills at least this far

# Train fares
FULL_FARE_AGE = 5  # younger children travel free without a berth

# Stations and airports
SAME_CITY_KM = 30  # a second pair must differ by at least this at one end

# Flights
FLIGHT_MUST_SAVE = 60  # search only if flying could save this much over driving
FLIGHT_KMH = 700  # for the fastest possible flight time
FLIGHT_OVERHEAD = 30  # climbing, landing and taxiing, added to that time

# Choosing the routes shown
SHOWN = 5
PER_KIND = 2  # at most this many with the same mix of trains and flights

# Finding paths on the timetable, before anything is asked live
MAX_RIDES = 3  # trains and flights in one route
TIME_WORTH = (100, 300, 20, 1000)  # rupees per person-hour: each finds a different best path
CHANGE_KM = 60  # farthest cab between two rides
TRACK_FACTOR = 1.15  # rail distance over the straight line between stops
FLIGHT_RUPEES = 2200
FLIGHT_RUPEES_KM = 3.2
MIN_FLIGHT_KM = 150
INDIRECT_FLIGHT = (1500, 180)  # rupees and minutes added when no direct flight is known
FAST_ROAD_KMH = 60  # for the fastest possible cab to an airport

# Fare guesses a person, (base, per km). They only rank routes and are never shown.
TRAIN_FARE = (125, 0.37)
FAST_TRAIN_FARE = (450, 1.5)
FAST_TRAINS = ("Rajdhani", "Duronto", "Shatabdi", "Vande Bharat", "Tejas")  # words in the train type
CLASS_FARE = {"3E": 2.4, "3A": 2.5, "2A": 3.6, "1A": 6}  # times the ordinary fare, when this class was asked
SEAT_RISK_HOURS = 6  # what a train without a confirmed seat counts as, in the traveler's time
RAIL_AIM = 3  # train pairs asked before stopping
FLIGHT_GUESS_HOURS = range(6, 22, 3)  # when guessed flights leave

# Changing from one ride to the next
LATE_TRAIN = 90  # allowance for the first one running late
LATE_FLIGHT = 60
CHANGE_WAIT_MAX = 12 * 60

# One run
RAIL_REQUESTS = 6  # trains, station lookups and fares together
FARE_REQUESTS = 2
EXTRA_STOP_SECONDS = 40  # no new idea is checked after this
RUN_SECONDS = 60
ANSWER_MARGIN_SECONDS = 5
STATION_REQUESTS = 2  # looking up unknown station codes
FLIGHT_REQUESTS = 2

# How long answers are remembered, in seconds
TRAIN_CACHE_SECONDS = 24 * 60 * 60
STATION_CACHE_SECONDS = 30 * 24 * 60 * 60

# Rough road estimate, when the road service is down
ROUGH_ROAD_FACTOR = 1.35  # road distance over straight line
ROUGH_ROAD_KMH = 35

# A map point with no road at it, such as the middle of an airfield, is tried again this far around it
ACCESS_KM = (0.5, 1)

IRCTC = "https://www.irctc.co.in/nget/train-search"


def rail_enabled():
    """Enable live rail only for deployments with permission to use the provider."""
    return os.getenv("VOYAGER_RAIL_LIVE", "").strip().lower() in {"1", "true", "yes"}


def time_for_provider():
    active = turn_limits.current.get()
    try:
        return active is None or active.remaining() > ANSWER_MARGIN_SECONDS
    except TimeoutError:
        return False
