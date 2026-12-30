# Voyager 5: conversational trip planning

Select it with `VOYAGER_ENGINE=v5`. The traveler chats; one agent asks for what is missing, searches only the services requested and keeps a live Trip Plan. Earlier engines stay available for comparison.

## Division of work

The model judges, code fetches facts. The model interprets messages in any language, chooses what to ask and search, reads the results, searches again in its own words when they do not fit, and writes the reply. Python keeps the trip notes, builds provider requests, does calendar and money arithmetic and checks that the reply only states real options and amounts.

**Rule for changes:** do not add a field, branch or phrase pattern for one kind of request. Improve the prompt, the model or what the model can see. New code must also help with a request nobody has thought of yet.

## A turn

1. The context holds the system prompt ([voyager/prompt.py](../voyager/prompt.py)), the last eight messages and a compact `TRIP_PLAN` summary: scope, confirmed brief, derived dates, results, selections and missing questions.
2. The agent runs the existing bounded tool loop (`core/graph.py`): at most eight model rounds and twelve tool calls. The last round has no tools, so the model must answer with what was found (`always_answers` on the registry).
3. Tools in [voyager/tools.py](../voyager/tools.py):
   - `update_brief` saves what the model understood and reports each change as old -> new. Relative dates arrive as a reference, unit and value, and code does the arithmetic. A past date moves to its next occurrence. An unusable value is reported and the rest are saved. Any wish without a field goes in `notes`, in the traveler's words. **Guesses are never saved.** The model lists details the traveler did not give in `guessed`, and code refuses them for the rest of the message. If the model fills a gap that `update_brief` just reported, without a new message from the traveler, code questions it once.
   - `search_travel` builds requests from the notes, so dates, party and currency agree across services. Any missing detail for the services in scope stops it before any provider call. `departure_dates` compares any set of days from each city's main airport, without confirming one. Code checks as many as the lookups allow, in the order given, and names the rest. Days already saved are free, so the same search continues where it stopped, and saved prices are rechecked only once every day has been checked. A day that does not fit the other trip dates is named, not dropped. A comparison searches flights only: stays and visits wait for the chosen day. `look_for` carries the model's own search words for stays or things to do.
   - `query_results` and `present_results` filter and show saved quotes.
   - `choose_option` locks a flight or stay. Choosing a flight from a date comparison confirms that date. Positions count within the saved day once there is one. Once a date is saved, a flight on another day is refused.
   - `plan_itinerary` builds the day plan around the chosen flight and stay. Skips, must-sees and pace reuse the saved places.
   - `estimate_budget` compares complete plans when flights, stays and places exist, otherwise totals the chosen or cheapest quotes.
4. After the loop, code checks the reply. Every money amount must match a tool result, a traveler's number, or a simple split or flight-plus-stay sum of them. A figure may differ only by its own rounding. Bold text is reserved for option names, and each must be an option that was found. Otherwise the model gets one rewrite with the same results in view. If a claim still fails, a caution is added. A budgeted complete trip always gets its plan comparison, even if the model skipped `estimate_budget`.
5. The reply, cards and the updated plan return to the browser. New search results display even if the model forgets to present them.

## The Trip Plan

[voyager/plan.py](../voyager/plan.py) stores one `TripPlan` per chat in the LangGraph checkpoint.

- **Flexible scope.** `missing()` only checks the services in scope and lists every gap at once, with one question for the length of the trip. An airport code counts as the origin, and with flights the stay starts on the flight date, so only that date is asked. A flight-only chat never asks about hotels. Adding a hotel later reuses the same dates.
- **One day or a span.** When several days would suit the traveler, `earliest_departure` and `latest_departure` hold the first and last of them. That answers the date question, survives follow-up messages, and a search compares the days between. Saving one day clears the span. A stay that starts on the flight day has no date of its own, so it moves with the flight.
- **Dependencies.** `DEPENDS` lists what each fact affects, such as destination → airport, country and itinerary edits. `ALTERNATIVES` lists ways to state the trip end (checkout, return date, nights, days). Stating one replaces the others.
- **Assumptions.** Readings the traveler did not state outright, such as an assumed return flight, days read as nights, one adult, a computed date or the days a comparison checked, appear under "Please check" in the panel and in search results.
- **Staleness.** Each result keeps the request it answered. A changed fact marks it stale, drops the selection and blocks itinerary or cost work until a new search. Pace and itinerary edits never search.
- **Compared days.** A comparison stores one entry per day with its request, dataset and lowest fare. `saved_search()` returns the entry that fits the current facts, so saving a compared day reuses its quotes and any other day counts as stale. Code writes the days checked, their lowest fares and the days not checked on the flight cards.
- **Direction.** Flights asked together with a stay of known length are round trips. Adding a stay to a one-way search keeps it one way unless the traveler says otherwise.
- **Currency.** INR for Indian origins. Otherwise the agent asks.

The panel (`web/assets/tripplan.js`) shows only sections in scope, selections, the day plan, the estimate and open questions. It sits beside the chat on wide screens and collapses above it on narrow ones.

## Airports

India keeps its directory with nearby-airport comparison, and former names such as Gurgaon or Pondicherry map to it. Other cities use [data/world_airports.json](../data/world_airports.json) (OurAirports, large and medium airports with scheduled service), matched by city, keyword or the airport's own name, so Milan finds Malpensa. A city with several airports produces a question instead of a guess. A place with no listed airport asks the model to suggest the nearest one and confirm it with the traveler. Rebuild with `scripts/build_world_airports.py`.

## Limits

- Facts depend on the model reading the message correctly. A misread date, count or wish is saved, and the model can fail to mark a guess in its first save, so replies state the dates and the panel shows the notes.
- Per message: 6 flight, 2 stay and 2 things-to-do lookups, 8 model rounds and 12 tool calls. A compared return trip uses two lookups a day, so at most 3 days.
- The model reads a preview, not every result. The demo default is at most 6 rows per service (`TOOL_RESULT_LIMIT=12` across a search). Set `TOOL_RESULT_LIMIT=0` and `TOOL_RESULT_CHARS=16000` to show every result. That needs a larger Groq token limit than the free 8,000 a minute.
- The reply check covers money amounts and bold names, not times, counts or opinions.
- Itinerary edits work by place name. Moving a place to a particular day is not supported.
- Hotel quotes cover one room. Multi-room totals still need checking with the hotel.
- The plan lives in the checkpoint, not its own table.

## Testing

- Offline: `venv\Scripts\python.exe -B -m unittest discover -s tests -p test_voyager5.py`.
- Live model with simulated travel providers (uses model quota): `venv\Scripts\python.exe -B -m evaluation.v5_chat --case flight|stay|trip|vague`.
- Simulated travelers with hidden goals, corrections and Hinglish (uses model quota for both sides): `venv\Scripts\python.exe -B -m evaluation.v5_simulate [--only NAME ...]`.
