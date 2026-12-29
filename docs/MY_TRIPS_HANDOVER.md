# Prompt for Astra: continue "My Trips" in Voyager

You are taking over the **My Trips** feature of Voyager, a trip-planning website. Read this file, then `AGENTS.md`, the top section of `PLAN.md`, and the files listed below. Check the code before you rely on this summary.

## How to work with me
- I am Partha, an AI/ML student. Use very simple, short language. I don't know much about backend.
- There is no budget. Use free services only, and tell me about any limit before you add it.
- Show me a plan and wait for my yes before a new feature. Commit, push or publish only when I ask, and ask again for each publish.
- My Trips is an **addition**. Do not remove or change chat, Plan my trip, Route planner, Hotels, Itinerary, Discover or Saved.
- No rules written for one city or one sentence.
- Never open or print `.env` or any API key.
- I care a lot about how pages look. Show photos and check real screenshots on phone and computer, in light and dark mode.

## Where things stand (27 December 2026)
- Project: `C:\Users\hp\Desktop\Trip_planner`, branch `voyager-5`. The release combines the My Trips work and local chat panel edits. See [Chat and trip spec](CHAT_AND_TRIP_SPEC.md).
- The [live preview](https://voyager-preview.onrender.com/trips) runs `preview/main` at `2370b2b`. The separate release checkout is `output/release-trips-20261227`. Its parent was `4f11ba1`. Unfinished chatbot work and the separate search quota change were excluded.
- **Do not touch or publish these unfinished chatbot changes:** `core/graph.py`, `core/registry.py`, `core/supervisor.py`, `docs/VOYAGER_5.md`, `tests/test_voyager5.py`, `voyager/engine.py`, `voyager/plan.py`, `voyager/prompt.py`, `voyager/tools.py`. Keep the Git stash too.
- Never commit the `.png` files in the main folder or `output/`.

## What works now
- `/trips`: photo cards grouped as Now, Coming up and Past.
- Create form: a "keep in mind" text box (saved in Notes, never sent to the AI), then Where, When and Who. When asks **only for the first day**, so a new trip has one day.
- Where: suggestions while typing, with photos, several places, or "Use what I typed".
- `/trips/{id}`: cover photo, buttons to edit place, dates and people, and the tabs Itinerary, Ideas and Notes (with a checklist).
- **Add day** and a trash icon for removing a day, with Undo. A removed day's plans go to Ideas and later plans move up a day.
- Items: place, food, stay, travel, activity, note. Add, edit, drag, move by menu, delete with Undo, planned or booked.
- When the month's SerpApi searches are finished, search pages say so and give the renewal date (`check_searches_left` in `providers/provider.py`).

## My Trips design update (local only)

The day-by-day schedule comes first. On screens wider than 820px, Ideas sits beside it. On smaller screens the same list follows the days, and the sticky Ideas tab opens it directly. The first day has a short dismissible hint. The trash icon removes a day, while the cross only hides the hint.

The cover shows the destination, date range and travelers as editable buttons. Dates show both years when the trip crosses New Year. The route drawing in `web/assets/trip-route.svg` fills in when a trip has no usable destination photo. Place suggestions still use a pin for missing photos. No storage or provider changes.

The browser test checks the first action at four widths, keyboard folding, Ideas placement, date field width, Undo across tabs and the saved message clearing on tab change. It uses a temporary test database.

## Files
**Server**
- `trips/models.py`: what a trip and an item may contain, and the limits.
- `trips/rules.py`: dates and order. Pure functions with no database: `arrange`, `by_time`, `settled`, `new_dates`, `without_day`.
- `trips/store.py`: all database reads and writes. Every query includes the account.
- `trips/api.py`: the pages, `/api/trips...` and `/api/places...`.
- `trips/places.py`: suggestions and photos. `autocomplete` is in `providers/geoapify.py`.
- `memory/migrations/005_trips.sql`: tables `voyager_trips` and `voyager_trip_items`. It runs by itself when the server starts.
- `main.py` only includes the router.

**Pages** (plain HTML, CSS and JavaScript, no framework)
- `web/trips.html`, `web/trip.html`
- `web/assets/trips.js`: helpers, dialogs, the Where/When/Who windows, the create form and the list. It shares `window.VoyagerTrips`.
- `web/assets/trip.js`: the trip page.
- `web/assets/trips.css`: styles. Colours use the site's variables, which is how dark mode works.
- Small changes: `web/index.html` and `web/assets/discover.js` (menu button), `web/assets/plan.css` (top bar on phones), `web/privacy.html`.

**Tests and practice site**
- `tests/test_my_trips.py`, `tests/test_trip_places.py`, `tests/test_searches_left.py`, `tests/trips_browser.cjs`
- `evaluation/trips_site.py`: practice site with no login page.

## How it is built, and why
- **Two tables.** Everything in a trip is an item stored as JSON, so new optional fields need no database change. `day = null` means it is an Idea.
- **Versions.** Each trip has a `revision`. Every change sends the one it saw. If it is old, the server answers 409, and the page keeps the typed text and offers "Get the newest version".
- **Safe retries.** The browser makes the ids, so repeating a create or save does not add it twice.
- **Booked items never change date by themselves.** Removing a day or changing dates tells the person first.
- **Dates and order are worked out in Python**, not in the browser.
- **Suggestions** use Geoapify for towns, states and countries together; cities only missed Kerala and Goa. Our own city list in `data/cities.json` is the backup.
- **Photos** are our own or from Wikipedia. A Wikipedia photo is used only when the article's map position is close to the place. Otherwise a pin is shown. Keep the "Photo credit" link.
- The server accepts photo links only from Wikimedia and our own folder. Text is always added with `textContent`, never as HTML.
- My Trips needs an account. It uses no AI and no SerpApi searches.

**Limits:** 50 trips per person, 300 items and 90 days per trip, 120 changes and 60 suggestion requests a minute per person.

## Run and test (Git Bash, from the project folder)
```bash
export PYTHONUTF8=1
./venv/Scripts/python.exe evaluation/trips_site.py      # then open http://127.0.0.1:8021/trips
./venv/Scripts/python.exe -B -W ignore -m unittest discover -s tests -p "test_my_trips.py"
./venv/Scripts/python.exe -B -W ignore -m unittest discover -s tests -p "test_trip_places.py"
TRIPS_SHOTS=some_folder node tests/trips_browser.cjs     # also saves screenshots
```
- Run the other test files and the five other `tests/*browser.cjs` suites before publishing. All passed on 27 December 2026. 28 tests are skipped because they need PostgreSQL.
- `tests/browser.cjs` failed once with "Transition was aborted" while other browsers were running, then passed on reruns. Run it alone if that happens.
- My computer has little memory, so don't leave servers running.

## Not done or not checked
1. All six browser suites and ten My Trips tests on local PostgreSQL passed. On Render, verified the new frontend files, health, Google sign-in availability and guest access checks. Signed-in trip edits on the hosted database remain unverified.
2. Place search and recommendation snapshots with available photos and quotes are live. Map positions remain future work.
3. SerpApi has 0 of 250 searches left until 3 January 2027, so real hotel, place and flight results can't be tested before then.
4. The Stage 1 page looked too plain, so I asked for this redesign. My feedback on the new one is still to come.

## How to publish (only after I say yes)
1. Make a clean clone of the `preview` remote and check its newest commit. If it is not `2370b2b`, look at what changed first.
2. Review the changes against that checkout, including new runtime files. The current `scripts/sync_preview.py` manifest omits `trips/` and includes unrelated chatbot modules. Leave out the unfinished chatbot files above.
3. Check for keys and private details, run the tests, commit and push to `main`. Render publishes it by itself.
4. Check `/health`, `/trips` and the steps in "Not done" point 1 on the live site.

## What comes next
The full stage list is in `PLAN.md` under "Voyager 6: My Trips".
- **Stage 2, next:** an "Add to trip" button in Hotels, Itinerary, Route planner, Discover and Plan my trip. Save a copy with photo, price, link and search date, and warn about duplicates. `web/assets/place-media.js` and `providers/place_media.py` already handle photos on those pages.
- **Stage 3:** Route planner inside chat, after the chatbot changes are finished. Each price must stay tied to its own hotel or flight.
- **Stage 4:** bookings and budget. An unknown price is never shown as free.
- **Stage 5:** map, calendar, today's plan and downloads.

**First, reply with:** what you understood, anything in the code that doesn't match this file, and your plan for the next step. Do not change any file before I say yes.
