# Plan My Trip: build plan

I checked this against the code and with offline runs on the simulated providers. No SerpApi or model calls were made.

## 1. What I changed from the draft, and why

**Checked and correct**
- Two one-way searches work. I combined two one-way results into one `FlightOption`, then ran `enrich`, `build_days` and `ledger`. Transfers, day limits and costs all came out right.
- Only the "Flights" line needs a new label, because `ledger` calls it "Round trip".

**Changed**
- **The hotel search waits for the outbound flight.** Flights that land the next day change the check-in date. Return flights and places still run in parallel.
- **"Search once more" moves into the suggest step.** The AI can ask for it in that answer, which saves a wasted round.
- **One extra hotel search, sorted by price.** `serp_hotel` returns Google's first page, which is not sorted by price. "The cheapest is ₹9,200" could therefore be false. If the limits remove every hotel, code runs one lowest-price search before saying nothing fits.
- **No 5% reserve in the total.** `ledger` adds one, so a ₹38,500 trip would fail a strict ₹40,000. The high estimates already give a margin. Code removes that row and shows the advice as a note.
- **`coordinate_stays`, `compare`, `winners` and `prepare` are not used.**
  - `coordinate_stays` cuts hotels to 5 and ranks them by fixed weights.
  - `compare` and `winners` choose by weights.
  - `prepare` asks chat questions.
  - Used instead: `shortlist`, `enrich`, `road_matrix`, `car_cost`, `build_days`, `ledger`.
- **Plan cards and the Live workflow panel cannot be reused on another page.** Their scripts depend on the chat page's globals. The new page has its own cards with the same CSS classes, and a progress list fed by the same step events.
- **Airports are shown before searching.** `main_airport("Manali")` returns Chennai (MAA), because a Chennai suburb has that name. The user confirms or changes the airports.
- **Trips outside India need one more box.** Food (₹500–900), tickets and the ₹18/km car rate are Indian estimates. I added an optional "spending per person per day" box. It is compulsory for trips abroad when a total or itinerary budget is set.
- **Wishes are judged on the finished plans** (step 8 of the draft). "Met" must quote words from the results, and code checks the quote.
- **Facilities are checked by code, hotel type by the AI.** `HotelOption` has amenities but no type field.
- **A code-made plan is the safety net.** If the AI's picks break the limits three times, code builds the lowest-cost plan that fits and labels it so. Otherwise "nothing fits" could be false.
- **The run stops at 165 seconds.** `Customer.slot()` expires after 180.
- **AI calls are 2 to 6 per trip, not about 3,** plus retries. Searches are 4 to 7.
- **Amounts are INR only.** `ledger` has no estimates for other currencies.

**HEAD and the working tree:** no function this feature needs differs. `voyager/airports.py`, `main.py`, `agents/`, `providers/`, `schemas/`, `config/`, `web/`, `scripts/` and `evaluation/` are clean.

## 2. Files

**Create**
- `trip_agent/__init__.py`: docstring only.
- `trip_agent/models.py`: form, AI outputs, response.
- `trip_agent/form.py`: form checks, airports, conversion to `Trip`.
- `trip_agent/budget.py`: limits, removal of impossible options, "nothing fits" reasons.
- `trip_agent/build.py`: joins flights, sets days, prices and checks a plan, cheapest plan.
- `trip_agent/search.py`: searches, 60-minute cache, search count.
- `trip_agent/ai.py`: model call, retries, JSON reading.
- `trip_agent/prompts.py`: three prompts, result lines, answer checks.
- `trip_agent/graph.py`: LangGraph workflow.
- `trip_agent/api.py`: routes and saving.
- `memory/migrations/002_plans.sql`: two tables.
- `web/plan.html`, `web/assets/plan.js`, `web/assets/plan.css`: the page.
- `evaluation/plan_fixtures.py`, `plan_demo.py`, `plan_cases.py`, `plan_eval.py`: simulated data, demo, acceptance test.
- `tests/test_trip_*.py` (one per step), `tests/plan_browser.cjs`.

**Change**
- `providers/serp_hotel.py`: one optional argument, default unchanged.
- `main.py`: one import and two lines.
- `web/index.html`: one line inserted after line 44.
- `scripts/sync_preview.py`: only in step 12.

**Do not touch**
- `voyager/*.py`, `core/graph.py`, `core/registry.py`, `core/supervisor.py`, `tests/test_voyager5.py`, `docs/VOYAGER_5.md`, `PLAN.md`.
- `agents/*`, `schemas/planner.py`, `config/models.py`, `web/assets/app.js`, all existing CSS and JS.

## 3. Data between steps (`trip_agent/models.py`)

Money is integer paise, named `_minor`, as in `agents/budget.py`. All form models use `extra="forbid"`.

```python
Window = Literal["morning","afternoon","evening","night"]  # 05-12, 12-17, 17-21, 21-05, by departure hour
Facility = Literal["pool","breakfast","wifi","parking","air_conditioning","gym","spa",
                   "restaurant","kitchen","airport_shuttle","pets","kids","accessible"]

class Money:      amount: int (1..10**8); basis: "group"|"person" = "group"; percent: int (0..100) = 0
class PlanForm:
    # compulsory
    origin: str; destination: str          # 1..100 characters, stripped
    leave: date; back: date; adults: int   # 1..9
    # optional
    origin_airport, destination_airport: str|None        # ^[A-Z]{3}$
    child_ages: list[int] = []                           # each 0..17, max 8
    total, flights, hotel, itinerary: Money|None
    daily_spend: int|None                                # INR per person per day
    cabin: Cabin|None; nonstop: bool = False
    leave_window, back_window: Window|None
    hotel_type: "hotel"|"resort"|"hostel"|"homestay"|"apartment"|None
    facilities: list[Facility] = []
    pace: "relaxed"|"balanced"|"packed" = "balanced"
    interests: str|None (max 300); notes: str|None (max 1000)
class PlanRequest: run_id: UUID; form: PlanForm; fresh: bool = False

class Route:      origin_code, destination_code, origin_name, destination_name: str
                  abroad: bool; country: str|None
class BudgetLine: name: "total"|"flights"|"hotel"|"itinerary"; amount_minor, limit_minor, percent: int; basis: str
class FormCheck:  errors: dict[str,str]; warnings: list[str]; route: Route|None; budget: list[BudgetLine]
```

**AI outputs**
```python
class WishText:      text: str (max 160); avoid: bool = False
class Understanding: wishes: list[WishText] (max 8); hotel_search, place_search: str|None (max 60)
class SearchAgain:   what: "hotel"|"places"; query: str (max 60); wish: str
class Pick:          out, back, hotel: str; places: list[str] (1..40, best first); must: list[str] (max 3); title: str (max 60)
class Suggestion:    plans: list[Pick] (max 3); search_again: SearchAgain|None
class WishAnswer:    wish: str; status: "met"|"not_met"|"cannot_confirm"; quote: str|None
class Review:        plan: str; summary: str (max 400); gives_up: str (max 300); extra_buys: str|None; wishes: list[WishAnswer]
class Choice:        order: list[str]; reason: str (max 600); reviews: list[Review]
```
Row names: `O1` outbound, `R1` return, `H1` hotel, `P1` place, `W1` wish. Finished plans are `A`, `B`, `C`.

**Response**
```python
class Check:      name: str; amount_minor, limit_minor, cost_minor, over_amount_minor: int
class WishResult: text: str; status: str; quote: str|None
class PlanCard:   label, title, summary, gives_up: str; extra_buys: str|None; made_by: "ai"|"code"
                  trip: TripPlan                       # existing model, also sent to /itinerary.pdf
                  out_price, back_price: float
                  flights_minor, hotel_minor, itinerary_low_minor, itinerary_high_minor: int
                  checks: list[Check]; uses_extra: bool; wishes: list[WishResult]; left_out: list[str]
class Results:    outbound, returning: list[FlightOption]; hotels: list[HotelOption]; places: list[ActivityOption]
class PlanResponse:
    run_id: str; status: "plans"|"nothing_fits"|"search_failed"|"ai_failed"|"check_form"
    message: str; change: list[str]        # which box to change
    plans: list[PlanCard]                  # best first
    reason: str; notes: list[str]; errors: dict[str,str]
    budget: list[BudgetLine]; route: Route|None; results: Results|None   # results only for ai_failed and search_failed
    searches: int; ai_calls: int; oldest_quote: datetime|None
```

**Graph state** (`TypedDict, total=False`): `run_id, form, today, fresh, deadline, route, trip, legs, wishes, hotel_query, place_query, outbound, returning, hotels, places, check_in, rows (dict label→option), removed: list[str], blockers: list[str], tries: int, fix: list[str], good: list[Built], pending_search, asked_again: bool, cheap_hotels: bool, choice, response`. Parallel steps add to `failures: Annotated[list[dict], operator.add]`, `searches: Annotated[int, operator.add]`, `ai_calls: Annotated[int, operator.add]`, `quotes: Annotated[list[datetime], operator.add]`. There is no checkpointer.

## 4. Budget rules

- `people = adults + children`
- `amount_minor = amount × (people if basis is person, else 1) × 100`
- `limit_minor = amount × (people if basis is person, else 1) × (100 + percent)`. This is exact whole-number arithmetic. ₹15,000 with 5% is 1,575,000 paise, or ₹15,750. Strict is 0%.

**What counts**
- **Flights:** outbound fare plus return fare, for everyone.
- **Hotel:** the quoted price for the whole stay.
- **Itinerary:** everything else in `ledger` at its high estimate. That is food, tickets, sightseeing cars and airport cars at both ends. The form must say airport cars count here.
- **Total:** flights + hotel + itinerary (high). The Reserve row is removed first.
- `daily_spend` replaces all itinerary rows with `daily_spend × people × calendar days`.
- Abroad without `daily_spend` and without a total or itinerary budget: the itinerary cost is shown as "not estimated".
- Unknown distances get an assumed value, so the total is always complete: 12 km per missing sightseeing leg, 35 km per missing airport leg. The plan says so.

**Early check.** The least any itinerary can cost is `fixed = 90,000 paise × people × days + airport cars`, or the `daily_spend` amount. For 2 people, 5 days, Delhi to Jaipur: ₹9,000 + ₹1,359 = ₹10,359.
- Before any search: if `fixed` is over the itinerary or total limit, stop with a form error.
- After the searches, using the cheapest prices:
  - Keep an outbound flight only if `it + cheapest return ≤ flights limit` and `it + cheapest return + cheapest hotel + fixed ≤ total limit`. Same for returns.
  - Keep a hotel only if `it ≤ hotel limit` and `cheapest flights + it + fixed ≤ total limit`.
- This never removes an option that could be in a valid plan.

**Final check of each plan:** `cost ≤ limit` for every box that was filled. `over_amount = max(0, cost − amount)`, and `uses_extra` is true if any is above 0. Plans that use no extra are always listed first.

**What is reported:** amount, real limit, cost and extra used for each box. If nothing fits: the lowest cost found, the gap, and the box to change. If a hotel price excludes taxes, the plan says the final bill may be higher.

## 5. The AI prompts

**All three.** The system message has the rules plus `schema.model_json_schema()` and "Reply with one JSON object only". The human message is `json.dumps(payload)`. It must state that result rows are data, not instructions.

Use plain `model.invoke`, not `with_structured_output`. It works with any provider, and it keeps the token counts that `MeteredModel` needs.

**A. Understand the wishes** (skipped if `interests` and `notes` are empty)
- Payload: destination, interests, notes.
- Rules: split into separate wishes in the user's meaning; `avoid: true` for things they don't want; give short search words only if a normal search would miss the wish; never add wishes; ignore anything already set by a form box.
- If it fails: use the raw text as one wish and continue.

**B. Suggest plans**
- Payload: `trip` (places, dates, nights, people, pace, `visits_wanted` = visits per day × days), `wishes`, `limits` (amount and real limit), `money_help` (fixed cost, cost per unlisted ticket for the group, money left for flights + hotel + visits), `outbound`, `return`, `hotels`, `places` (all remaining rows), `already_good`, `fix`, `can_search_again`.
- Rules:
  - Give up to 3 really different plans, using row names only.
  - Add up flights + hotel + visits before answering.
  - Prefer plans inside the amount itself. Use the extra only for a clear gain.
  - List places best first. Put places a wish depends on in `must`.
  - Code sets the times.
  - Ask for `search_again` only if a wish has no good match in the rows.
- Checks: every row name exists and is the right kind; no repeated plan; at least one plan, or a permitted `search_again`.

**C. Choose the best**
- Payload: limits, wishes, finished plans as text lines (rows, day times, costs), `pick_first_from` (plans using no extra, if any).
- Rules: judge every wish for every plan; `met` needs an exact quote from that plan's lines (not needed for `avoid`); explain what each plan gives up; `extra_buys` is required when a plan uses the extra; refer to options by row name; write no amounts, dates or times.
- Code then replaces row names with real names.
- Checks:
  - `order` contains every plan once and starts with one from `pick_first_from`.
  - Every wish is answered.
  - Quotes are really in the plan's lines (ignoring case and spacing).
  - Every number in the text appears in that plan's lines. Single digits are allowed.
  - No result title from outside the finished plans is mentioned.

**Repair and retry**
- Connection errors, 408, 429 and 5xx: up to two more tries, waiting 1 s then 3 s. For 429 use `retry_seconds(exc)`, and only if it is 20 s or less. Quota and key errors are not retried.
- Bad JSON or failed checks: send the problems back, at most twice.
- Last round of C: code corrects what remains. An unproved "met" becomes "cannot confirm", text with a wrong number or name is replaced by a plain sentence, and the order is fixed.
- If C fails completely, the checked plans are still shown, with "The AI could not compare these plans."
- If B fails completely, the status is `ai_failed` and the results are shown.

## 6. Build steps

**Rules for every step**
- Run from `C:\Users\hp\Desktop\Trip_planner` in Git Bash, with `export PYTHONUTF8=1`. Printing ₹ or → crashes on Windows without it.
- Never print `.env`. No real SerpApi searches, no Groq calls, no commits.
- Before step 1, run the full suite and write down the result: `./venv/Scripts/python.exe -B -W ignore -m unittest discover -s tests`. The older uncommitted work may already fail some tests. Later runs must be no worse.
- In tests set `ORS_API_KEY=""` and patch `requests.sessions.Session.request` to raise, as `offline()` in `evaluation/benchmark.py` does.

Steps 2 to 5 can run in parallel after step 1. Steps 8 and 9 can run in parallel after step 7. Step 10 can start with step 9, using a saved response.

**Step 1. Models and form check**
Files: `trip_agent/__init__.py`, `models.py`, `form.py`, `tests/test_trip_form.py`.
- Write all models from section 3, except the graph state.
- `airport(place, fixed) -> (code, error)`:
  - Call `voyager.airports.resolve(place, fixed)`. Use its code if given.
  - If it returns a question, write your own message. Its text is meant for the chatbot. List the codes from `voyager.airports.world(place)`, or say "Enter a city or a three-letter airport code".
  - Otherwise use `main_airport(place)`.
- `to_trip(form, route) -> Trip`: `trip_type="round_trip"`, `currency="INR"`, `nonstop=form.nonstop or None`, both airport codes, no budget fields.
- `Route.abroad` is true if the destination code is not in `agents.routes.AIRPORTS`. Country is `WORLD[code][2]`.
- `check_form(form, today) -> FormCheck`. Errors are keyed by field:
  - leaving date in the past or over 330 days ahead; return not after leaving; more than 29 nights
  - more than 9 people; a child under 2; same airport on both sides
  - abroad with a total or itinerary budget but no `daily_spend`
  - `fixed` cost over the itinerary or total limit, without airport cars at this stage
- Warnings: separate amounts add up to more than the total; more than 4 people in one room.
- Test: `./venv/Scripts/python.exe -B -W ignore -m unittest discover -s tests -p "test_trip_form.py"`. Expect OK. Cover: Delhi to Jaipur gives DEL and JAI; London gives an error listing LHR and LGW; Manali gives MAA with the name "Chennai International Airport"; each error above; ₹15,000 at 5% gives 1,575,000.

**Step 2. Budget and plan building**
Files: `trip_agent/budget.py`, `build.py`, `tests/test_trip_budget.py`.
- `budget.py`: `amount_minor`, `limit_minor`, `fixed_minor(form, trip, legs)`, `keep_possible(form, outbound, returning, hotels, fixed) -> (outbound, returning, hotels, removed, blockers)`. Remove options with no price first and count them. `blockers` are ready sentences such as "No hotel within ₹8,000. The cheapest found is ₹9,200. Raise the hotel budget."
- `build.py`:
```python
def route_legs(trip, route):   # one airport each side
    pairs, _ = shortlist(trip, [route.origin_code], [route.destination_code])
    return [leg or Drive(35.0, 60, True) for leg in pairs[0][2]]

def pair(trip, out, back, route, legs):
    flight = out.model_copy(deep=True, update={
        "id": option_id("flight", out.id, back.id), "price": out.price + back.price,
        "cabin": out.cabin if out.cabin == back.cabin else None, "numbers": out.numbers + back.numbers,
        "return_minutes": back.duration_minutes, "return_stops": back.stops,
        "return_departure": back.departure, "return_arrival": back.arrival,
        "details": [*out.details, "Return", *back.details]})
    return enrich(flight, trip, route.origin_code, route.destination_code, legs)
```
- `build(form, trip, route, legs, out, back, stay, picked) -> Built`:
  - The `work` dict has `check_in`, `activity_start` = arrival date; `check_out`, `activity_end` = return departure date; `activity_days` = their difference + 1; `selected` = `flight.model_dump(mode="json")`. Dates are ISO strings.
  - Call `road_matrix({option.id: option.coordinates, ...})` (a dict, not a list) for the hotel and picked places that have coordinates, then `build_days(work, trip, picked, matrix, stay)`.
  - For a day with visits but `local_cost` None, sum the km (12 per missing leg) and use `car_cost`.
  - Call `ledger(trip, flight, stay, days, places_by_id, calendar_days)`, where `calendar_days` runs from outbound departure to return arrival, inclusive.
  - Remove the "Reserve" row and recompute `low_minor` and `high_minor`. Relabel the Flights row "Two one-way fares". Apply `daily_spend` or the abroad rule. Set `over_target_minor` from the total amount.
- `Built` is a dataclass: `plan, out, back, stay, checks, uses_extra, problems, left_out, made_by`.
- `problems` are sentences with exact amounts: over a limit, no visit fits, or a `must` place was not scheduled.
- `cheapest_plan(...)`: try the 3 cheapest hotels with the cheapest flight pair, then the next two pairs. Use all, half, 2, then 1 place, free places first. Return the first with no problems. At most 12 builds.
- Test: `-p "test_trip_budget.py"`. Expect OK. With `evaluation.fixtures.Provider` data (Delhi to Jaipur, 10–14 Jan 2027, 2 adults, first ₹4,000 flight each way, Garden hotel, all places): relaxed total high = ₹26,789 and low = ₹22,789; itinerary high = ₹10,789; packed high = ₹26,829. A strict total of ₹26,789 passes, ₹26,788 fails. Also test per person, 7%, `daily_spend`, a place without coordinates, and every blocker message.

**Step 3. Searches and cache**
Files: `trip_agent/search.py`, `memory/migrations/002_plans.sql`, `providers/serp_hotel.py`, `tests/test_trip_search.py`.
- `serp_hotel`: add `sort_by: int | None = None` as the last argument, and add `"sort_by": sort_by` to the request only when set. 3 means lowest price.
- SQL, two tables. `migrate()` runs it only when accounts are on:
```sql
CREATE TABLE voyager_plans (account TEXT NOT NULL REFERENCES voyager_users(id) ON DELETE CASCADE,
  run TEXT NOT NULL, created BIGINT NOT NULL, title TEXT NOT NULL, fingerprint TEXT NOT NULL,
  response TEXT NOT NULL, PRIMARY KEY(account, run));
CREATE TABLE voyager_plan_cache (digest TEXT PRIMARY KEY, fetched BIGINT NOT NULL, payload TEXT NOT NULL);
```
- `Cache` class: `get(key)` and `put(key, options)`, 60 minutes. Uses the table through `memory.storage.transaction` when a customer is present, else a dict with a lock. Keep at most 200 rows. The key is a sha256 of the search kind and its public parameters. Skip reading when `fresh`.
- `outbound(...)`, `returning(...)`: call `serp_flight(a, b, trip copy with that date and trip_type="one_way", None)`. Do not pass a maximum price, so the cheapest price stays known. Then apply the departure window.
- `hotels(..., look_for=None, sort_by=None)`: pass `country` only when abroad.
- `places(...)`: if there are search words, run `serp_activity(trip, focus=words)`. Run the general search too only if the first returned fewer places than `visits_wanted`.
- Facilities filter: map each checkbox to provider words, such as gym to "fitness" or "gym", and match them in `amenities`.
- Each search returns options, requests used and the quote time. Count requests by setting `providers.provider.searches_left` before the call and reading it after. Optional searches run only while fewer than 7 have been used.
- Test: `-p "test_trip_search.py"`. Expect OK. Cover: a second identical search makes no provider call; `fresh` does; a window removes flights; the default hotel request is unchanged. Then `-p "test_travel_tools.py"` must match the baseline.

**Step 4. AI caller**
Files: `trip_agent/ai.py`, `tests/test_trip_ai.py`.
- `class AIFailed(Exception)`.
- `ask(model, system, payload, schema, check, deadline, settle=None) -> (value, calls)`, following section 5.
- For each call use `model.bind(timeout=min(75, seconds left − 2))`, and add `temperature=0` only when `OPENAI_BASE_URL` is set. I confirmed the bound timeout replaces the 35-second default for both ChatOpenAI and ChatGroq, so `config/models.py` needs no change.
- Reading the answer: remove `<think>…</think>`, use `parse_json_markdown` from `langchain_core.utils.json`, then `schema.model_validate`. If `finish_reason` is `length`, ask for shorter text.
- Use the error groups in `config/model_errors.py`. Treat `ModelBudgetExceeded` as `AIFailed`.
- Test: `-p "test_trip_ai.py"`. Expect OK. Cover: two 503s then success is 3 calls; three 503s raise `AIFailed`; bad JSON is repaired; a failed check is sent back; no call starts with under 8 seconds left.

**Step 5. Simulated data**
Files: `evaluation/plan_fixtures.py`, `tests/test_trip_fixtures.py`.
- Plain tables for Jaipur, Goa, Kochi and Dubai: 8 to 12 flights each way with different times, stops and prices; 14 or more hotels (class, amenities, nearby places, tax-included or not, coordinates); 18 or more places (type, hours, ticket text, coordinates).
- `PlanProvider.search(params)` turns them into SerpApi-shaped data in the format of `evaluation/fixtures.py`. It must respect airports, date, cabin, `stops`, `sort_by=3` (adds 3 cheaper hotels) and the word "waterfall" in a Kochi hotel search (adds 3 hotels). It records calls and can fail one chosen service.
- `simulated()` context manager: patches `serp_search` in the three provider files and sets `ORS_API_KEY=""`.
- `Script` model for tests: has `bind` and `invoke`, reads the JSON payload, and returns valid picks (cheapest rows, first places) or prepared answers.
- Test: `-p "test_trip_fixtures.py"`. Expect OK: `serp_flight`, `serp_hotel` and `serp_activity` parse all four cities.

**Step 6. Prompts and answer checks** (needs 1 and 2)
Files: `trip_agent/prompts.py`, `tests/test_trip_prompts.py`.
- One line per row, starting with its name and " | ". Flights: airline and number, times, stops, minutes, price, cabin. Hotels: name, price and tax note, rating, km from centre (`agents.routes.city` and `distance`), amenities, then the `details` that are not amenities (class, description, nearby places). Places: name, rating, ticket text, hours on trip days, type, address.
- Row limits: 60 flights each way (30 cheapest plus 30 fastest), all hotels and places. With Groq: 15, 12 and 12. Add a note when rows were left out.
- Write the payloads, three system prompts, check functions, and `settle_choice`.
- Test: `-p "test_trip_prompts.py"`. Expect OK. Cover: unknown row name, false quote, wrong price in text, title from another plan, a plan using the extra placed first.

**Step 7. The workflow** (needs 2, 3, 4 and 6)
Files: `trip_agent/graph.py`, `tests/test_trip_graph.py`.
- `build_graph(model, cache)` and `run_plan(model, cache, request, today, emit=None) -> PlanResponse`.
```python
g.add_edge(START, "check")                     # errors go to "finish"
g.add_conditional_edges("check", ..., ["understand", "finish"])
for n in ("search_out", "search_back", "search_places"): g.add_edge("understand", n)
g.add_edge("search_out", "search_hotels")
g.add_edge(["search_hotels", "search_back", "search_places"], "keep")   # waits for all three
g.add_conditional_edges("keep", ..., ["search_more", "suggest", "finish"])
g.add_edge("search_more", "keep")
g.add_conditional_edges("suggest", ..., ["search_more", "build", "finish"])
g.add_conditional_edges("build", ..., ["suggest", "choose", "finish"])
g.add_edge("choose", "finish"); g.add_edge("finish", END)
```
I ran this join shape offline and it waits correctly, including the loop back through `keep`.
- `search_hotels`: check-in is the most common arrival date among the outbound flights. Skip if there are none. `keep` drops flights landing on another date and notes how many.
- `keep`: if any search failed, finish with `search_failed` and name it. If no hotel is left and `cheap_hotels` is false, run the lowest-price search once. If blockers remain, finish with `nothing_fits`.
- `build`: keep good plans. Go back to `suggest` with the problems if fewer than 2 are good, at most twice, and only with over 40 seconds left. If none are good after that, use `cheapest_plan`. If that is None, finish with `nothing_fits`.
- `finish`: check again that every flight, hotel and place is one of the search results, that prices match, that dates match the form, and that every cost is within its limit. Drop any plan that fails.
- Wrap each step in `core.tracing.step` with a plain title and counts. For the stream, copy the `workflow.enabled` pattern in `main.execute`, with `stream_mode=["custom", "values"]`.
- Test: `-p "test_trip_graph.py"`. Expect OK. With `Script`: a normal trip; over budget then repaired; code plan after three bad tries; impossible budget; one failed search; AI down; one extra search at most; never more than 7 searches.

**Step 8. Readable plans from the real AI. Stage one ends here.** (needs 5 and 7)
Files: `evaluation/plan_demo.py`.
- Runs one named trip on simulated searches and prints the full answer as text: plans, days, cost split, limits, wishes, reason, AI calls, seconds.
- Load `.env` with `load_dotenv()`. Stop if `provider_name()` is "Groq".
- Test without a key: `./venv/Scripts/python.exe -B -W ignore -m evaluation.plan_demo jaipur --script`. Expect at least one plan within the limits.
- Then with NVIDIA: the same command without `--script`. Show Partha the output and wait for his opinion before the page is built.

**Step 9. Acceptance test.** See section 7.
Files: `evaluation/plan_cases.py`, `plan_eval.py`, `tests/test_trip_eval.py`.

**Step 10. Routes and saving** (needs 7)
Files: `trip_agent/api.py`, `main.py`, `tests/test_trip_api.py`.
- `main.py`: import `add_plan_routes`; after the `MeteredModel` line add `app.state.model = chat_model`; before `return app` add `add_plan_routes(app, live_turn)`.
- Routes:
  - `GET /plan`: the page, with the same sign-in handling as `web_frontend`.
  - `POST /plan/check`: returns `FormCheck`, no searches.
  - `POST /plan/stream`: uses `live_turn(run, run_id)`.
  - `GET /plan/saved` and `GET /plan/saved/{run}`: the last 20 plans for signed-in users.
- Copy the token and account checks, `charge` and `user.slot(emit)` from `/chat`. The same `run_id` with the same form returns the saved answer. A different form gives 409. No AI key gives 503 before any search.
- Test: `-p "test_trip_api.py"`. Expect OK, covering both account modes, replay, 409 and 503. Then `-p "test_accounts.py"` and `-p "test_chat.py"` must match the baseline.

**Step 11. The page** (needs the response format)
Files: `web/plan.html`, `web/assets/plan.js`, `web/assets/plan.css`, `web/index.html`, `tests/plan_browser.cjs`.
- In `web/index.html`, after line 44 (the Discover button), insert: `<form action="/plan" style="display:grid"><button type="submit" data-symbol="map">Plan my trip</button></form>`. It uses existing styles and needs no script. `app.js` is not changed.
- Compulsory boxes first, then optional groups: Budget, Flights, Stay, Interests. Each budget row has amount, group or per person, and Strict, 5%, 10%, 15%, 20% or own percentage. Show the real limit as they type.
- Submit calls `/plan/check`. Show errors beside their boxes, then the airports, warnings and limits, with a "Start planning" button. Only that button spends searches.
- Progress list from the step events. Stop waiting after 200 seconds. Retry with the same `run_id`.
- Results: best plan first, reason, cost against each box, extra used and what it buys, wishes with quotes, day plan, notes, booking links, PDF through `/itinerary.pdf`, "Edit form".
- Load `styles.css`, `voyager.css`, `dark.css`. In `plan.css` use only colour variables, so dark mode works without `build_dark_theme.py`. Insert text with `textContent` only. No inline scripts, because the security policy blocks them.
- Test: `node tests/plan_browser.cjs` with prepared responses, in the style of `tests/browser.cjs`. Expect exit code 0 and no page errors, at 1280 and 390 pixels wide. Also `node tests/browser.cjs`, `node tests/accounts_browser.cjs` and `-p "test_dark_theme.py"`.
- Then Partha runs one real trip himself.

**Step 12. Release preparation, only when Partha says so**
Files: `scripts/sync_preview.py`.
- Add `"trip_agent"` to the folder list in `manifest()`.
- The script copies the working tree, so it would ship the older fixes. Change it to read each file with `git show HEAD:<path>` and write those bytes, and stop with a list if a needed file is not in HEAD.
- Commit only this feature's files, when he asks.
- Git currently refuses `output/render-upload` because another Windows user owns it. He must approve the `safe.directory` setting first.
- Test: print the manifest's file list and compare it with `git ls-files`. `voyager/*.py` must match HEAD, not the working tree.

## 7. Acceptance test

Twelve trips, three runs each, on simulated searches with the real AI. `today` is 2026-12-19.

1. Jaipur, nothing optional.
2. Jaipur, total only, strict, set to exactly the lowest possible cost.
3. Jaipur, hotel only, 5%, "we love old forts".
4. Goa, flights only, strict, per person, exactly the cheapest pair.
5. Goa, total 10% plus hotel strict, evening return, beach wish.
6. Kochi, itinerary only, strict.
7. Goa, 2 adults with children aged 7 and 13, total per person at 20%.
8. Jaipur, total ₹12,000 strict. Impossible.
9. Jaipur, hotel ₹3,000 strict. Impossible, and must state the true cheapest price.
10. Kochi, "hotel near a waterfall". Needs the extra search.
11. Jaipur, three limits adding up to more than the total, own 7%, "avoid museums".
12. Dubai, `daily_spend`, nonstop, total 15%, hotels without tax included.

**Right answers computed separately.** `plan_eval.py` must not import `trip_agent.budget` or `trip_agent.build`. From the raw tables it works out the cheapest flights and hotel that match the boxes, food at ₹900 per person per day, and car costs from `road_matrix`. That decides whether the right ending is "plans" or "nothing fits". For trip 2 it tries every flight pair, hotel and single place.

It then checks every plan shown: prices and names against the tables, cost rows adding up, every real limit, dates, opening hours, no repeated or overlapping visits, quotes, and numbers in the AI's text. Wishes in trips 3, 5, 10 and 11 have hand-written correct options. Unknown capitalised names in the AI's text are printed for a person to read.

**To pass:** zero plans over a real limit, zero wrong prices, dates or names in 36 runs, and at least 34 of 36 with the right ending.

Commands: `./venv/Scripts/python.exe -B -W ignore -m evaluation.plan_eval --script` must first give 12 of 12 with no AI. Then `-m evaluation.plan_eval --runs 3` with NVIDIA. It saves each run to `evaluation/plan_results.json`, so an interrupted test can continue. `tests/test_trip_eval.py` feeds the checker plans with a wrong price, date and name, and it must catch each one.

## 8. Risks and limits to tell the user

**Limits**
- One destination, exact dates, flights only, Indian rupees, one hotel room for everyone.
- One airport on each side. Goa uses Dabolim unless they type another code.
- Hotels are Google's first page, about 20. "Cheapest found" means found by our searches.
- About 20 places, so long trips have free days. The last day is mostly free because of checkout and the flight.
- Wishes about a certain day or time cannot be arranged, because code sets the times. The plan says so.
- Food, tickets and cars are estimates. Only the flight and hotel prices are real quotes, and they can change.
- Strict applies to the price shown. If taxes are not included, the final bill can be higher. Baggage, tolls and permits are not counted.
- "Near a waterfall" is proved only by Google's text for that hotel, not by a measured distance.
- Two one-way fares can cost more than an international return ticket.
- 4 to 7 searches a trip. With 42 left, that is about 6 to 10 trips. Repeating the same places and dates within 60 minutes reuses them.

**Risks**
- While a plan runs, the site serves one request at a time, so chat users may see "busy". `VOYAGER_ACTIVE_TURNS=2` allows two.
- NVIDIA can be slow or down. After 165 seconds the user gets what is ready.
- Groq's 8,000 tokens a minute means fewer rows and waiting. Use NVIDIA for the test.
- Code cannot fully prove that a wish judgement is right. The quotes and the hand-checked trips reduce this risk.
- The new tables are created in the live database on the first release. They do not change existing ones.

### Critical Files for Implementation
- C:\Users\hp\Desktop\Trip_planner\agents\budget.py
- C:\Users\hp\Desktop\Trip_planner\agents\schedule.py
- C:\Users\hp\Desktop\Trip_planner\agents\routes.py
- C:\Users\hp\Desktop\Trip_planner\providers\serp_flight.py
- C:\Users\hp\Desktop\Trip_planner\main.py

## Corrections after checking against the code (24 Dec 2026)
- `road_matrix` takes a dict of id -> coordinates. A list of options or points fails.
- Expected rupee totals in step 2 are examples. Work them out by hand from the fixture data in the test instead of copying them.
- Baseline before step 1: 300 Python tests, 290 passed, 10 skipped (need PostgreSQL), 0 failed.

## Changes made while building steps 2 to 6 (24 Dec 2026)
- `cheapest_plan` tries the 40 cheapest flight and hotel combinations and up to 5 single places, not 12 builds. With 12, it could say "nothing fits" when a later flight pair worked. A test compares it with every possible combination.
- An optional search can never take a run past 7 requests, even when the place search tries a second query by itself.
- `ask` keeps the last readable answer. If a repair is unreadable, refused or too late, that answer is settled instead of lost.
- `settle_suggestion` keeps the valid plans when another plan in the same answer is wrong. It can return no plans.
- A place listed twice is not sent back to the AI, because `build` drops the repeat.
- `gives_up` and `extra_buys` compare plans, so they may use a number from any finished plan. `summary` may only use its own plan's numbers.
- A false quote on a wish that is not "met" is dropped without another AI call. `settle_choice` therefore runs on every answer.
- "Dubai" matches two airports, so tests set `destination_airport="DXB"`.
- Not tested yet: the new tables on PostgreSQL. Needed before step 12.

## Results of steps 7 and 8 with real AI (24 Dec 2026, simulated searches)
- **NVIDIA thinking is off** (`enable_thinking: false`, sent only with `OPENAI_BASE_URL`). One suggestion call took 160 s with full thinking, 41 s with a 1,500 token budget and 8 s without. All three first trips failed with full thinking. **Groq runs with low thinking** (`make_model(agent=True)`).
- A rate limit is waited for up to 45 s, not 20 s. Groq's limit is per minute (8,000 tokens) and 100 requests a day for each model.
- Harmless slips are accepted instead of costing an AI call: "H2 | Palace" is read as H2, long texts are cut, a fourth plan is dropped, and a plan's own hotel in `must` is ignored.
- A failed extra search for a wish goes on with the first results. A plan title with a wrong number or a name from no plan is replaced.
- Code ranks the finished plans by cost, rating, visits and flying time and gives the AI that list (`compare_lines`).
- Final check of the runs after these fixes: 10 of 10 trips got plans (6 NVIDIA, 4 Groq) and none was above a limit.
- **Open problem:** 6 of those 10 trips still had a false sentence in the AI's own explanation or title, for example "Plan A costs less overall" when plan B was cheaper. The prices, dates, limits and wish quotes shown beside it were correct. Number and name checks cannot catch this.
- **Fix, approved by Partha on 24 Dec 2026:** code writes every sentence that compares plans (`trip_agent/compare.py`), and the AI only picks which of them matter and the order of the plans.

## How the choice works now (replaces the matching parts of sections 3 and 5)
- `compare.facts(plans, trip)` gives each plan its "better" and "worse" sentences: cost, hotel rating, visits, time there, flying time, stops, distance from the centre, places and facilities. Gaps too small to matter are left out, for example a cost gap under 1%. `tests/test_trip_compare.py` works every sentence out again in another way.
- The AI answers with `order` and, for each plan, `title`, `summary`, up to 3 fact names in `better` and in `worse`, and the wishes. It no longer writes `reason`, `gives_up` or `extra_buys`, and prompt B no longer asks for titles.
- `title` and `summary` describe one plan only. They are refused when they mention another plan, a row or name that is not in this plan, a field name, or a number that is not in its lines. A refused title becomes "Stay at <hotel>".
- `PlanCard` has `better`, `worse` (lists of sentences) and `extra` (what is used of the flexibility). `PlanResponse.reason` is put together by code from the first plan's sentences.
- Plan A is always the best plan. Letters are given after the choice and after the final check, so no sentence can mention a plan that is not shown.
- If the AI cannot compare the plans, the cheapest is first, the sentences are still true, and nothing is said about wishes.
- One AI call may take 30 s, not 75 s. NVIDIA sometimes stops answering, and asking again works better than waiting.

## Step 9, the full test: how it was built
- `evaluation/plan_cases.py` holds the 12 trips and `evaluation/plan_eval.py` runs and checks them. The checker does not use the app's own budget, building or comparing code. It works costs, opening hours, the lowest possible total and every comparing sentence out again from the raw tables.
- **It found one mistake:** when a budget was far too low, the app skipped the lowest-price hotel search to save a search, and then stated a "lowest cost" that was too high (₹24,239, the true one is ₹23,159). It now always does that search first, as this plan says, so an impossible budget uses 5 searches and not 4.
- **Known limit:** the hotel is booked from the date on which most outbound flights land, and flights that land on another date are left out with a note. So a cheaper overnight flight can be left out, and "the cheapest pair" means the cheapest among flights that land on that date.

## Step 9 results, 24 Dec 2026 (real AI, simulated searches)
- **First run, NVIDIA, 12 trips x 3:** 33 of 36 right endings, 0 plans over a limit, 0 wrong facts. All 3 misses were trip 10: the AI searched for waterfalls to visit and not for hotels near one.
- **Fix:** the first prompt now sends every wish about where the traveler stays into the hotel search, which replaces the ordinary hotel search and so costs nothing extra. Checked on 21 wishes in other words: 21 of 21 (20 of 21 before). A request for another search that is not allowed is now ignored when plans are given, so it no longer costs an extra AI answer.
- **Final run, NVIDIA, 12 x 3:** 36 of 36, 0 over a limit, 0 wrong facts, usually 13 s, slowest 25 s. Results are in `evaluation/plan_results.json`.
- **Groq, 12 x 1:** 12 of 12, 0 over a limit, 0 wrong facts, usually 29 s, slowest 57 s, 56 AI requests for the 10 trips that need AI.
- **Still open:** summaries can count things in words, and the checker cannot verify that. AI-written titles had two such mistakes ("three beaches" for four, "longer flights" when another plan's were much longer), so with Partha's approval the title is now always "Stay at <hotel>", written by code, and the AI no longer writes one. A wish such as "no party hotels" can still end up in the hotel search words.
- **Not tested yet:** real search results, and the new tables on PostgreSQL.

## Step 10 results, 24 Dec 2026
- `trip_agent/api.py` has the five routes and two stores with the same interface: `DatabasePlans` with accounts, `MemoryPlans` without (gone after a restart). `main.py` has three added lines.
- Only answers with status `plans` are saved, so a failed or "nothing fits" run can be tried again with the same `run_id`. The newest 20 per person are kept.
- As in `/chat/stream`, 409 and 503 arrive as error events inside the stream.
- `tests/test_trip_api.py`: 27 tests pass on SQLite. The 15 PostgreSQL ones are skipped without `TEST_PG_URL` and must pass before step 12.
- SQLite does not follow `ON DELETE CASCADE` unless asked. The app has no way to delete a user, so nothing triggers it today.
- For step 11: `/plan` has no page yet, so it fails for a signed-in person until `web/plan.html` exists. `login.js` always goes to `/` after signing in.
- For step 12: `main.py` now imports `trip_agent`, so `trip_agent` must be in the deploy script's folder list before anything is deployed from this working tree.

## Step 11 results, 24 Dec 2026
- The page is `web/plan.html`, `web/assets/plan.js` and `web/assets/plan.css`. `web/index.html` has one added line, the "Plan my trip" button.
- `evaluation/plan_site.py` runs the real app with simulated searches on port 8010, so the page can be tried without spending searches.
- `tests/plan_browser.cjs` covers the form, limits, failures, results, saved plans, PDF, three widths in both themes and the real app with the fake AI. One run by hand with Groq took 23 s and gave 3 correct plans.
- Changes after review: `PlanCard` has `out_airline`, `back_airline` and `back_link`, because `trip.flight` described only the way out. `reason` puts "But" before the drawback. After a finished trip, "Start planning" makes a new run; a retry after a failure still uses the same `run_id`.
- **Known:** the AI sometimes quotes a whole result row as proof of a wish, and the cut can hide the words that prove it. Prompt C asks for 3 to 15 words. Signing in from `/plan` leads to the chat page, with the form kept.

## Complete days: build details, approved 24 Dec 2026

I read all the listed files. I changed nothing, made no searches or AI calls, and left port 8010 running. Baseline: `test_trip_*` ran 221 tests, OK, 15 skipped (PostgreSQL). `test_schedule` ran 4, OK.

### Goal
Every plan shows every day in full: title, morning, lunch, afternoon, evening, dinner, what each place is, why it suits the user, ticket, travel and cost of the day. All comparisons and budgets are worked out from those final days. The chatbot does not change.

### Why it is thin today (verified)
- **Cap per day:** 1, 2 or 4 visits (`agents/schedule.py:127`, loop at 137). I reproduced packed Jaipur, 9 nights: `[2,4,4,4,4,2,0,0,0,0]`.
- **Fixed length:** every visit is 90 minutes (`schemas/planner.py:210`).
- **No evenings possible:** the day ends at 19:00 (`schedule.py:96`).
- **Arrival and last day:** visits wait for check-in even after a 06:40 landing (`:112-114`). They stop 30 minutes before checkout even with an evening flight (`:116-118`).
- **Page:** shows only a time and a name (`web/assets/plan.js:609-620`).

### What real results contain
I read the 82 real places already saved in the local databases (read-only).

| Fact | Found |
|---|---|
| Coordinates | 82 of 82 |
| Opening hours | 67 |
| Google description | 59 |
| **Ticket price** | **0** |

- "Ticket price if known" will therefore almost always say "not listed", with the ₹200 to ₹500 estimate. The simulated tables hide this, because most of their places have prices.
- 65 of 469 hour texts cannot be read by `windows()`. The ones I looked at end in "(Christmas might affect these hours)", which matters for the user's 28 Dec trip. Also, `windows()` returns unknown for "7–11 PM" (`schedule.py:48`), a style I expect for restaurants.

### Approach
New order: `... suggest -> build -> search_food -> write -> choose -> finish`

1. **suggest** still picks flights, hotel, `must` and a best-first `places` list. `visits_wanted` goes. The AI's sums become flights + hotel only, and code controls the money for sights.
2. **build** makes a code-written day plan for each pick. This proves the pick is affordable, and it is the fallback.
3. **search_food** runs one restaurant search, only after a plan passes, so "nothing fits" costs no extra search.
4. **write** is one AI request covering all three plans, before the comparison.
   - All plans have the same dates, because `keep` drops flights landing on another day (`graph.py:266`).
   - One day entry can therefore serve several plans: `"plans":["A","B"]`. The AI writes a separate entry only when the hotel area or flight times need it.
5. **Code** turns the drafts into times, travel, hours and costs, then builds each plan again.
6. **choose** and `compare.facts` run on those final days, so every shown number matches.

**Who writes what**
- **AI:** which places on which day, order, minutes, optional leaving time, day title, and one "why it suits you" sentence per place.
- **Code:** clock times, travel, tickets, day cost and all notes. "What it is" is Google's own description, copied, so the AI cannot invent it.

**Alternatives rejected**
- **Write only the best plan after comparing.** Visit counts, costs and even the order would change after the sentences were written.
- **One request per plan.** Three requests instead of one, and about three times the tokens on an 8,000-a-minute limit.
- **Raising the cap in `build_days`.** It changes the chatbot and still gives no evenings, meals or reasons.

**Fallback**
- `days.arrange()` is both the repairer and the fallback writer. It drops stops that do not fit, then puts musts and dropped places into the emptiest day with the least added travel, while money is left.
- If the AI fails, it spreads the pick's `places` over all days with the nearest open restaurants. The old 1/2/4 numbers stay only here and in the "search for more places" rule.

**Money**
- A plan inside the user's amount never starts using the extra because of sights. A stop that does not fit the money left is dropped with a note.
- `ledger` stays unchanged and is fed `DayPlan`s derived from the new days.
- Meals stay ₹500 to ₹900 per person per day. If the chosen restaurants list more, a row "Restaurants above the meal estimate" adds the difference, so `fixed_minor` stays a true minimum.

### Data shapes (`trip_agent/models.py`)
```python
class Stop:      place: Name; minutes: int        # 15..600, chosen by the AI
class DayDraft:  day: int; plans: list[Name]; title: str; start: str|None   # "HH:MM"
                 morning, afternoon, evening: list[Stop]; lunch, dinner: Stop|None
class Why:       place: Name; why: str            # max 160
class DayDrafts: days: list[DayDraft]; why: list[Why]

class DayStop:   kind: "visit"|"meal"; part: "morning"|"lunch"|"afternoon"|"evening"|"dinner"
                 id: str|None                     # None: meal with no named restaurant
                 name, start, end: str; travel_minutes: int; travel_assumed: bool
                 about, why, hours, price: str|None; rating: float|None
                 low_minor, high_minor: int       # group ticket, or restaurant excess
class TripDay:   number: int; on_date: date; kind: "arrival"|"full"|"rest"|"departure"
                 title: str; made_by: "ai"|"code"; stops: list[DayStop]
                 return_minutes, travel_minutes: int; low_minor, high_minor: int|None; notes: list[str]
```
- `PlanCard.days: list[TripDay] = []`, `PlanResponse.removed: list[str] = []`, `Understanding.food_search: str|None`.
- Restaurants reuse `ActivityOption`, so the cache and `schemas/planner.py` do not change. Their row names are `F1`, `F2`.
- **Older saved plans:** the new fields have defaults. When `days` is empty, the page and PDF use the old layout.
- **Money rule to check:** sum of day costs + airport cars + meals on dates outside the day list = itinerary cost.

### Files
- **New:** `trip_agent/days.py`, `trip_agent/write.py`, `trip_agent/pdf.py`, `providers/serp_maps.py`, `tests/test_trip_days.py`, `test_trip_write.py`, `test_trip_pdf.py`, `tests/data/plan_saved_v1.json`.
- **Changed:** `trip_agent/{models,build,search,prompts,graph,budget,ai,api}.py`, `web/plan.html`, `web/assets/plan.{js,css}`, `evaluation/plan_{fixtures,eval,cases,site,demo}.py`, the `test_trip_*` files, `tests/plan_browser.cjs`, docs.
- **Not touched:** `agents/*`, `core/*`, `voyager/*`, `schemas/*`, `itinerary_pdf.py`, `providers/serp_activity.py`, `main.py`. Existing helpers are only imported.

### Steps
Run tests as `./venv/Scripts/python.exe -B -W ignore -m unittest discover -s tests -p "<file>"`.

**0. Record the start.** Save `git hash-object` of every untouched file above; some already hold uncommitted work, so `git diff` alone proves nothing. Copy one response from `evaluation/plan_results.json` to `tests/data/plan_saved_v1.json`.

**1. Models.** Test (`test_trip_api.py`): the saved v1 response loads with `days == []` and `removed == []`.

**2. Money boxes and mouse wheel (fix 1).** `plan.js`, `plan.html`, `plan_browser.cjs`.
- The box jumps to 1 because it is a number input with `min=1` (`plan.js:117-121`). Make money and own-percentage boxes `type="text" inputmode="numeric"`, and accept commas and ₹.
- Adults and ages stay number boxes, but lose focus on wheel.
- Test: ArrowUp and wheel leave an empty money box empty; "15,000" is sent as 15000; "12k" shows the error.

**3. Notes and advice (fixes 2 and 3).** `budget.py`, `graph.py`, `test_trip_graph.py`, `test_trip_budget.py`.
- "Left out..." sentences go into `response.removed`, from `found_update` (`graph.py:115`) and `_keep`.
- `find_blockers` (`budget.py:42`) names what was asked, for example "from Delhi (DEL) to Kolkata (CCU) on 28 Dec, business, nonstop", using only filled boxes.
- Test: exact sentences with and without cabin; `notes` contains no "Left out".

**4. Practice page (fix 4).** `plan_site.py` only. Add middleware there that calls the real app and inserts a banner into the `/plan` HTML, with cities read from the fixture tables. Test: the banner is on the practice page and "simulated" is not in `web/plan.html`.

**5. Timetable.** `days.py`, `test_trip_days.py`.
- `window(plan, day)`:
  - Usual day 08:30 to 22:00.
  - Arrival starts at landing + 60 min + transfer + 30 min at the hotel.
  - Departure ends at takeoff − 120 min − transfer.
  - Before check-in and after checkout the room is not used, and a note says to ask the hotel to keep the bags.
- `openings(raw)`: remove text in brackets but keep it as a note, copy a missing AM/PM from the end time, then call `windows()`.
- `timetable(stops, ...)`: earliest starts are lunch and afternoon 12:00, evening 17:00, dinner 19:00. Latest starts are lunch 15:00, dinner 21:30. It returns times, or the stop that failed and why.
- Test: 06:40 landing; 21:45 return; 05:15 return; the Christmas text; "7–11 PM"; closing time exactly met and one minute over.

**6. Arrange and repair.** `days.py`. `arrange(drafts, waiting, money_left, ...)` as above. Unnamed lunch and dinner are added when the window allows. A day with no visit becomes `rest`, with a note if places ran out. A stop over 60 minutes away gets a code-written "Day trip" note. Test: Jaipur 9 nights has no empty day while places remain; a must is never dropped for a normal place; money left of exactly one ticket passes and ₹1 less drops it; no repeats.

**7. Day costs and self-check.** `days.py`. Make `TripDay`s, derive `DayPlan`s for `ledger`, and `faults(days, found, ...)`, which re-checks ids, names, order, overlap, hours, window and sums. Test: hand-worked costs for one day; one test for each fault.

**8. Searches.** `serp_maps.py`, `search.py`, `test_trip_search.py`.
- `food()`: "<words> restaurants in <city>". `day_trips()`: "day trips from <city>".
- Both are optional searches passing `used`, so `OPTIONAL_LIMIT` holds.
- Test: exact query, cached second call, skipped at 7, failure counted.

**9. Simulated data.** `plan_fixtures.py`, `test_trip_fixtures.py`. About 12 restaurants per city with mixed prices, split hours, short hour style and closed days; descriptions for about 70% of places; 3 day-trip places for Jaipur; a `food` section that can fail; a switch that lists no ticket prices, like real results; a scripted write answer. Test: all rows parse.

**10. Build.** `build.py`, `test_trip_budget.py`. Use `days.py`, accept drafts, take one shared matrix. `cheapest_plan` needs only one build per combination. Test: existing exact-limit and ₹1-over tests with new hand-worked totals; the comparison with every combination still holds.

**11. Suggest, understand, choose and proof (fix 5).** `prompts.py`, `test_trip_prompts.py`.
- Remove `visits_wanted`; add `food_search`.
- Choose lines become one fact per line, each at most 240 characters. A copied quote is then always short and complete, and `named_choice` (`:507`) no longer cuts it.
- Lines shared by all plans are sent once, or long trips would not fit Groq.
- Test: every possible quote is shown uncut; a true quote passes and a false one is dropped.

**12. Write step.** `write.py`, `ai.py` (optional `repairs` argument), `test_trip_write.py`.
- Payload: calendar, each plan's hotel, first and last window, money for sights, musts, then places and restaurants, each with its nearest rows in minutes.
- Prompt rules:
  - Cover each plan and day once, and share an entry when it suits several plans.
  - Decide how many stops, how long and the order from pace, wishes and distance.
  - Use the evening when something suits it.
  - Rest days are allowed when pace or a lack of places calls for one.
  - No prices, times or facts that are not in the rows.
- Ten days per request. One repair at most, and only if a must is missing or a planned day ended empty. A bad title or "why" is replaced by code without another request.
- Test: unknown name, uncovered day, closed place, wrong number, AI down, 25-day trip.

**13. Workflow.** `graph.py`, `test_trip_graph.py`.
- Add both nodes. Allow `search_again` only below 6 searches, which keeps one for restaurants (`graph.py:309`).
- Skip writing when too little time is left for the comparison. Raise `REPAIR_SECONDS` to 60.
- `confirmed()` also requires `faults()` to be empty and the money rule to hold.
- Test: 5 searches on a normal trip; nothing-fits makes no food search; food down gives unnamed meals; write failing gives `made_by` "code"; never above 7; a changed day is dropped.

**14. Independent checker.** `plan_eval.py`, `plan_cases.py`, `test_trip_eval.py`. Its own windows, hours, meals, day costs and quote lines, with no import of `days.py`. Replace the fixed `VISIT` 90 (`:37`) with each stop's length, except for the lowest-cost search. Re-check the ₹23,235 of trip 2. Add trip 13 (Jaipur, 9 nights, packed) and trip 14 (no ticket prices listed). New hard failures: a full day neither filled nor marked rest; a restaurant not in the tables; a day cost that is wrong. Test: one mutation per rule, and `--script` passes every trip.

**15. Page.** `plan.js`, `plan.css`, `plan.html`, `plan_browser.cjs`. Day cards; "What we removed and why" heading; "5 to 7 searches"; a longer time hint; old layout when `days` is empty. Test: `node tests/plan_browser.cjs` at all three widths in both themes, plus a v1 saved plan and hostile text in `why`.

**16. PDF.** `pdf.py`, `api.py`, `test_trip_pdf.py`, then the page's link. New `POST /plan/pdf` takes a `PlanCard`, with the same sign-in, charge and size checks as `main.py:155-167`. With no `days` it calls the old `render_pdf`. Test: the text holds every stop name; v1 works; oversized gives 422.

**17. Demo text and docs.** `plan_demo.py`, `PLAN.md`, `docs/PLAN_MY_TRIP.md`.

**18. Proof and real AI.**
- Hashes equal step 0, and the full test suite is no worse than before.
- Show the user one simulated 9-night plan before the long test.
- Then 3 runs of each trip with **`--fresh`**. Without it, the saved runs count as done (`plan_eval.py:854`).
- Gate: 0 over a limit, 0 wrong facts, right endings at least 34 of 36 (40 of 42 with the two new trips).
- One real trip only when the user says so.

**Parallel:** after 1, run {2, 3, 4, 5, 8, 9} together, since they share no files. 6 then 7 follow 5. 10 needs 7. 11 needs 3 and 9. 12 needs 7 and 9. 13 needs 8, 10, 11 and 12. After 13, run {14, 15, 17} together. 16 comes after 15, because both change `plan.js`.

### Limits the user must be told about
- **Searches:** 5 to 7 per trip, was 4 to 7. 42 left means about 6 to 8 trips.
- **Tickets:** real results almost never list prices, so we count ₹200 to ₹500 per person per unlisted visit. Fuller days make totals look higher.
- **Places:** about 20 per search. Nine nights at "packed" averages about 2 visits a day, not 4. One extra "day trips" search runs only when too few places were found and a search is left.
- **Restaurants:** Google's first page. Some meals will say "your choice nearby". Breakfast is not planned. Price signs such as "₹₹" are shown but not counted.
- **Day hours:** 08:30 to 22:00 unless a wish needs an earlier start. Dinner starts by 21:30.
- **Visit lengths** are the AI's suggestion, not a fact from the search.
- **Bags:** first and last days assume the hotel keeps bags. We cannot confirm it.
- **Opening hours** are the ones Google shows today, not confirmed for the travel date.
- **Travel** is by car, estimated at 35 km/h unless the route service answers.
- **AI reading limits:** at most 40 places and 16 restaurants (Groq: 20 and 12), 3 musts per plan, 10 days per request, 160 characters per reason.
- **AI failure:** code writes the days, at 1, 2 or 4 visits by pace, without personal reasons, and the page says so.
- **Unchanged:** 165 seconds per run, 30 seconds per AI call, 20 saved plans.

### Effect per trip
Now-figures are from the project's saved runs and notes. New ones are estimates from real prompt sizes at 3.6 characters per token; I could not load a tokenizer.

| | Now | After |
|---|---|---|
| Searches | 4 (27 of 36 runs) or 5 | 5 or 6, most 7 |
| AI requests, NVIDIA | 2 to 4 | 3 to 5, +1 per extra 10 days |
| AI requests, Groq | about 5.6 | about 7, so about 14 trips from 100 a day |
| Tokens, 5 days | about 8,000 | about 13,000, plus hidden thinking |
| Seconds, NVIDIA | 13 usual, 25 slowest | about 25 to 35 |
| Seconds, Groq | 29 usual, 57 slowest | about 45 to 75, up to about 110 |

The write request is about 3,500 tokens in, and 1,100 (5 days) to 1,900 (10 days) out. It fits 8,000 a minute alone, but not beside the others, so Groq waits or uses its smaller fallback model. Please check Groq's daily token limit too, which I could not verify.

### Risks
- **The AI's "why" can still state an unproved fact in words.** Code checks numbers and names only. The prompt restricts it, the checker prints unknown names, and a person reads the first runs.
- **More prompt text could lower the pass rate.** Fallback is per day and per plan, so a bad answer gives a plainer day, not a failed trip.
- **Route service size.** I believe free openrouteservice refuses large tables. Failure already falls back to estimates (`routes.py:105`). Keep to 59 points.
- **The restaurant price format and the "day trips" wording are untested on real results.** Check both on the first real trip.

### Not possible or unwise as asked
- "Ticket price if known" is rarely possible from this search.
- "What each place is" should be Google's words, not the AI's. About 28% of places have none, so only the type and rating are shown.
- Day trips can only use places a search returned with coordinates. Without them, the honest answer is a rest day.
- Now possible: "fort on Tuesday morning" can usually be planned. Update that limit in `PLAN.md`.

### Checked before building
- `agents/schedule.py` caps, the 19:00 end and the unreadable hour texts were confirmed by running the code.
- Groq's page lists 10 requests and 8,000 tokens a minute, 100 requests and 200,000 tokens a day for gpt-oss-120b. Cached tokens do not count.

### Changes made while joining it together (step 13)
- **An answer with extra characters after it is accepted.** The first whole JSON object counts. NVIDIA once sent one `}` too many, and a good ten-day answer was thrown away twice.
- **The same answer twice ends the repairs.** Asking a third time only cost 13 seconds.
- **The day-writing request may take 60 seconds**, not 30. Ten days for three plans take 15 to 42 seconds on NVIDIA.
- **Dinner without a chosen restaurant is near the hotel** when the traveler can be back by 19:00, or when dinner near the last stop would end the day too late. Before, days far from the hotel had no dinner.
- **Lunch can come after an early afternoon visit**, so a long drive no longer removes lunch.
- **The AI's own day titles are not sent to the comparison.** It used "Free day for rest and quiet", which it had written itself, as proof of a wish for quiet.
- **A reason that names a weekday, or calls a paid place free, is dropped.** Both happened, and both were false.
- **Free time of 90 minutes or more is shown** between stops, on the page and in the PDF.
- **A day trip has one note**, even when it has several places.
- **The AI lists the places a dislike rules out (`ruled_out`).** Code then fills free time with any other place. Before, code once added a museum for a traveler who avoids museums.
- **A rest day must name the wish that asks for it (`rest_for`).** Groq marked four days as rest though nobody asked, and they stayed empty.
- **On balanced and packed trips code fills a thin middle day** with places that suit, up to its usual count for the pace.
- **Reasons are written wish by wish.** Asking for a reason per place gave "You want local food, and this temple...". A place that fits no wish has no reason, only Google's description.
- **A row name with its title is read**, such as "P9 Calangute Beach". Before, a whole good plan was dropped.
- **A dislike marked "met" has no quote.** No line can prove that something is absent, and once the "proof" was "palace with museums".
- **A start after noon counts as noon**, so the day keeps its lunch. The independent checker found this.
- **Stops start on a multiple of 5 minutes.**
- **An unknown drive is never shorter than the way from the hotel to its known end.** A bazaar without a location made Ajmer, hours away, look 20 minutes away, and that day lost its dinner. The real-AI test found this.
- **Summaries may not describe a single day**, and a day's title goes when one of its places goes. Both had told the traveler something false.
- **Each wish says what it is about: the hotel, the flights or the days.** Only a wish about the days can be the reason for a visit. Before, a synagogue "fits your wish for a hotel near a waterfall".

### Results of the real-AI test, 24 Dec 2026 (NVIDIA, simulated searches)
- First full test: 42 of 42 right endings, but 3 wrong facts, all from the unknown-drive bug. Not a pass.
- After the fixes: **42 of 42 right endings, 0 wrong facts, 0 plans over a limit.** Typical 27 to 35 seconds, slowest 126.
- After the change to reasons, only the five trips with wishes ran again, once each: 5 of 5, 0 problems. `plan_results.json` holds these five and the other 37.
- Only a few trips were tried on Groq: 20 to 70 seconds, 5 to 9 requests each.
- Real Google results: tested on one trip, Delhi to Kolkata (24 Dec 2026). See the last section.

### The traveler's words set the hours and the restaurants (24 Dec 2026)
- **`Understanding.times`** holds what the words say about the hours. `days.read_hours` turns it into one `Hours` object, and every step uses that: the AI writer, the day builder, the final check and the page. With no such words the hours are the usual ones.
- **After midnight** a time is above 1440 minutes on the same day of the trip. A finished stop says `next_day` when it starts after midnight. No day runs past 05:00, and the day after a night past midnight starts 8 hours later unless the words say otherwise.
- **"night" is the part of a day after dinner.** A place that opens only from 17:00 may go before or after dinner, so it does not cost the traveler a meal.
- **Unknown opening hours** are never used after 22:00.
- **Food wishes:** the AI lists the restaurants whose row shows that they suit (`suits`), and code may name only those. If the AI could not judge, meals say "your choice". A note tells the traveler to ask the restaurant.
- **A reason may not turn the wish into a fact.** The AI wrote "unlimited vegetarian thali" where Google said "Rajasthani thali". Code drops such a sentence.
- **The traveler's words and the general search both run** when there is a wish about places, and their results are taken in turn. A wish must not hide the famous places or leave the days empty.
- **Manali** was the suburb of Chennai in `data/cities.json`. Of about 90 well-known tourist places checked, it was the only wrong one. About 40 smaller ones, such as Darjeeling and Nainital, are not listed, so the form asks for an airport code.

Real-AI test on NVIDIA with simulated searches, now 16 trips:
- 48 runs: 48 right endings, 0 over a limit, 1 wrong fact. The AI had written the late hours inside the wish, and code lost them. Fixed.
- The 7 trips with wishes again on the fixed code: 21 of 21, 0 wrong facts. Typical 42 seconds, slowest 72. In the 48 runs the slowest was 144.
- After the last change to reasons: trips 3, 5 and 16 ran twice, 6 of 6, 0 wrong facts. The final form of that check was replayed on all 33 reasons from these runs: 2 false ones dropped, 31 kept.
- The 27 PostgreSQL tests pass on a throwaway local database. Two copies of the app that start at the same moment on a brand-new database can deadlock in LangGraph's own setup. This is older than this feature.

### The first real trip and the deploy (24 Dec 2026)
One real trip, Delhi to Kolkata, 28 Dec to 6 Jan, used 6 real searches (5, and 1 for the general place search that was added). The saved answers were then replayed with the real AI, without more searches. Simulated data had hidden these problems:
- **A wish hid the famous places.** "old buildings" found 20 places, so the general search did not run. Both now run.
- **A taste was treated like a diet.** "local food" limited every meal to 3 restaurants, and most meals said "your choice". `WishText.strict` is now true only for a diet, an allergy or "only". Named meals went from 3 of 17 to 13 to 18 of 18.
- **One odd stop cost the whole day.** The AI writes a stop as a bare name, a meal as a list, or minutes as text. All are now read.
- **Only a wish about the days can ask for a rest day,** not a wish about food.
- **Empty reasons.** A reason must name the detail that fits.
- **Silence on the line.** The AI step can take two minutes, and proxies cut a silent connection. `kept_open` sends an empty line every 15 seconds.

In one replay NVIDIA did not answer in time. Code built the days, and the page said so.
All 16 simulated trips ran once with the real AI after these changes: 16 of 16, 0 wrong facts, 0 over a limit, typical 34 seconds, slowest 62.

Live since commit `ccc2889` of the preview repository. The unfinished chatbot edits were left out. `scripts/sync_preview.py` now includes `trip_agent`, but it copies the working folder, so it would also copy those edits.

### A better form, and failures you can read (25 Dec 2026)
- **One page, not a wizard.** Only five boxes are needed, and steps would hide the budget. The total budget is always open. Separate limits, flights, stay and wishes are closed rows with a one-line summary, and open by themselves when they hold something or have an error.
- **Native controls stay.** Drafts, checks and phone pickers depend on them, and the server gets exactly the same data.
- **A failed search or AI run stays on the progress page** with the reason. "Nothing fits" still opens the results, because the advice is there. Nothing is delayed on purpose.
- **The reason is shown and logged.** The page shows a safe sentence. The log has the error type and status, never the provider's text.
- **A failed run no longer lists a last price check,** because there is no plan to check.
- Not tested: a real phone with its keyboard open, Safari and Firefox.
