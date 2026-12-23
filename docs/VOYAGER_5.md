# Voyager 5: conversational trip planning

Select it with `VOYAGER_ENGINE=v5`. The traveler chats; one agent asks for what is missing, searches only the services requested and keeps a live Trip Plan. Earlier engines stay available for comparison.

## Division of work

The model interprets messages, chooses what to ask, which tools to call and writes the reply. Python keeps the confirmed facts, decides what is missing or contradictory, builds every provider request, checks dates and does the arithmetic.

## A turn

1. The context holds the system prompt ([voyager/prompt.py](../voyager/prompt.py)), the last eight messages and a compact `TRIP_PLAN` summary: scope, confirmed brief, derived dates, results, selections and missing questions.
2. The agent runs the existing bounded tool loop (`core/graph.py`): at most eight model rounds and twelve tool calls.
3. Tools in [voyager/tools.py](../voyager/tools.py):
   - `update_brief` saves stated facts and scope. Each field cites the traveler's own words in `quotes`. Changing a confirmed value needs words from the latest message, so an old message cannot undo a correction. A calendar date needs its day number in the quote, and a month or year written beside it must match. A day and month without a year means the next one. Phrases like "next Friday" arrive as an anchor, unit and value, and code does the arithmetic. Counts written as digits (budget, nights, days, rooms) must appear in the quote. Lasting wishes go in `notes`. A field without support is skipped and reported while the rest are saved, and the model must never ask the traveler for their wording.
   - `search_travel` takes only service names. Requests are built from the brief, so dates, party and currency agree across services. Missing details stop it before any provider call. `departure_dates` compares flight dates without confirming one.
   - `query_results` and `present_results` filter and show saved quotes.
   - `choose_option` locks a flight or stay. Choosing a flight from a date comparison confirms that date.
   - `plan_itinerary` builds the day plan around the chosen flight and stay. Skips, must-sees and pace reuse the saved places.
   - `estimate_budget` compares complete plans when flights, stays and places exist, otherwise totals the chosen or cheapest quotes.
   - `resolve_dates` looks up a date to tell the traveler.
4. After the loop, code checks the reply. Every money amount must match a tool result, a traveler's number, or a simple split, sum or difference of them, within 3% for rounding. Otherwise the model gets one rewrite. If an amount still fails, a caution is added. A budgeted complete trip always gets its plan comparison, even if the model skipped `estimate_budget`.
5. The reply, cards and the updated plan return to the browser. New search results display even if the model forgets to present them.

## The Trip Plan

[voyager/plan.py](../voyager/plan.py) stores one `TripPlan` per chat in the LangGraph checkpoint.

- **Flexible scope.** `missing()` only checks the services in scope. An airport code counts as the origin, and with flights the stay starts on the flight date, so only that date is asked. A flight-only chat never asks about hotels. Adding a hotel later reuses the same dates.
- **Dependencies.** `DEPENDS` lists what each fact affects, such as destination → airport, country and itinerary edits. `ALTERNATIVES` lists ways to state the trip end (checkout, return date, nights, days). Stating one replaces the others.
- **Assumptions.** Readings the traveler did not state outright, such as an assumed return flight, days read as nights, a computed relative date or a numeric date's day-month order, appear under "Please check" in the panel and in search results.
- **Staleness.** Each result keeps the request it answered. A changed fact marks it stale, drops the selection and blocks itinerary or cost work until a new search. Pace and itinerary edits never search.
- **Direction.** Flights asked together with a stay of known length are round trips. Adding a stay to a one-way search keeps it one way unless the traveler says otherwise.
- **Currency.** INR for Indian origins. Otherwise the agent asks.

The panel (`web/assets/tripplan.js`) shows only sections in scope, selections, the day plan, the estimate and open questions. It sits beside the chat on wide screens and collapses above it on narrow ones.

## Airports

India keeps its directory with nearby-airport comparison, and former names such as Gurgaon or Pondicherry map to it. Other cities use [data/world_airports.json](../data/world_airports.json) (OurAirports, large and medium airports with scheduled service), matched by city, keyword or the airport's own name, so Milan finds Malpensa. A city with several airports produces a question instead of a guess. A place with no listed airport asks the model to suggest the nearest one and confirm it with the traveler. Rebuild with `scripts/build_world_airports.py`.

## Limits

- The quote and date checks prove provenance, not interpretation. The model can still misread a message, for example counting "me, my wife and 3 friends" wrongly.
- A month written in another language ("9 janvier") is not checked, only the day. "From 9 to 12 Jan" allows either day for the departure. The panel shows the saved dates.
- The reply check covers money amounts only, not times or counts, and allows 3% for rounding.
- Itinerary edits work by place name. Moving a place to a particular day is not supported.
- Hotel quotes cover one room. Multi-room totals still need checking with the hotel.
- The plan lives in the checkpoint, not its own table.

## Testing

- Offline: `venv\Scripts\python.exe -B -m unittest discover -s tests -p test_voyager5.py`.
- Live model with simulated travel providers (uses model quota): `venv\Scripts\python.exe -B -m evaluation.v5_chat --case flight|stay|trip|vague`.
- Simulated travelers with hidden goals, corrections and Hinglish (uses model quota for both sides): `venv\Scripts\python.exe -B -m evaluation.v5_simulate [--only NAME ...]`.
