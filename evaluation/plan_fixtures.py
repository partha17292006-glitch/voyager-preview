"""Simulated flights, hotels and places for Plan My Trip, in SerpApi's shape, plus a scripted AI. No keys needed.

The tables hold everything an answer is made from. Flights and places are real routes and real places with roughly
right positions and hours. Hotel names, flight numbers, times and all prices are invented.

Price rules (INR):
- Flight: the table has the one-way fare for one seat. A search quotes fare x (adults + children).
- Hotel: the table has one room for one night. A search quotes it x nights, whoever stays in the room.
- Ticket: the table has the price for one person. 0 means free, None means no price is listed.
- Restaurant: the price is Google's own text, or "" when none is listed.
"""
import json
import os
import re
from calendar import day_name
from contextlib import ExitStack, contextmanager
from datetime import date, timedelta
from typing import NamedTuple
from unittest.mock import patch

from langchain_core.messages import AIMessage
from pydantic import BaseModel

from providers.provider import ProviderError, searches_left


class Flight(NamedTuple):
    numbers: str           # one flight number per leg, joined with "+"
    departs: str           # local time
    arrives: str           # local time. Earlier than departs means the next day.
    via: tuple | None      # (airport, lands, leaves) for one stop
    economy: int
    business: int | None = None


class Hotel(NamedTuple):
    name: str
    stars: int             # 0 means Google shows no class
    about: str
    night: int
    taxed: bool            # False: the quoted price leaves out taxes and fees
    rating: float
    reviews: int
    gps: tuple | None
    amenities: tuple
    nearby: tuple


class Sight(NamedTuple):
    name: str
    kind: str
    rating: float
    reviews: int
    ticket: int | None
    hours: str
    closed: str | None     # the weekday it is closed
    gps: tuple | None


class Diner(NamedTuple):
    name: str
    kind: str
    rating: float
    reviews: int
    price: str             # as Google shows it
    hours: str             # "" means none are listed
    closed: str | None     # the weekday it is closed
    gps: tuple | None
    about: str = ""


AIRLINES = {"6E": "IndiGo", "AI": "Air India", "IX": "Air India Express", "QP": "Akasa Air", "SG": "SpiceJet",
            "EK": "Emirates", "FZ": "flydubai"}
UTC_OFFSET = {"DXB": 240}  # minutes. Every other airport here is on Indian time.
INDIA_OFFSET = 330
CABINS = {1: "Economy", 3: "Business"}  # travel_class codes. A search without one is Economy, as on Google Flights.

FLIGHTS = {
    ("DEL", "JAI"): [
        Flight("6E 2175", "05:40", "06:40", None, 3200),
        Flight("AI 1751", "07:15", "08:15", None, 4100, 11800),
        Flight("SG 8713", "09:50", "10:55", None, 3600),
        Flight("AI 2637+AI 612", "11:20", "16:45", ("BOM", "13:30", "14:55"), 5200, 13500),
        Flight("6E 7218", "13:05", "14:10", None, 3900),
        Flight("IX 1284", "15:45", "16:50", None, 3450),
        Flight("AI 1719", "18:10", "19:15", None, 4600, 12400),
        Flight("6E 5096", "20:05", "21:10", None, 4300),
        Flight("QP 1406+QP 1522", "19:30", "00:35", ("AMD", "21:05", "23:10"), 2400),
        Flight("6E 6612", "23:25", "00:30", None, 2900),
    ],
    ("JAI", "DEL"): [
        Flight("6E 2176", "05:15", "06:15", None, 2500),
        Flight("AI 1752", "08:50", "09:55", None, 4200, 11900),
        Flight("SG 8714", "11:30", "12:35", None, 3700),
        Flight("6E 7219", "14:40", "15:45", None, 3850),
        Flight("IX 1285+IX 1190", "12:10", "18:20", ("BOM", "14:00", "16:05"), 3100),
        Flight("AI 1720", "17:25", "18:30", None, 4800, 12600),
        Flight("6E 5097", "19:55", "21:00", None, 4400),
        Flight("QP 1407", "21:45", "22:50", None, 3300),
        Flight("6E 6613", "23:40", "00:45", None, 2850),
    ],
    ("DEL", "GOI"): [
        Flight("6E 6108", "05:55", "08:30", None, 6200),
        Flight("AI 883", "07:40", "10:20", None, 7400, 19500),
        Flight("QP 1376", "10:15", "12:55", None, 6500),
        Flight("SG 3724+SG 3790", "09:05", "15:40", ("BOM", "11:15", "13:45"), 5300),
        Flight("6E 345", "13:30", "16:05", None, 6900),
        Flight("IX 1968", "16:20", "19:00", None, 6100),
        Flight("AI 884", "18:05", "20:45", None, 7900, 21000),
        Flight("6E 2463", "20:40", "23:15", None, 6700),
        Flight("IX 2744+IX 2790", "17:50", "01:25", ("HYD", "20:05", "23:55"), 4300),
        Flight("6E 912", "22:30", "01:05", None, 5600),
    ],
    ("GOI", "DEL"): [
        Flight("6E 6109", "06:10", "08:45", None, 4900),
        Flight("AI 885", "09:25", "12:05", None, 7200, 19000),
        Flight("QP 1377", "11:45", "14:20", None, 6400),
        Flight("SG 3725+SG 3791", "08:20", "15:10", ("BOM", "09:35", "12:50"), 5100),
        Flight("6E 346", "15:10", "17:45", None, 7000),
        Flight("IX 1969", "17:35", "20:15", None, 6300),
        Flight("AI 886", "19:30", "22:10", None, 8100, 21500),
        Flight("6E 2464", "21:20", "23:55", None, 6600),
        Flight("6E 913", "23:10", "01:45", None, 5500),
        Flight("IX 2745+IX 2791", "14:00", "22:30", ("BLR", "15:20", "19:40"), 4600),
    ],
    ("DEL", "COK"): [
        Flight("6E 2041", "05:30", "08:45", None, 7600),
        Flight("AI 833", "08:10", "11:30", None, 8900, 24500),
        Flight("IX 1412+IX 1480", "07:00", "13:50", ("BLR", "09:45", "12:40"), 6400),
        Flight("6E 6254", "11:40", "14:55", None, 8200),
        Flight("AI 509", "14:25", "17:45", None, 8500, 23800),
        Flight("SG 4101", "16:50", "20:10", None, 7900),
        Flight("AI 2813+AI 2890", "17:15", "23:55", ("BOM", "19:30", "21:55"), 7100, 20500),
        Flight("6E 799", "19:35", "22:50", None, 8000),
        Flight("QP 1821+QP 1854", "18:40", "02:20", ("AMD", "20:20", "23:10"), 5500),
        Flight("6E 5311", "22:15", "01:30", None, 6800),
    ],
    ("COK", "DEL"): [
        Flight("6E 2042", "05:10", "08:20", None, 6100),
        Flight("AI 834", "09:05", "12:20", None, 8800, 24000),
        Flight("IX 1413+IX 1481", "08:00", "15:30", ("BLR", "09:10", "12:30"), 6300),
        Flight("6E 6255", "12:30", "15:40", None, 8300),
        Flight("AI 510", "15:45", "19:00", None, 8600, 23500),
        Flight("SG 4102", "18:20", "21:35", None, 7800),
        Flight("6E 800", "20:10", "23:20", None, 8100),
        Flight("AI 2814+AI 2891", "16:05", "23:15", ("BOM", "18:05", "20:45"), 7000, 20000),
        Flight("6E 5312", "23:35", "02:45", None, 6700),
        Flight("QP 1822+QP 1855", "21:30", "06:15", ("AMD", "23:55", "03:40"), 5400),
    ],
    ("DEL", "DXB"): [
        Flight("6E 1461", "05:50", "08:15", None, 12500),
        Flight("EK 511", "10:35", "13:00", None, 18900, 62000),
        Flight("AI 995", "08:20", "10:45", None, 15400, 48000),
        Flight("IX 141+IX 197", "09:10", "15:20", ("BOM", "11:20", "13:05"), 11200),
        Flight("FZ 432", "13:45", "16:15", None, 13800, 41000),
        Flight("6E 1463", "16:30", "18:55", None, 13100),
        Flight("AI 915", "18:45", "21:10", None, 16200, 50500),
        Flight("EK 515", "21:40", "00:05", None, 17800, 59000),
        Flight("IX 143+IX 199", "17:05", "00:40", ("AMD", "18:55", "22:30"), 9800),
        Flight("SG 11", "23:30", "01:55", None, 11800),
    ],
    ("DXB", "DEL"): [
        Flight("6E 1462", "09:20", "14:15", None, 12800),
        Flight("EK 510", "04:15", "09:05", None, 17500, 60000),
        Flight("AI 996", "11:55", "16:50", None, 15100, 47500),
        Flight("IX 142+IX 198", "08:30", "17:40", ("BOM", "13:00", "15:30"), 11000),
        Flight("FZ 433", "14:50", "19:50", None, 13600, 40500),
        Flight("6E 1464", "17:40", "22:35", None, 13300),
        Flight("EK 514", "19:05", "23:55", None, 18600, 61500),
        Flight("AI 916", "22:20", "03:15", None, 14700, 49000),
        Flight("SG 12", "02:50", "07:45", None, 10400),
        Flight("IX 144+IX 200", "13:15", "23:30", ("AMD", "17:45", "21:30"), 9600),
    ],
}

WIFI, BREAKFAST, POOL, PARKING = "Free Wi-Fi", "Free breakfast", "Pool", "Free parking"
AIRCON, GYM, SPA, RESTAURANT = "Air conditioning", "Fitness center", "Spa", "Restaurant"
KITCHEN, SHUTTLE, PETS, KIDS, ACCESSIBLE = "Kitchen", "Airport shuttle", "Pet-friendly", "Child-friendly", "Accessible"

# The normal results page, in the order the search returns it.
HOTELS = {
    "Jaipur": [
        Hotel("Amber Courtyard Hotel", 3, "Hotel built around a courtyard.", 2800, True, 4.2, 1840, (26.9210, 75.7990),
              (WIFI, BREAKFAST, AIRCON, RESTAURANT, PARKING), ("Sindhi Camp", "Hawa Mahal")),
        Hotel("Rajputana Crown Palace", 5, "Palace-style luxury hotel with gardens.", 14500, False, 4.7, 5230, (26.9050, 75.8070),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, SHUTTLE, ACCESSIBLE), ("Albert Hall Museum", "Ram Niwas Garden")),
        Hotel("Pink City Backpackers", 0, "Hostel with dorm beds, private rooms and a rooftop.", 750, True, 4.4, 960, (26.9180, 75.8150),
              (WIFI, AIRCON, KITCHEN), ("Johari Bazaar", "Badi Chaupar")),
        Hotel("Haveli Saffron Homestay", 0, "Family-run homestay in an old haveli.", 2100, True, 4.6, 412, (26.9300, 75.8240),
              (WIFI, BREAKFAST, AIRCON, KITCHEN, PETS, KIDS), ("City Palace", "Jantar Mantar")),
        Hotel("Hotel Marigold Residency", 3, "Simple rooms near the railway station.", 1900, False, 3.9, 2210, (26.9190, 75.7890),
              (WIFI, AIRCON, RESTAURANT, PARKING), ("Jaipur Junction",)),
        Hotel("Aravalli Hills Resort", 4, "Resort below the Aravalli hills.", 7800, True, 4.3, 1320, (26.9890, 75.8610),
              (WIFI, BREAKFAST, POOL, SPA, RESTAURANT, PARKING, AIRCON, KIDS, PETS), ("Amber Fort", "Jaigarh Fort")),
        Hotel("The Blue Pottery Boutique", 4, "Boutique hotel with local craft decor.", 5200, True, 4.5, 870, (26.9110, 75.7930),
              (WIFI, BREAKFAST, POOL, RESTAURANT, AIRCON, GYM), ("MI Road", "Raj Mandir Cinema")),
        Hotel("Station Inn Jaipur", 2, "Budget rooms for short stays.", 1100, False, 3.5, 640, None,
              (WIFI, AIRCON), ("Jaipur Junction",)),
        Hotel("Jal Vihar Lake View", 4, "Hotel facing Man Sagar lake.", 6400, True, 4.4, 1530, (26.9560, 75.8420),
              (WIFI, BREAKFAST, POOL, RESTAURANT, PARKING, AIRCON, ACCESSIBLE), ("Jal Mahal",)),
        Hotel("Gulab Serviced Apartments", 0, "Apartments with a kitchen and washing machine.", 3400, True, 4.1, 290, (26.8550, 75.8050),
              (WIFI, KITCHEN, AIRCON, PARKING, GYM, KIDS, SHUTTLE), ("World Trade Park", "Jawahar Circle")),
        Hotel("Moti Mahal Heritage Hotel", 4, "Restored heritage mansion.", 4600, False, 4.6, 2045, (26.9360, 75.8150),
              (WIFI, BREAKFAST, RESTAURANT, AIRCON, PARKING, PETS), ("City Palace", "Govind Dev Ji Temple")),
        Hotel("Zostop Dorms C-Scheme", 0, "Social hostel with dorms.", 620, True, 4.0, 530, (26.9080, 75.8000),
              (WIFI, AIRCON, KITCHEN), ("Central Park",)),
        Hotel("Sanganer Airport Suites", 3, "Rooms ten minutes from the airport.", 3100, True, 4.0, 710, (26.8270, 75.8050),
              (WIFI, BREAKFAST, AIRCON, SHUTTLE, PARKING, GYM), ("Jaipur International Airport",)),
        Hotel("The Maharani Grand", 5, "Large luxury hotel with three restaurants.", 11200, True, 4.5, 3890, None,
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, ACCESSIBLE, KIDS), ("MI Road",)),
    ],
    "Goa": [
        Hotel("Casa Palmeira Guesthouse", 2, "Portuguese-style guesthouse.", 2200, True, 4.3, 780, (15.4970, 73.8270),
              (WIFI, AIRCON, PARKING, PETS), ("Fontainhas", "Panjim Church")),
        Hotel("Azure Bay Beach Resort", 5, "Beachfront luxury resort with private gardens.", 16800, False, 4.6, 4120, (15.2790, 73.9140),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, SHUTTLE, KIDS), ("Colva Beach",)),
        Hotel("Anjuna Surf Hostel", 0, "Beach hostel with dorms and a cafe.", 700, True, 4.2, 1340, (15.5800, 73.7430),
              (WIFI, AIRCON, KITCHEN, PETS), ("Anjuna Beach", "Anjuna Flea Market")),
        Hotel("Calangute Sands Hotel", 3, "Hotel a short walk from the beach.", 3300, True, 4.0, 2650, (15.5430, 73.7600),
              (WIFI, BREAKFAST, POOL, AIRCON, RESTAURANT, PARKING), ("Calangute Beach", "Baga Beach")),
        Hotel("Fontainhas Heritage Stay", 0, "Homestay in the Latin Quarter.", 2900, False, 4.7, 356, (15.4955, 73.8310),
              (WIFI, BREAKFAST, AIRCON), ("Fontainhas", "Mandovi River")),
        Hotel("Vagator Cliff Resort", 4, "Resort on the cliff above Vagator.", 8900, True, 4.4, 1780, (15.6000, 73.7360),
              (WIFI, BREAKFAST, POOL, SPA, RESTAURANT, AIRCON, PARKING), ("Vagator Beach", "Chapora Fort")),
        Hotel("Palolem Huts and Rooms", 0, "Beach huts and rooms in the south.", 1600, True, 4.1, 910, (15.0100, 74.0230),
              (WIFI, RESTAURANT), ("Palolem Beach",)),
        Hotel("Candolim Family Apartments", 0, "Apartments with kitchens.", 4100, True, 4.3, 505, (15.5180, 73.7630),
              (WIFI, KITCHEN, POOL, AIRCON, PARKING, KIDS), ("Candolim Beach", "Aguada Fort")),
        Hotel("Mandovi Riverside Hotel", 4, "City hotel on the river.", 5600, False, 4.2, 1490, (15.5000, 73.8290),
              (WIFI, BREAKFAST, RESTAURANT, AIRCON, GYM, PARKING, ACCESSIBLE), ("Panjim Jetty",)),
        Hotel("Baga Lane Inn", 2, "Basic rooms near the nightlife.", 1300, False, 3.6, 1120, None,
              (WIFI, AIRCON), ("Baga Beach", "Tito's Lane")),
        Hotel("Benaulim Green Resort", 4, "Quiet resort among coconut palms.", 7200, True, 4.5, 960, (15.2560, 73.9230),
              (WIFI, BREAKFAST, POOL, SPA, RESTAURANT, AIRCON, PARKING, KIDS, PETS, SHUTTLE), ("Benaulim Beach",)),
        Hotel("Morjim Turtle Retreat", 3, "Small resort near the turtle beach.", 4700, True, 4.4, 430, (15.6300, 73.7360),
              (WIFI, BREAKFAST, POOL, AIRCON, PARKING), ("Morjim Beach",)),
        Hotel("The Old Goa Grand", 5, "Luxury hotel with a large pool.", 12400, True, 4.5, 2230, (15.4900, 73.8200),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, ACCESSIBLE), ("Miramar Beach",)),
        Hotel("Airport Halt Vasco", 2, "Rooms for early flights.", 1800, True, 3.8, 275, None,
              (WIFI, AIRCON, SHUTTLE, PARKING), ("Dabolim Airport",)),
    ],
    "Kochi": [
        Hotel("Fort Harbour Heritage", 4, "Colonial building near the harbour.", 5400, True, 4.6, 1320, (9.9665, 76.2425),
              (WIFI, BREAKFAST, RESTAURANT, AIRCON, POOL), ("Chinese Fishing Nets", "Fort Kochi Beach")),
        Hotel("Marine Drive Grand", 5, "Luxury hotel over the backwaters.", 11800, False, 4.5, 3410, (9.9800, 76.2750),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, SHUTTLE, ACCESSIBLE), ("Marine Drive",)),
        Hotel("Princess Street Hostel", 0, "Hostel with dorms in Fort Kochi.", 650, True, 4.3, 870, (9.9660, 76.2435),
              (WIFI, KITCHEN, AIRCON), ("Princess Street", "Santa Cruz Basilica")),
        Hotel("Spice Route Homestay", 0, "Homestay with home-cooked meals.", 1700, True, 4.8, 640, (9.9575, 76.2590),
              (WIFI, BREAKFAST, AIRCON, PETS, KIDS), ("Jew Town", "Paradesi Synagogue")),
        Hotel("Ernakulam Central Hotel", 3, "Business hotel near the station.", 2600, False, 3.9, 1980, (9.9700, 76.2900),
              (WIFI, AIRCON, RESTAURANT, PARKING), ("Ernakulam Junction",)),
        Hotel("Backwater Palm Resort", 4, "Lakeside resort with boat rides.", 7600, True, 4.4, 750, (9.8700, 76.3100),
              (WIFI, BREAKFAST, POOL, SPA, RESTAURANT, AIRCON, PARKING, KIDS), ("Kumbalangi Village",)),
        Hotel("Lulu Side Suites", 0, "Serviced apartments near the mall.", 3800, True, 4.2, 410, (10.0270, 76.3080),
              (WIFI, KITCHEN, AIRCON, PARKING, GYM, KIDS), ("Lulu Mall", "Edappally Church")),
        Hotel("Nedumbassery Transit Inn", 3, "Rooms five minutes from the airport.", 2300, True, 4.0, 930, (10.1550, 76.3900),
              (WIFI, BREAKFAST, AIRCON, SHUTTLE, PARKING), ("Cochin International Airport",)),
        Hotel("Vypin Beach Cottages", 0, "Cottages by the sea on Vypin island.", 3200, False, 4.3, 220, None,
              (WIFI, BREAKFAST, PARKING, PETS), ("Cherai Beach",)),
        Hotel("The Dutch Quarter Boutique", 4, "Boutique hotel with a courtyard pool.", 6300, True, 4.7, 560, (9.9640, 76.2420),
              (WIFI, BREAKFAST, POOL, RESTAURANT, AIRCON, ACCESSIBLE), ("St. Francis Church",)),
        Hotel("MG Road Budget Stay", 2, "Plain rooms in the city centre.", 1200, False, 3.5, 1450, (9.9720, 76.2850),
              (WIFI, AIRCON), ("MG Road",)),
        Hotel("Bolgatty Island Retreat", 5, "Island resort with a marina.", 9900, True, 4.4, 2670, (9.9860, 76.2650),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, SHUTTLE), ("Bolgatty Palace",)),
        Hotel("Mattancherry Courtyard", 3, "Small hotel in the old trading quarter.", 2900, True, 4.1, 380, None,
              (WIFI, BREAKFAST, AIRCON, RESTAURANT), ("Mattancherry Palace",)),
        Hotel("Cherai Shore Resort", 3, "Beach resort with a pool.", 4500, True, 4.2, 690, (10.1420, 76.1780),
              (WIFI, BREAKFAST, POOL, AIRCON, PARKING, KIDS), ("Cherai Beach",)),
    ],
    "Dubai": [
        Hotel("Creekside Deira Hotel", 3, "Hotel near the old souks.", 4800, False, 4.0, 5320, (25.2690, 55.3070),
              (WIFI, AIRCON, RESTAURANT, PARKING), ("Gold Souk", "Dubai Creek")),
        Hotel("Palm Crescent Resort", 5, "Beach resort on the Palm.", 34000, False, 4.7, 8900, (25.1300, 55.1170),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, SHUTTLE, KIDS), ("Aquaventure Waterpark",)),
        Hotel("Bur Dubai Backpackers", 0, "Hostel with shared and private rooms.", 2100, True, 4.1, 760, (25.2580, 55.2970),
              (WIFI, AIRCON, KITCHEN), ("Al Fahidi Historical Neighbourhood",)),
        Hotel("Marina Skyline Apartments", 0, "Apartments with marina views.", 9800, False, 4.4, 1240, (25.0800, 55.1400),
              (WIFI, KITCHEN, POOL, GYM, AIRCON, PARKING, KIDS), ("Dubai Marina Walk", "JBR Beach")),
        Hotel("Downtown Fountain Suites", 4, "Hotel beside the fountain.", 16500, False, 4.6, 4310, (25.1930, 55.2790),
              (WIFI, BREAKFAST, POOL, GYM, RESTAURANT, AIRCON, ACCESSIBLE), ("Burj Khalifa", "Dubai Mall")),
        Hotel("Karama Comfort Inn", 2, "Simple rooms with metro access.", 3200, True, 3.7, 2080, (25.2480, 55.3030),
              (WIFI, AIRCON), ("Al Karama",)),
        Hotel("Jumeirah Dunes Boutique", 4, "Boutique hotel near the beach.", 12800, True, 4.5, 930, (25.2090, 55.2500),
              (WIFI, BREAKFAST, POOL, SPA, RESTAURANT, AIRCON, PARKING, PETS), ("La Mer", "Jumeirah Beach")),
        Hotel("Airport Road Hotel", 3, "Rooms near the terminals.", 5600, False, 4.0, 3150, (25.2500, 55.3550),
              (WIFI, BREAKFAST, AIRCON, SHUTTLE, PARKING, GYM), ("Dubai International Airport",)),
        Hotel("Al Seef Heritage House", 4, "Old-style houses on the creek.", 8700, True, 4.5, 1760, (25.2610, 55.3010),
              (WIFI, BREAKFAST, RESTAURANT, AIRCON), ("Al Seef", "Dubai Creek")),
        Hotel("Barsha Metro Stay", 3, "Hotel next to Mall of the Emirates.", 6100, False, 4.1, 2890, None,
              (WIFI, POOL, AIRCON, RESTAURANT, PARKING), ("Mall of the Emirates",)),
        Hotel("Sheikh Zayed Tower Hotel", 5, "High-rise luxury hotel.", 19800, False, 4.4, 5640, (25.2170, 55.2790),
              (WIFI, BREAKFAST, POOL, SPA, GYM, RESTAURANT, AIRCON, PARKING, ACCESSIBLE, SHUTTLE), ("Museum of the Future",)),
        Hotel("Satwa Family Rooms", 0, "Guesthouse with family rooms.", 3900, True, 4.2, 310, (25.2300, 55.2750),
              (WIFI, AIRCON, KITCHEN, KIDS), ("Satwa",)),
        Hotel("Festival City Grand", 5, "Hotel connected to a shopping mall.", 14200, False, 4.3, 2420, (25.2220, 55.3520),
              (WIFI, BREAKFAST, POOL, GYM, RESTAURANT, AIRCON, PARKING, KIDS), ("Dubai Festival City Mall",)),
        Hotel("Naif Budget Lodge", 2, "Low-cost rooms in Deira.", 2600, True, 3.4, 1190, None,
              (WIFI, AIRCON), ("Naif Souk",)),
    ],
}

# Only a lowest-price search (sort_by=3) finds these. Each is cheaper than every hotel above.
CHEAP_HOTELS = {
    "Jaipur": [
        Hotel("Chandpole Dorm House", 0, "Dorm beds in the old city.", 350, True, 3.6, 140, (26.9250, 75.8070),
              (WIFI,), ("Chandpole Bazaar",)),
        Hotel("Bani Park Guest Rooms", 0, "Spare rooms in a family house.", 480, True, 3.8, 95, (26.9280, 75.7930),
              (WIFI, PARKING), ("Sindhi Camp",)),
        Hotel("Transport Nagar Lodge", 1, "Basic lodge by the highway.", 560, False, 3.1, 210, None,
              (), ("Transport Nagar",)),
    ],
    "Goa": [
        Hotel("Arambol Shack Dorms", 0, "Dorm beds near the beach.", 320, True, 3.7, 180, (15.6870, 73.7040),
              (WIFI,), ("Arambol Beach",)),
        Hotel("Mapusa Market Lodge", 1, "Basic lodge by the market.", 450, False, 3.2, 260, (15.5920, 73.8090),
              (), ("Mapusa Market",)),
        Hotel("Margao Station Rooms", 0, "Plain rooms near the station.", 560, True, 3.5, 130, None,
              (WIFI,), ("Madgaon Junction",)),
    ],
    "Kochi": [
        Hotel("Vyttila Dorm Point", 0, "Dorm beds near the bus hub.", 300, True, 3.6, 120, (9.9680, 76.3180),
              (WIFI,), ("Vyttila Mobility Hub",)),
        Hotel("Aluva Riverside Lodge", 1, "Basic lodge by the river.", 420, False, 3.3, 170, (10.1080, 76.3570),
              (PARKING,), ("Aluva Metro Station",)),
        Hotel("Palluruthy Guest Rooms", 0, "Spare rooms in a family house.", 550, True, 3.9, 60, None,
              (WIFI,), ("Palluruthy",)),
    ],
    "Dubai": [
        Hotel("Deira Bunk Space", 0, "Bunk beds in a shared flat.", 1100, True, 3.3, 410, (25.2710, 55.3150),
              (WIFI, AIRCON), ("Baniyas Square",)),
        Hotel("Hor Al Anz Lodge", 1, "Basic lodge.", 1500, False, 3.1, 220, (25.2750, 55.3380),
              (AIRCON,), ("Abu Hail Metro Station",)),
        Hotel("International City Rooms", 0, "Rooms far from the centre.", 1850, True, 3.5, 340, None,
              (WIFI, AIRCON, PARKING), ("Dragon Mart",)),
    ],
}

# Only a Kochi hotel search whose words include "waterfall" finds these.
WATERFALL_HOTELS = [
    Hotel("Athirappilly Rainforest Resort", 4, "Every room looks out on the Athirappilly waterfall.", 8400, True, 4.6, 1870,
          (10.2860, 76.5650), (WIFI, BREAKFAST, RESTAURANT, PARKING, AIRCON), ("Athirappilly Waterfall",)),
    Hotel("Vazhachal Forest Homestay", 0, "Homestay a short walk from the Vazhachal waterfall.", 2700, True, 4.4, 230,
          (10.3010, 76.5910), (WIFI, BREAKFAST, PARKING), ("Vazhachal Falls",)),
    Hotel("Chalakudy River Retreat", 3, "Riverside retreat on the road to the falls.", 3900, False, 4.2, 410,
          (10.2950, 76.4700), (WIFI, POOL, RESTAURANT, PARKING), ("Athirappilly Waterfall", "Chalakudy River")),
]

DAY = "9:00 AM–5:00 PM"
ALWAYS = "Open 24 hours"

PLACES = {
    "Jaipur": [
        Sight("Amber Fort", "Fort", 4.7, 152000, 500, "8:00 AM–5:30 PM", None, (26.9855, 75.8513)),
        Sight("Jaigarh Fort", "Fort", 4.5, 28000, 200, DAY, None, (26.9851, 75.8458)),
        Sight("Nahargarh Fort", "Fort", 4.5, 61000, 200, "10:00 AM–5:30 PM", None, (26.9373, 75.8155)),
        Sight("City Palace", "Landmark", 4.5, 72000, 700, "9:30 AM–5:00 PM", None, (26.9258, 75.8237)),
        Sight("Hawa Mahal", "Landmark", 4.5, 165000, 200, DAY, None, (26.9239, 75.8267)),
        Sight("Jantar Mantar", "Museum", 4.5, 31000, 200, DAY, None, (26.9247, 75.8246)),
        Sight("Albert Hall Museum", "Museum", 4.5, 44000, 300, DAY, None, (26.9118, 75.8195)),
        Sight("Anokhi Museum of Hand Printing", "Museum", 4.5, 1800, 100, "10:30 AM–5:00 PM", "monday", (26.9880, 75.8530)),
        Sight("Jawahar Kala Kendra", "Museum", 4.4, 9500, None, "10:00 AM–6:00 PM", None, (26.8780, 75.8080)),
        Sight("Johari Bazaar", "Market", 4.3, 26000, 0, "11:00 AM–9:00 PM", "sunday", (26.9200, 75.8270)),
        Sight("Bapu Bazaar", "Market", 4.3, 34000, 0, "11:00 AM–9:00 PM", "sunday", (26.9170, 75.8200)),
        Sight("Tripolia Bazaar", "Market", 4.2, 4100, None, "10:30 AM–8:30 PM", None, None),
        Sight("Birla Mandir", "Temple", 4.7, 38000, 0, "8:00 AM–8:00 PM", None, (26.8922, 75.8155)),
        Sight("Govind Dev Ji Temple", "Temple", 4.8, 46000, 0, "5:00 AM–9:00 PM", None, (26.9289, 75.8240)),
        Sight("Galtaji Temple", "Temple", 4.5, 17000, None, "6:00 AM–6:00 PM", None, (26.9180, 75.8580)),
        Sight("Jal Mahal", "Nature", 4.4, 89000, 0, ALWAYS, None, (26.9535, 75.8462)),
        Sight("Sisodia Rani Garden", "Nature", 4.4, 8200, 100, "8:00 AM–6:00 PM", None, (26.8990, 75.8590)),
        Sight("Jhalana Leopard Reserve", "Nature", 4.4, 3600, None, "6:00 AM–6:00 PM", None, None),
        Sight("Central Park", "Nature", 4.4, 29000, 0, "5:00 AM–8:00 PM", None, (26.9060, 75.8060)),
        Sight("Patrika Gate", "Landmark", 4.5, 33000, 0, ALWAYS, None, (26.8410, 75.8000)),
    ],
    "Goa": [
        Sight("Aguada Fort", "Fort", 4.3, 68000, 50, "9:30 AM–6:00 PM", None, (15.4925, 73.7737)),
        Sight("Chapora Fort", "Fort", 4.2, 45000, 0, "9:30 AM–5:30 PM", None, (15.6060, 73.7360)),
        Sight("Reis Magos Fort", "Fort", 4.4, 6800, 50, "9:30 AM–5:00 PM", "monday", (15.4970, 73.8090)),
        Sight("Basilica of Bom Jesus", "Landmark", 4.6, 52000, 0, "9:00 AM–6:30 PM", None, (15.5009, 73.9116)),
        Sight("Se Cathedral", "Landmark", 4.6, 14000, 0, "7:30 AM–6:00 PM", None, (15.5037, 73.9122)),
        Sight("Goa State Museum", "Museum", 4.0, 2100, None, "9:30 AM–5:30 PM", "sunday", (15.4940, 73.8350)),
        Sight("Naval Aviation Museum", "Museum", 4.5, 12000, 40, "10:00 AM–5:00 PM", "monday", (15.3750, 73.8390)),
        Sight("Museum of Christian Art", "Museum", 4.4, 1500, 100, "9:30 AM–5:00 PM", None, (15.5030, 73.9080)),
        Sight("Calangute Beach", "Beach", 4.4, 96000, 0, ALWAYS, None, (15.5440, 73.7550)),
        Sight("Baga Beach", "Beach", 4.5, 88000, 0, ALWAYS, None, (15.5560, 73.7520)),
        Sight("Anjuna Beach", "Beach", 4.3, 41000, 0, ALWAYS, None, (15.5740, 73.7400)),
        Sight("Palolem Beach", "Beach", 4.6, 37000, 0, ALWAYS, None, (15.0100, 74.0232)),
        Sight("Colva Beach", "Beach", 4.3, 33000, 0, ALWAYS, None, (15.2760, 73.9120)),
        Sight("Anjuna Flea Market", "Market", 4.1, 9400, 0, "9:00 AM–6:00 PM", "monday", (15.5700, 73.7430)),
        Sight("Mapusa Market", "Market", 4.1, 11000, 0, "8:00 AM–7:00 PM", "sunday", (15.5920, 73.8080)),
        Sight("Shri Mangeshi Temple", "Temple", 4.7, 24000, 0, "6:00 AM–10:00 PM", None, (15.4440, 73.9680)),
        Sight("Shri Shantadurga Temple", "Temple", 4.7, 11000, 0, "6:30 AM–8:30 PM", None, None),
        Sight("Dudhsagar Falls", "Nature", 4.6, 21000, 500, "8:00 AM–5:00 PM", None, (15.3144, 74.3143)),
        Sight("Salim Ali Bird Sanctuary", "Nature", 4.1, 2900, 100, "7:00 AM–5:30 PM", None, (15.5130, 73.8600)),
        Sight("Sahakari Spice Farm", "Nature", 4.3, 7200, None, "9:00 AM–4:30 PM", None, None),
    ],
    "Kochi": [
        Sight("Chinese Fishing Nets", "Landmark", 4.3, 41000, 0, ALWAYS, None, (9.9680, 76.2420)),
        Sight("Fort Kochi Beach", "Beach", 4.1, 36000, 0, ALWAYS, None, (9.9650, 76.2370)),
        Sight("Cherai Beach", "Beach", 4.4, 29000, 0, ALWAYS, None, (10.1416, 76.1783)),
        Sight("Puthuvype Beach", "Beach", 4.3, 9800, None, ALWAYS, None, (9.9960, 76.2200)),
        Sight("Mattancherry Palace", "Museum", 4.3, 16000, 20, "10:00 AM–5:00 PM", "friday", (9.9583, 76.2594)),
        Sight("Indo-Portuguese Museum", "Museum", 4.2, 1400, 40, "10:00 AM–5:00 PM", "monday", (9.9630, 76.2420)),
        Sight("Kerala Folklore Museum", "Museum", 4.6, 8700, 200, "9:30 AM–6:00 PM", None, (9.9380, 76.3190)),
        Sight("Hill Palace Museum", "Museum", 4.3, 19000, 50, "9:00 AM–4:30 PM", "monday", (9.9530, 76.3640)),
        Sight("Pallipuram Fort", "Fort", 4.0, 900, None, "10:00 AM–5:00 PM", "monday", (10.1670, 76.1800)),
        Sight("Paradesi Synagogue", "Temple", 4.3, 12000, 10, "10:00 AM–5:00 PM", "saturday", (9.9573, 76.2595)),
        Sight("Santa Cruz Cathedral Basilica", "Landmark", 4.6, 13000, 0, "7:00 AM–6:00 PM", None, (9.9641, 76.2422)),
        Sight("St. Francis Church", "Landmark", 4.4, 11000, 0, "9:00 AM–5:00 PM", None, (9.9660, 76.2410)),
        Sight("Ernakulam Shiva Temple", "Temple", 4.7, 14000, 0, "4:00 AM–8:00 PM", None, (9.9740, 76.2800)),
        Sight("Chottanikkara Temple", "Temple", 4.8, 33000, 0, "4:00 AM–8:30 PM", None, (9.9330, 76.3910)),
        Sight("Jew Town", "Market", 4.3, 22000, 0, "10:00 AM–6:00 PM", None, (9.9580, 76.2590)),
        Sight("Broadway Market", "Market", 4.1, 8100, 0, "10:00 AM–8:00 PM", "sunday", None),
        Sight("Mangalavanam Bird Sanctuary", "Nature", 4.2, 3100, None, "9:00 AM–5:00 PM", None, (9.9850, 76.2740)),
        Sight("Marine Drive Walkway", "Nature", 4.4, 64000, 0, ALWAYS, None, (9.9780, 76.2760)),
        Sight("Kumbalangi Village", "Nature", 4.3, 2600, 300, "9:00 AM–6:00 PM", None, (9.8730, 76.2870)),
        Sight("Kerala Kathakali Centre", "Landmark", 4.5, 4200, 400, "5:00 PM–8:00 PM", None, None),
    ],
    "Dubai": [
        Sight("Al Fahidi Fort", "Fort", 4.3, 7800, 70, "8:30 AM–8:30 PM", None, (25.2635, 55.2972)),
        Sight("Al Fahidi Historical Neighbourhood", "Landmark", 4.5, 21000, 0, ALWAYS, None, (25.2640, 55.3000)),
        Sight("Burj Khalifa", "Landmark", 4.7, 210000, 4100, "8:30 AM–11:00 PM", None, (25.1972, 55.2744)),
        Sight("Museum of the Future", "Museum", 4.6, 39000, 3600, "9:30 AM–7:00 PM", None, (25.2192, 55.2820)),
        Sight("Etihad Museum", "Museum", 4.6, 6100, 570, "10:00 AM–8:00 PM", None, (25.2410, 55.2680)),
        Sight("Coffee Museum", "Museum", 4.5, 1900, None, DAY, "friday", (25.2638, 55.3005)),
        Sight("Jumeirah Beach", "Beach", 4.6, 48000, 0, ALWAYS, None, (25.2040, 55.2400)),
        Sight("Kite Beach", "Beach", 4.7, 52000, 0, ALWAYS, None, (25.1650, 55.2080)),
        Sight("JBR Beach", "Beach", 4.6, 33000, 0, ALWAYS, None, (25.0780, 55.1330)),
        Sight("Gold Souk", "Market", 4.4, 44000, 0, "10:00 AM–10:00 PM", None, (25.2697, 55.2975)),
        Sight("Spice Souk", "Market", 4.3, 18000, 0, "10:00 AM–10:00 PM", None, (25.2672, 55.2969)),
        Sight("Global Village", "Market", 4.5, 87000, 700, "4:00 PM–11:30 PM", None, (25.0690, 55.3090)),
        Sight("Jumeirah Mosque", "Temple", 4.7, 13000, 1000, "10:00 AM–2:00 PM", "friday", (25.2339, 55.2650)),
        Sight("BAPS Hindu Mandir Abu Dhabi", "Temple", 4.9, 26000, 0, "9:00 AM–8:00 PM", "monday", (24.0010, 54.6580)),
        Sight("Gurudwara Guru Nanak Darbar", "Temple", 4.9, 8400, 0, "5:00 AM–9:00 PM", None, None),
        Sight("Dubai Miracle Garden", "Nature", 4.6, 71000, 2200, "9:00 AM–9:00 PM", None, (25.0600, 55.2440)),
        Sight("Ras Al Khor Wildlife Sanctuary", "Nature", 4.4, 3900, 0, "7:30 AM–5:30 PM", "sunday", (25.1930, 55.3300)),
        Sight("Al Qudra Lakes", "Nature", 4.6, 16000, None, ALWAYS, None, (24.8400, 55.3700)),
        Sight("Dubai Frame", "Landmark", 4.6, 61000, 1150, "9:00 AM–9:00 PM", None, (25.2355, 55.3003)),
        Sight("Desert Safari Camp", "Nature", 4.5, 5600, None, "3:00 PM–9:00 PM", None, None),
    ],
}

# Google's description of a place. About three in ten places have none, as in real results.
ABOUT = {
    "Amber Fort": "Hilltop fort-palace with mirrored halls and courtyards.",
    "Jaigarh Fort": "Hill fort known for a huge cannon on wheels.",
    "Nahargarh Fort": "Ridge-top fort with wide views over the city.",
    "City Palace": "Royal palace complex with museums and courtyards.",
    "Hawa Mahal": "Five-storey pink sandstone facade with many small windows.",
    "Jantar Mantar": "18th-century open-air observatory with giant instruments.",
    "Albert Hall Museum": "State museum in an ornate Indo-Saracenic building.",
    "Anokhi Museum of Hand Printing": "Museum of block-printed textiles in a restored haveli.",
    "Johari Bazaar": "Busy market known for jewellery and textiles.",
    "Bapu Bazaar": "Market lanes selling shoes, fabrics and handicrafts.",
    "Birla Mandir": "White marble temple below Moti Dungri hill.",
    "Govind Dev Ji Temple": "Popular Krishna temple in the City Palace grounds.",
    "Jal Mahal": "Palace standing in the middle of Man Sagar lake.",
    "Patrika Gate": "Painted gateway with arches showing Rajasthan's regions.",
    "Aguada Fort": "17th-century Portuguese fort with a lighthouse.",
    "Chapora Fort": "Ruined hill fort above Vagator beach.",
    "Reis Magos Fort": "Restored riverside fort with exhibition rooms.",
    "Basilica of Bom Jesus": "Baroque church holding the remains of St. Francis Xavier.",
    "Se Cathedral": "Large white cathedral in Old Goa.",
    "Naval Aviation Museum": "Museum of naval aircraft and equipment.",
    "Calangute Beach": "Long, busy sandy beach with shacks and water sports.",
    "Baga Beach": "Lively beach known for shacks and nightlife.",
    "Club Cubana Hill": "Hilltop club with a pool and dance floors.",
    "Tito's Lane Club": "Long-running club with DJs near Baga.",
    "Riverside Jazz Room": "Small bar with live bands by the river.",
    "Saturday Night Bazaar": "Evening market with stalls, food and live music.",
    "Anjuna Beach": "Rocky, laid-back beach with cafes.",
    "Palolem Beach": "Crescent-shaped beach lined with palms.",
    "Shri Mangeshi Temple": "Temple to Shiva with a tall lamp tower.",
    "Dudhsagar Falls": "Tiered waterfall reached by jeep through the forest.",
    "Chinese Fishing Nets": "Large shore-operated nets along the harbour.",
    "Fort Kochi Beach": "Seafront promenade with views of ships and nets.",
    "Cherai Beach": "Quiet sandy beach on Vypin island.",
    "Mattancherry Palace": "Palace museum with Hindu temple murals.",
    "Kerala Folklore Museum": "Museum of masks, costumes and carved woodwork.",
    "Hill Palace Museum": "Former royal residence turned into a museum.",
    "Paradesi Synagogue": "16th-century synagogue with hand-painted floor tiles.",
    "Santa Cruz Cathedral Basilica": "Gothic-style cathedral with painted interiors.",
    "Jew Town": "Old trading street with spice and antique shops.",
    "Marine Drive Walkway": "Waterfront promenade facing the backwaters.",
    "Kumbalangi Village": "Fishing village with backwater boat rides.",
    "Al Fahidi Fort": "Old fort that houses a museum of Dubai's past.",
    "Al Fahidi Historical Neighbourhood": "Restored lanes of wind-tower houses.",
    "Burj Khalifa": "The world's tallest building, with observation decks.",
    "Museum of the Future": "Ring-shaped museum of future technology.",
    "Etihad Museum": "Museum about the founding of the UAE.",
    "Jumeirah Beach": "White-sand public beach.",
    "Kite Beach": "Beach popular for kitesurfing, with food stalls.",
    "Gold Souk": "Covered market full of gold shops.",
    "Spice Souk": "Narrow lanes of spice and herb stalls.",
    "Global Village": "Seasonal fair with country pavilions and food.",
    "Jumeirah Mosque": "White stone mosque that offers guided visits.",
    "Dubai Miracle Garden": "Flower garden with large floral displays.",
    "Dubai Frame": "Giant picture-frame tower with a glass bridge.",
    "Ajmer Sharif Dargah": "Sufi shrine of Moinuddin Chishti.",
    "Pushkar Lake": "Sacred lake ringed by bathing ghats.",
    "Abhaneri Chand Baori": "Deep stepwell with thousands of steps.",
    "Athirappilly Falls": "Wide waterfall on the Chalakudy river.",
    "Alappuzha Beach": "Beach town with an old pier, near the backwaters.",
}

# Only a "day trips from" search finds these. Each is over an hour from the city by road.
DAY_TRIPS = {
    "Jaipur": [
        Sight("Ajmer Sharif Dargah", "Shrine", 4.7, 58000, 0, "5:00 AM–9:00 PM", None, (26.4562, 74.6279)),
        Sight("Pushkar Lake", "Nature", 4.5, 32000, 0, ALWAYS, None, (26.4872, 74.5553)),
        Sight("Abhaneri Chand Baori", "Landmark", 4.6, 19000, 25, "8 AM–6 PM", None, (27.0072, 76.6066)),
        Sight("Bhangarh Fort", "Fort", 4.3, 27000, 25, "6 AM–6 PM", None, (27.0960, 76.2860)),
    ],
    "Kochi": [
        Sight("Athirappilly Falls", "Nature", 4.6, 61000, 50, "8 AM–5 PM", None, (10.2850, 76.5698)),
        Sight("Alappuzha Beach", "Beach", 4.4, 43000, 0, ALWAYS, None, (9.4940, 76.3180)),
        Sight("Kumarakom Bird Sanctuary", "Nature", 4.2, 8800, 100, "6 AM–5 PM", None, (9.6275, 76.4290)),
    ],
}

# Places a search finds only when the traveler's words are about the night.
NIGHTLIFE = {
    "Goa": [
        Sight("Club Cubana Hill", "Night club", 4.0, 9200, None, "9:30 PM–4 AM", None, (15.5800, 73.7600)),
        Sight("Tito's Lane Club", "Night club", 4.1, 18000, None, "7 PM–3 AM", None, (15.5560, 73.7540)),
        Sight("Riverside Jazz Room", "Live music bar", 4.4, 1300, 500, "6 PM–12 AM", "monday", (15.4990, 73.8260)),
        Sight("Saturday Night Bazaar", "Night market", 4.3, 7400, 0, "6–11:30 PM", None, (15.5700, 73.7700)),
        Sight("Moonrise Beach Bar", "Bar", 4.2, 640, None, "", None, (15.5630, 73.7480)),
    ],
}
NIGHT_WORDS = ("night", "club", "bar", "pub", "party", "parties", "late")

LUNCH_DINNER = "12–3:30 PM, 7–11 PM"
SUPPER = "7–11 PM"
ALL_DAY = "11 AM–11 PM"

# Restaurants, in the order a search returns them.
RESTAURANTS = {
    "Jaipur": [
        Diner("Laxmi Misthan Bhandar", "Rajasthani restaurant", 4.2, 38000, "₹400–600", "8 AM–11 PM", None,
              (26.9205, 75.8265), "Long-running sweet shop and vegetarian restaurant."),
        Diner("Rawat Mishtan Bhandar", "Sweet shop", 4.2, 29000, "₹1–200", "6 AM–10 PM", None, (26.9215, 75.7975),
              "Known for pyaz kachori."),
        Diner("Handi Restaurant", "North Indian restaurant", 4.1, 12000, "₹₹", LUNCH_DINNER, None, (26.9155, 75.8085),
              "Known for kebabs and handi dishes."),
        Diner("Niros", "Multi-cuisine restaurant", 4.2, 9800, "₹1,200", ALL_DAY, None, (26.9160, 75.8100),
              "Old-style dining room on MI Road."),
        Diner("Peacock Rooftop Restaurant", "Rooftop restaurant", 4.3, 7600, "₹₹", "8 AM–10:30 PM", None,
              (26.9165, 75.7950), "Rooftop seating with peacock decor."),
        Diner("Tapri Central", "Cafe", 4.4, 14000, "₹200–400", "7:30 AM–9:30 PM", None, (26.9075, 75.8050),
              "Tea house overlooking Central Park."),
        Diner("Anokhi Cafe", "Cafe", 4.4, 3100, "", "10 AM–7:30 PM", "monday", (26.9115, 75.8010),
              "Cafe serving salads and bakes."),
        Diner("1135 AD", "Fine dining restaurant", 4.2, 2400, "₹2,500", ALL_DAY, None, (26.9860, 75.8515),
              "Royal-style dining inside Amber Fort."),
        Diner("Amer Road Family Dhaba", "North Indian restaurant", 4.0, 800, "₹200–400", LUNCH_DINNER, None,
              (26.9560, 75.8440)),
        Diner("Old City Thali House", "Rajasthani restaurant", 4.1, 1500, "₹₹", "12–3 PM, 7–11 PM", "tuesday",
              (26.9265, 75.8245), "Unlimited Rajasthani thali."),
        Diner("Moonlit Terrace Kitchen", "Indian restaurant", 4.3, 650, "", SUPPER, None, (26.9355, 75.8160)),
        Diner("Airport Road Kitchen", "Indian restaurant", 3.9, 420, "₹200–400", "", None, (26.8300, 75.8050)),
    ],
    "Goa": [
        Diner("Viva Panjim", "Goan restaurant", 4.2, 8900, "₹400–600", "11:30 AM–3:30 PM, 7–11 PM", "sunday",
              (15.4958, 73.8312), "Family-run spot in the Latin Quarter."),
        Diner("Ritz Classic", "Seafood restaurant", 4.2, 21000, "₹₹", ALL_DAY, None, (15.4975, 73.8275),
              "Popular for fish thalis."),
        Diner("Mum's Kitchen", "Goan restaurant", 4.3, 6400, "₹1,200", "12–3 PM, 7–10:30 PM", None,
              (15.4865, 73.8150), "Traditional Goan home recipes."),
        Diner("Britto's", "Beach restaurant", 4.1, 25000, "₹₹", "8:30 AM–12 AM", None, (15.5590, 73.7515),
              "Beach shack known for seafood and desserts."),
        Diner("Souza Lobo", "Seafood restaurant", 4.1, 11000, "₹800–1,000", ALL_DAY, None, (15.5435, 73.7550),
              "Long-running beachfront restaurant."),
        Diner("Curlies Beach Shack", "Beach restaurant", 4.0, 17000, "", "9 AM–1 AM", None, (15.5720, 73.7400),
              "Shack at the south end of Anjuna."),
        Diner("Vinayak Family Restaurant", "Goan restaurant", 4.3, 9200, "₹200–400", "12–4 PM, 7–10:30 PM",
              "thursday", (15.5950, 73.7700), "Plain room serving fish thali."),
        Diner("Martin's Corner", "Goan restaurant", 4.2, 13000, "₹₹", "11 AM–3:30 PM, 6:30–11 PM", None,
              (15.2950, 73.9150), "Large garden restaurant with live music."),
        Diner("Old Goa Canteen", "Indian restaurant", 3.9, 700, "₹1–200", "8 AM–7 PM", None, (15.5015, 73.9110)),
        Diner("Colva Seaside Restaurant", "Seafood restaurant", 4.0, 950, "₹400–600", ALL_DAY, None,
              (15.2765, 73.9125)),
        Diner("Fontainhas Supper Room", "Goan restaurant", 4.4, 380, "", SUPPER, None, (15.4962, 73.8305)),
        Diner("Palolem Beach Shack", "Beach restaurant", 4.1, 560, "₹₹", "", None, (15.0105, 74.0232)),
    ],
    "Kochi": [
        Diner("Kashi Art Cafe", "Cafe", 4.4, 9700, "₹400–600", "8:30 AM–9:30 PM", None, (9.9667, 76.2427),
              "Cafe inside a small art gallery."),
        Diner("Fort House Restaurant", "Seafood restaurant", 4.2, 2300, "₹₹", "12–3 PM, 7–10:30 PM", None,
              (9.9650, 76.2470), "Waterside tables by the harbour."),
        Diner("Oceanos", "Kerala restaurant", 4.3, 3800, "₹800–1,000", LUNCH_DINNER, None, (9.9645, 76.2430),
              "Seafood cooked Kerala style."),
        Diner("Dal Roti", "North Indian restaurant", 4.4, 4200, "₹200–400", "12–3:30 PM, 6:30–10 PM", "tuesday",
              (9.9655, 76.2440), "Small spot for rolls and North Indian plates."),
        Diner("Ginger House", "Indian restaurant", 4.1, 3500, "₹₹", "9 AM–6 PM", None, (9.9585, 76.2605),
              "Riverside restaurant behind an antique shop."),
        Diner("Kayees Rahmathulla Hotel", "Biryani restaurant", 4.2, 16000, "₹200–400", ALL_DAY, "friday",
              (9.9590, 76.2550), "Known for biryani."),
        Diner("Grand Pavilion", "Kerala restaurant", 4.3, 5100, "₹1,200", LUNCH_DINNER, None, (9.9720, 76.2840),
              "Long-running dining room on MG Road."),
        Diner("Paragon", "Kerala restaurant", 4.3, 31000, "₹₹", "12 PM–12 AM", None, (10.0270, 76.3085),
              "Popular for fish curry and biryani."),
        Diner("Marine Drive Rooftop", "Multi-cuisine restaurant", 4.1, 640, "", SUPPER, None, (9.9782, 76.2765)),
        Diner("Hill Palace Road Meals", "Kerala restaurant", 4.0, 310, "₹1–200", "8 AM–9 PM", "sunday",
              (9.9525, 76.3630)),
        Diner("Cherai Beach Seafood Shack", "Seafood restaurant", 4.1, 870, "₹400–600", ALL_DAY, None,
              (10.1420, 76.1785)),
        Diner("Airport Road Kerala Meals", "Kerala restaurant", 3.9, 450, "", "", None, (10.1540, 76.3880)),
    ],
    "Dubai": [
        Diner("Al Ustad Special Kabab", "Persian restaurant", 4.5, 14000, "₹1,200", "12 PM–1 AM", None,
              (25.2620, 55.2945), "Long-running kebab house."),
        Diner("Arabian Tea House", "Emirati restaurant", 4.5, 22000, "₹2,000", "7:30 AM–11 PM", None,
              (25.2638, 55.2998), "Courtyard cafe in Al Fahidi."),
        Diner("Ravi Restaurant", "Pakistani restaurant", 4.2, 18000, "₹600–800", "5 AM–3 AM", None,
              (25.2330, 55.2760), "Simple, busy spot in Satwa."),
        Diner("Calicut Paragon", "Kerala restaurant", 4.3, 9800, "₹₹", ALL_DAY, None, (25.2470, 55.3020),
              "Kerala dishes in Karama."),
        Diner("Bu Qtair", "Seafood restaurant", 4.3, 7600, "₹₹", "12:30–3:30 PM, 6:30–11 PM", "monday",
              (25.1640, 55.2030), "Fresh fried fish near the beach."),
        Diner("Time Out Market", "Food court", 4.4, 6100, "₹₹₹", "10 AM–12 AM", None, (25.1945, 55.2765),
              "Food hall beside the Dubai Mall."),
        Diner("Marina Walk Grill", "Grill restaurant", 4.2, 900, "₹2,500", "12 PM–12 AM", None, (25.0800, 55.1400)),
        Diner("Deira Creek Kitchen", "Indian restaurant", 4.0, 620, "₹600–800", LUNCH_DINNER, None,
              (25.2690, 55.3080)),
        Diner("Palm Boardwalk Cafe", "Cafe", 4.1, 540, "", "9 AM–10 PM", None, (25.1305, 55.1175),
              "Cafe with sea views."),
        Diner("Garden Gate Cafe", "Cafe", 3.9, 330, "₹800–1,000", "9 AM–9 PM", None, (25.0605, 55.2445)),
        Diner("Creekside Supper House", "Arabic restaurant", 4.3, 410, "₹2,000", SUPPER, "sunday",
              (25.2612, 55.3012), "Dinner beside the creek."),
        Diner("Airport Road Diner", "Multi-cuisine restaurant", 3.8, 270, "₹600–800", "", None, (25.2500, 55.3550)),
    ],
}

# The weekday on which a place's hours carry Google's holiday warning.
HOLIDAY = {"Niros": "friday", "Ritz Classic": "friday", "Grand Pavilion": "friday", "Time Out Market": "friday",
           "Abhaneri Chand Baori": "friday", "Athirappilly Falls": "friday"}
HOLIDAY_NOTE = " (Christmas might affect these hours)"

# Names a search query may use for each city.
CITY_NAMES = {"Jaipur": ("jaipur",), "Goa": ("goa", "panaji", "panjim"), "Kochi": ("kochi", "cochin"), "Dubai": ("dubai",)}


def find_city(query):
    words = query.casefold()
    return next((city for city, names in CITY_NAMES.items() if any(name in words for name in names)), None)


def minutes(value):
    hour, minute = value.split(":")
    return 60 * int(hour) + int(minute)


def gps(point):
    return {"gps_coordinates": {"latitude": point[0], "longitude": point[1]}} if point else {}


def flight_group(row, origin, destination, day, cabin, fare, seats):
    def stamp(value):
        on = day + timedelta(days=1) if minutes(value) < minutes(row.departs) else day
        return f"{on.isoformat()} {value}"

    stops = [(origin, None, row.departs)] + ([row.via] if row.via else []) + [(destination, row.arrives, None)]
    legs = [{"airline": AIRLINES[number[:2]], "flight_number": number, "travel_class": cabin,
             "departure_airport": {"id": start[0], "time": stamp(start[2])},
             "arrival_airport": {"id": end[0], "time": stamp(end[1])}}
            for number, start, end in zip(row.numbers.split("+"), stops, stops[1:])]
    zones = UTC_OFFSET.get(destination, INDIA_OFFSET) - UTC_OFFSET.get(origin, INDIA_OFFSET)
    return {"price": fare * seats, "flights": legs,
            "total_duration": (minutes(row.arrives) - minutes(row.departs) - zones) % 1440}


def flights(params):
    if params["type"] != 2:
        raise ValueError("Only one-way flight searches are simulated.")
    origin, destination = params["departure_id"], params["arrival_id"]
    day = date.fromisoformat(params["outbound_date"])
    code = params.get("travel_class", 1)
    seats = params["adults"] + params.get("children", 0)
    groups = []
    for row in FLIGHTS.get((origin, destination), []):
        fare = {1: row.economy, 3: row.business}.get(code)
        if fare is None or (params.get("stops") == 1 and row.via):
            continue
        if params.get("max_price") and fare * seats > params["max_price"]:
            continue
        groups.append(flight_group(row, origin, destination, day, CABINS[code], fare, seats))
    return {"best_flights": groups[:3], "other_flights": groups[3:]}


def hotel_property(row, nights):
    price = "extracted_after_taxes_fees" if row.taxed else "extracted_lowest"
    return {"name": row.name, "description": row.about, "total_rate": {price: row.night * nights},
            "overall_rating": row.rating, "reviews": row.reviews, "amenities": list(row.amenities),
            "nearby_places": [{"name": name} for name in row.nearby],
            "check_in_time": "2:00 PM", "check_out_time": "11:00 AM",
            **({"hotel_class": f"{row.stars}-star hotel"} if row.stars else {}), **gps(row.gps)}


def hotels(params):
    city = find_city(params["q"])
    if not city:
        return {"properties": []}
    nights = (date.fromisoformat(params["check_out_date"]) - date.fromisoformat(params["check_in_date"])).days
    rows = list(HOTELS[city])
    if city == "Kochi" and "waterfall" in params["q"].casefold():
        rows = WATERFALL_HOTELS + rows
    if params.get("sort_by") == 3:
        rows = sorted(CHEAP_HOTELS[city] + rows, key=lambda row: row.night)
    return {"properties": [hotel_property(row, nights) for row in rows]}


def listing(row, city, price, about):
    """One local result. price is the text shown, or "" for none."""
    hours = dict.fromkeys((day.casefold() for day in day_name), row.hours) if row.hours else {}
    if row.closed:
        hours[row.closed] = "Closed"
    if row.name in HOLIDAY:
        hours[HOLIDAY[row.name]] += HOLIDAY_NOTE
    return {"title": row.name, "type": row.kind, "rating": row.rating, "reviews": row.reviews,
            "address": f"{row.name}, {city}", **({"operating_hours": hours} if hours else {}),
            **({"price": price} if price else {}), **({"description": about} if about else {}), **gps(row.gps)}


def ticket_text(row):
    return "" if row.ticket is None else f"₹{row.ticket:,}" if row.ticket else "Free"


def sights(params):
    query = params["q"].casefold()
    city = find_city(query)
    if not city:
        return {}
    if set(NIGHT_WORDS) & set(re.findall(r"[a-z]+?(?=life|s?\b)", query)):
        return {"local_results": [listing(row, city, ticket_text(row), ABOUT.get(row.name))
                                  for row in NIGHTLIFE.get(city, [])]}
    # Places of a kind named in the query come first, as a focused search would list them.
    return {"local_results": [listing(row, city, ticket_text(row), ABOUT.get(row.name))
                              for row in sorted(PLACES[city], key=lambda row: row.kind.casefold() not in query)]}


def day_trips(params):
    city = find_city(params["q"])
    return {"local_results": [listing(row, city, ticket_text(row), ABOUT.get(row.name))
                              for row in DAY_TRIPS.get(city, [])]}


def restaurants(params):
    words, _, place = params["q"].casefold().rpartition("restaurants in ")
    city = find_city(place)  # only the place: "goan restaurants in Kochi" is about Kochi
    wanted = words.split()
    rows = sorted(RESTAURANTS.get(city, []), key=lambda row: not any(word in row.kind.casefold() for word in wanted))
    return {"local_results": [listing(row, city, row.price, row.about) for row in rows]}


class PlanProvider:
    """Stands in for serp_search. calls holds (service, params) for every request, including failed ones.

    fail is None, "flight", "hotel", "activity", "food" or "day trips".
    ticket_prices=False lists no ticket price for any place or day trip, like real results.
    """
    ticket_prices = True

    def __init__(self, fail=None, ticket_prices=True):
        self.calls = []
        self.fail = fail
        self.ticket_prices = ticket_prices

    def search(self, params):
        # Count the request the way providers.provider.request_json does, so search limits work here too.
        remaining = searches_left.get()
        if remaining is not None:
            if remaining <= 0:
                raise ProviderError("SerpApi search limit", retryable=True)
            searches_left.set(remaining - 1)
        section, answer = {"google_flights": ("flight", flights), "google_hotels": ("hotel", hotels),
                           "google_maps": ("activity", sights), "google": ("activity", sights)}[params["engine"]]
        if params["engine"] == "google_maps":
            query = params["q"].casefold()
            if query.startswith("day trips from "):
                section, answer = "day trips", day_trips
            elif "restaurants in " in query:
                section, answer = "food", restaurants
        self.calls.append((section, dict(params)))
        if self.fail == section:
            raise ProviderError("simulated outage", retryable=True)
        found = answer(params)
        if not self.ticket_prices and section in ("activity", "day trips"):
            for row in found.get("local_results", []):
                row.pop("price", None)
        return found


@contextmanager
def simulated(provider=None):
    """Serve every search from the tables. requests is blocked. AI SDKs use httpx and are not affected."""
    provider = provider or PlanProvider()
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"ORS_API_KEY": "", "LANGCHAIN_TRACING_V2": "false",
                                                    "LANGSMITH_TRACING": "false"}))
        for section in ("flight", "hotel", "activity", "maps"):
            stack.enter_context(patch(f"providers.serp_{section}.serp_search", provider.search))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("network access")))
        yield provider


def read_payload(payload):
    """The only place that knows the payload's layout. Returns (prompt kind, the parts Script needs).

    Rows and wishes are lines that start with their name and " | ". Finished plans are {"A": lines, ...}.
    """
    def names(lines):
        return [line.split(" | ")[0].strip() for line in lines]

    def cheapest_first(lines):
        def price(line):
            found = re.search(r"₹\s*([\d,]+)", line)
            return int(found[1].replace(",", "")) if found else float("inf")
        return names(sorted(lines, key=price))

    def row_names(rows):
        rows = rows if isinstance(rows, list) else []
        return [str(row.get("name", "")) if isinstance(row, dict) else names([str(row)])[0] for row in rows]

    if "calendar" in payload:  # before "plans": the write payload holds both
        plans = payload.get("plans") or []
        calendar = payload["calendar"]
        days = []
        for number, row in enumerate(calendar if isinstance(calendar, list) else list(calendar), 1):
            if isinstance(row, dict):
                given = row.get("day", row.get("number"))
            else:
                found = re.match(r"(?:day\s*)?(\d{1,2})(?![\d-])", str(row).strip(), re.IGNORECASE)
                given = row if isinstance(row, int) else found and found[1]
            days.append(int(given) if given else number)
        return "write", {"days": days, "plans": list(plans) if isinstance(plans, dict) else row_names(plans),
                         "places": row_names(payload.get("places")), "food": row_names(payload.get("food"))}
    if "outbound" in payload:
        trip = payload["trip"]  # with no number given: as many places as the days code writes would hold
        visits = trip.get("visits_wanted") or {"relaxed": 1, "balanced": 2, "packed": 4}[trip["pace"]] * (trip["nights"] + 1)
        return "suggest", {"out": cheapest_first(payload["outbound"]), "back": cheapest_first(payload["return"]),
                           "hotels": cheapest_first(payload["hotels"]), "places": names(payload["places"]),
                           "visits": visits}
    if "plans" in payload:
        return "choose", {"plans": list(payload["plans"]), "first": payload.get("pick_first_from") or [],
                          "wishes": names(payload.get("wishes") or [])}
    return "understand", {"texts": [payload[key] for key in ("interests", "notes") if payload.get(key)]}


def default_answer(payload):
    kind, parts = read_payload(payload)
    if kind == "understand":
        return {"wishes": [{"text": value[:160]} for value in parts["texts"]]}
    if kind == "write":
        return written_days(**parts)
    if kind == "suggest":
        # Up to three plans: the cheapest flights with each of the three cheapest hotels.
        places = parts["places"][:max(1, min(40, parts["visits"]))]
        return {"plans": [{"out": parts["out"][0], "back": parts["back"][0], "hotel": hotel, "places": places}
                          for hotel in parts["hotels"][:3]]}
    order = sorted(parts["plans"], key=lambda plan: plan not in parts["first"])
    return {"order": order,
            "reviews": [{"plan": plan, "summary": "A scripted summary.",
                         "better": [], "worse": [],
                         "wishes": [{"wish": wish, "status": "cannot_confirm"} for wish in parts["wishes"]]}
                        for plan in order]}


def written_days(days, plans, places, food):
    """One entry per day, shared by every plan: up to three places in turn, lunch and dinner from the food rows."""
    spread = [places[start::len(days)][:3] for start in range(len(days))]
    meals = [{"place": name, "minutes": 60} for name in food]
    entries = []
    for index, (number, chosen) in enumerate(zip(days, spread)):
        stops = [[{"place": name, "minutes": 90}] for name in chosen] + [[], [], []]
        entries.append({"day": number, "plans": plans, "title": f"Scripted day {number}",
                        "morning": stops[0], "afternoon": stops[1], "evening": stops[2],
                        "lunch": meals[2 * index % len(meals)] if meals else None,
                        "dinner": meals[(2 * index + 1) % len(meals)] if meals else None})
    return {"days": entries,
            "why": [{"wish": "W1", "place": name, "why": "A scripted reason."} for chosen in spread for name in chosen]}


class Script:
    """A fake chat model. Prepared answers are used first, in order: a dict, a model, raw text or an exception.

    After them it answers any of the four prompts itself. payloads and bound record what it was given.
    """

    def __init__(self, *answers):
        self.answers = list(answers)
        self.payloads = []
        self.bound = []

    def bind(self, **kwargs):
        self.bound.append(kwargs)
        return self

    def invoke(self, messages):
        payload = self.payload(messages)
        self.payloads.append(payload)
        answer = self.answers.pop(0) if self.answers else default_answer(payload)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, AIMessage):
            return answer
        if isinstance(answer, BaseModel):
            answer = answer.model_dump(mode="json")
        return AIMessage(content=answer if isinstance(answer, str) else json.dumps(answer))

    @staticmethod
    def payload(messages):
        """The first human message that holds a JSON object. Later ones may be repair requests."""
        for message in messages:
            role, content = message if isinstance(message, tuple) else (message.type, message.content)
            if role in ("human", "user"):
                try:
                    value = json.loads(content)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    return value
        raise AssertionError("No JSON payload in the human message")
