# Route planner

`/travel` takes a start, a destination, a date and people, and shows up to 5 complete door-to-door routes, sorted by total price. A route
is any mix of cabs with 1 to 3 trains and flights, or a cab alone. No route shape, city or train is written in the code: a search finds
them. Built 25 December 2026. The approved plans are at the end of `PLAN.md`; part 2 is the general search.

## How a run works
1. `places.py`: the typed text becomes a point (Geoapify). Several matches: the traveler picks.
2. `network.py`: a map of 7,218 stations and 116 airports, with old trains, possible flights and cabs as lines. A round-based search (RAPTOR
   style, numpy) finds the best path by price + value of time, for 4 values of time from "cheap" to "fast". All prices and times here are
   guesses that only decide what to check.
3. `search.py`: asks RailCore and Google about the rides of those paths, the rarest train first, and searches again with the answers.
   A train that does not run that day is dropped at all its stops. One that is slower or dearer than guessed counts as such at all its stops.
   If a path relies on a train without a confirmed seat, it searches once more with confirmed ones only.
4. `run.py`: measures the roads still needed (Geoapify), asks a missing fare, and builds the answer.
5. `combine.py`: joins every combination of the real trains and flights, checks and chooses. `costs.py` prices. Every limit is in `limits.py`.

While it runs, the page shows one card with four stages: Roads, Possible routes, Live trains and flights, Comparing prices. It is built
only from the run's events: their `kind` picks the stage, and each live search shows its two stations or airports and how many it found.

## Decisions
- No AI. All input is form boxes, and joining, adding and sorting must be exact.
- A cancelled train still comes with a fare, so its status is checked before its price.
- The cab goes to each train's own station, which can differ from the one asked for.
- Totals are ranges, sorted by the higher end. An unknown price is listed apart, never as zero.
- A waiting-list seat is shown with a warning and never pushes out a route with a seat.
- A route is removed when another with the same mix, or with fewer trains and flights, is no worse in price, time, seats and night cab.
  The cheapest and the fastest confirmed routes and the cheapest without a night cab are always shown; otherwise at most 2 of the same mix.
- Changing to the next train or flight leaves extra time for a late one: 90 minutes after a train, 60 after a flight. Tickets are separate,
  and the page says so.
- Old data never decides what is shown: trains of 2016 (datameet) and flight pairs of June 2014 (OpenFlights) only say where to look.
- Typed addresses go only to Geoapify. They are not saved, logged or shown in steps. Road requests use points rounded to about 100 m.

## Limits
- India, one way, up to 9 people, at most 3 trains and flights. No buses.
- At most 6 RailCore requests a run (trains, station lookups and fares together) and 2 flight searches. Free plans: RailCore 500 a month and
  100 a day, so at least 83 runs a month and 16 a day; SerpApi 250 a month (shared); Geoapify 3,000 credits a day.
- RailCore is unofficial and its free plan is for personal projects. Fares look per person but its docs do not say so. Seats are not live.
- With so few live requests a good route can be missed, above all one with a train newer than 2016. The page says when ideas were left unchecked.
- Two tickets on the same train are not offered.
- Cab prices are estimates. Mountain drives can take longer than shown.

## Setup and checks
Keys: `RAILCORE_API_KEY`, `GEOAPIFY_API_KEY`, and the existing `SERP_API_KEY`.

- `python -m evaluation.plan_site --script`, then `/travel`: practice page with invented places, no keys used.
- `python -m evaluation.travel_eval`: recalculates every route on invented maps without using the app's own rules.
- `python -m unittest discover -s tests -p "test_travel_*.py"` and `node tests/travel_browser.cjs`.
- `python -m scripts.capture_travel --date ... --later ...`: 4 real requests, to see whether the services changed.
