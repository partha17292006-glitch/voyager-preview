# My Trips: new form, place suggestions and add/remove days

**Goal:** make My Trips work like your three pictures, in Voyager's own green style, in light and dark mode. It stays a new feature only: nothing else in Voyager is removed. The full Voyager 6 plan stays in `PLAN.md`, and Stage 2 ("Add to trip") comes after this.

## 1. Create a trip (picture 1)
- Heading: "What should I keep in mind for this trip, (username)?"
- A big text box, up to 2,000 letters, with a counter. It is optional and is saved in the trip's Notes. The AI does not read it.
- Three rows: **Where**, **When**, **Who**. Each opens its own small window with a Save button, then shows the answer in the row.
- **When asks only for the first day.** There is no end date.
- Create works once Where and When are filled. Who starts at 1 adult.
- *Test: phone and computer, keyboard only, missing answers, closing halfway keeps what was typed.*

## 2. Place suggestions while typing (picture 2)
- After 2 letters and a short pause (about a third of a second), show up to 5 places from the whole world, with the typed part in bold.
- Names come from Geoapify's city suggestions, which we already have a key for. **Why:** it is free, needs no SerpApi search, and asking for cities avoids answers like "Delhi Police Training College".
- Our own city list is used too, so a known Indian city still appears if Geoapify misses it or is down.
- **Small photo:** use our own photo if we have one, otherwise Wikipedia's photo for that exact place (free, with credit). If the place doesn't match for certain, show a pin icon, never a wrong photo.
- "Use what I typed" is always there. You can add more than one place.
- Old answers never replace newer ones, and repeated words are remembered to save requests.
- *Test: delhi, new york, spelling mistakes, no answer, no internet, slow answers.*

## 3. Add and remove days
- A new trip starts with **Day 1** only.
- **+ Add day** under the last day adds the next date. It works again and again, up to 90 days.
- Each day has a **✕**. An empty day goes at once, with Undo.
- If a day has plans, they go to Ideas and the page says so. The days after it move up by one.
- **Booked things never change date by themselves.** If the day has something booked, the page asks you first.
- The last remaining day can't be removed.
- Changing the first day moves all planned days with it. It shows what will move first, as now.
- Dates are worked out in Python, in `trips/rules.py`. *Test: first, middle and last day, month end, leap year, booked stays, Undo, two tabs open.*

## 4. The trip page (picture 3)
- Top bar with three buttons you can press to edit: place, dates, people.
- Tabs: **Itinerary**, **Ideas**, **Notes** (with the checklist).
- Itinerary shows an Ideas row with a big **+ Add** card, then "Itinerary, 3 days", then each day. Ideas and days can be opened and closed.
- An empty trip shows "Start shaping your trip" with a ✕ to hide it.
- Each day has a **+ Add** button. Dragging, the ⋮ menu, Undo and autosave stay as they are.

## Left out for now, and why
- **Bookings, Calendar and Map tabs:** they come in Stages 4 and 5. An empty tab would look broken.
- **Invite friends:** needs shared trips and permissions, so it is a separate feature.
- **Microphone:** a phone's keyboard already has one.

## Files and safety
- Change `trips/`, `web/trips.html`, `web/trip.html`, `trips.js`, `trip.js`, `trips.css`, `providers/geoapify.py`, the tests and the privacy page. The Route planner's place search stays exactly the same.
- No new database table is needed. The practice trips already saved will still open.

## Limits and risks (please approve)
- Suggestions use the same free Geoapify allowance as the Route planner. I suggest at most 60 suggestion requests a minute for each person. If it runs out, people can still type the place themselves.
- Place names go to Geoapify, and the chosen suggestions' names go to Wikipedia for photos. The person's name and notes are never sent. I will write this on the privacy page.
- Trips can be anywhere, but Hotels, Itinerary and Route planner still search India only.

## Order of work
1. Days: add and remove, with tests.
2. Place suggestions and photos, with tests.
3. New form and trip page, checked in a real browser on phone and computer.
4. Run all tests, save in Git on your computer, and open the practice site for you. Nothing is published until you say deploy.

## Progress
- **27 December 2026: done on this computer, not published.** Suggestions ask for towns and states together (`trips/places.py`), because asking for cities only missed Kerala and Goa.
- Removing a day has Undo through `/days/put-back`. Not yet run on PostgreSQL.

---

# Voyager 6: My Trips

**Goal:** a person keeps their whole trip in Voyager: days, places, travel, bookings, costs and notes. It takes the best of the Astra plan and leaves out what is already built or can't run for free.

**Why this order:** My Trips needs no AI and no SerpApi searches, so it works even when both run out. Each stage is useful alone. We test it, you look at it, and it goes live only when you say yes. You can stop after any stage.

## Rules for every stage
- **My Trips is a new feature only. Nothing is removed from Voyager:** chat, Plan my trip, Route planner, Hotels, Itinerary, Discover and Saved all stay.
- The AI only suggests. Only the user changes their trip.
- "Planned" becomes "Booked" only when the user says so.
- An unknown price is shown as unknown, never as free.
- Nothing is deleted silently. Dates, costs and clashes are worked out in Python.
- No rules written for one city or one sentence. Old pages and saved plans keep working.

## Stage 0: Safe start
1. Compare this folder with the live version (`4f11ba1`). Commit finished work and keep the unfinished chatbot changes separate. *Test: all Python and five browser suites pass.*
2. Before a hotel, place or flight search, ask SerpApi how many searches are left (this check is free). At 0, say "Our free searches for this month are finished" with the renewal date. *Test: pretend 0 left; no search is sent.*

## Stage 1: Small My Trips (the main new feature)
3. Add two tables, `voyager_trips` and `voyager_trip_items`. Everything in a trip is an item: place, stay, travel, note or expense. An item with no day is an Idea. *Why: Astra's 17 tables do the same job with far more code.*
4. Add a `trips/` folder: `models.py`, `store.py`, `rules.py`, `api.py`. Every request checks the owner. *Test: another account gets "not found" everywhere.*
5. My Trips page `/trips`: Current, Upcoming and Past; create, rename, copy, delete. Creating asks only for destination, dates and people. *Test: same-day trip, leap year, wrong dates.*
6. Trip page `/trip`: day sections and Ideas. Add, edit, move (drag or menu), delete with Undo. Notes and a checklist. *Test: phone, dark mode, keyboard.*
7. Save automatically. If the trip was changed on another device, keep the typed text and offer a reload. A retry never adds twice. *Test: two tabs.*
8. Changing dates shows what will move first. Items outside the new dates go to Ideas; booked items need a choice.
9. Add "My trips" to the left menu, and update the privacy page.

## Stage 2: "Add to trip" everywhere
10. One shared button and window: choose a trip, then a day or Ideas. Use it in Hotels, Itinerary, Route planner, Discover and Plan my trip.
11. Save a copy of the result with its photo link, price, website and search date, so it stays after the search is gone. Check links and photo addresses on the server.
12. A route is added as connected parts; a night train shows on both days but is counted once. A full plan shows a preview first. Warn about duplicates. *Test: add each type twice.*

## Stage 3: Route planner inside chat
13. Finish or drop the waiting chatbot changes first, because they touch the same files.
14. Tie every price in a chat answer to its own hotel, flight or route, so the AI can't mix them up. *Test: two hotels with swapped prices are caught.*
15. Add one tool, `find_routes`, that uses the existing Route planner code. If a place is unclear ("Meghalaya"), the AI asks which town before searching. "Which is fastest?" reuses old results. *Test: different wordings, Hinglish, spelling mistakes.*
16. Show route cards with "Add to trip" in chat.

## Stage 4: Bookings and budget
17. Add status, booking number, final price and cancel-by date to an item. A final price replaces the estimate. *Test: ₹12,000 estimate booked at ₹10,500 counts as ₹10,500.*
18. Budget tab: booked, planned, left, and how many prices are unknown. Each currency has its own total.

## Stage 5: Map, today and downloads
19. Map with numbered places for each day, using the map tool we already have. Straight lines are marked "not the real road".
20. Warn about overlaps and tight gaps. "Optimize this day" shows a new order that the user can accept or refuse.
21. Home page shows the next trip, or today's plan during a trip. Download as PDF and calendar file, without booking numbers unless chosen.

## Left out for now
- **Ticket and receipt uploads:** private files, and free storage fills with about 30 users. Users can save the booking number instead.
- **Photos:** already live. **Also later:** sharing with friends, live currency rates, trip details sent to the AI.

## Limits I want to add (please approve)
- 50 trips per person, 300 items per trip and 90 days per trip, to protect the free database.
- Trips can be anywhere in the world, but search stays India only. Outside India, people add places by hand, and the page says so.
- My Trips needs sign-in.

## Risks
- **Few searches:** 250 a month is about 35 full plans for all users together. My Trips works without them.
- **Place search uses Geoapify:** names and addresses, no photos or ratings. Photos come through "Add to trip".
- **Earning money:** Astra's plan says RailCore's free plan is not for business. Check this before charging anyone.
- **Real results:** Hotels and Itinerary can't be tested with real searches until 3 January. Until then I use practice data.

## How we work
- After you approve, I save this to `PLAN.md` and start with Stage 0, then Stage 1.
- To save your usage I build it myself without helper agents, unless you want them.

## Progress
- **26 December 2026, Stage 0 done.** `check_searches_left` in `providers/provider.py` asks SerpApi's free account page, at most every 5 minutes.
- **26 December 2026, Stage 1 done on this computer, not published.** Pages `web/trips.html` and `web/trip.html`, code in `trips/`, tables in `memory/migrations/005_trips.sql`. Tests: `test_my_trips.py`, `test_searches_left.py`, `trips_browser.cjs`.
- **Extra limit:** 120 saves a minute for each person. Not yet run on PostgreSQL.

---

# Voyager 5: a chat agent that builds your complete trip plan with you

## Goal
- The traveler simply chats ("I want 5 days somewhere cool in January with my wife, around ₹60k"). The agent asks what's missing, suggests ideas, searches, proposes a plan, takes edits and finishes with a full itinerary. No form is required.
- A "Trip Plan" panel beside the chat fills in live as you talk: brief, chosen flight, chosen stay, day-by-day plan, budget. It is the agent's working document, not a form for the user to fill.

## Flexible scope: give only what was asked
- The traveler decides the scope: flights only, stays only, flights plus stays, things to do, or a complete trip. It can grow or shrink later ("now add a hotel", "skip the itinerary").
- TripPlan stores the current scope. The missing-info checklist only covers services in scope: a flight-only request never asks about hotel dates or interests.
- The agent never pushes a full plan. It may offer the next step once ("Want a hotel too?") and then follows the traveler's lead.
- The Trip Plan panel shows only the sections in use. Budget and itinerary appear only when relevant.

## Why not the current specialists engine
- The supervisor writes prose briefs that three more LLMs parse again. Facts get lost, a full trip costs 5–10 model calls, and that hits Groq limits and the 65 s deadline.
- No shared trip memory: each turn and each specialist rebuilds dates, party size and budget from text, so follow-ups drift.
- Five engines plus the form path make every fix risky.

## Architecture: one conversational agent, typed tools, a living plan
1. One agent LLM runs a normal chat and tool loop. The model decides when to ask, suggest, search or refine. Nothing is hard-coded per phrase.
2. A TripPlan state persists per chat: brief (origin, destinations, dates, party, budget, interests, pace), shortlists, selections, itinerary, budget. Each fact keeps the traveler's words as its source.
3. The code computes a "what's still missing" checklist from TripPlan and gives it to the agent every turn. The agent asks for missing details in natural language, one or two at a time.
4. Tools (deterministic, no sub-LLMs):
   - update_brief: record facts, corrections and removals.
   - suggest_destinations: for vague requests; uses the curated guides plus model knowledge, with no provider calls.
   - search_travel: flights, stays and activities in parallel; results reused from the catalog.
   - choose_option: lock a flight or stay chosen in chat or by clicking a card.
   - build_itinerary / edit_itinerary: "swap day 2 museum for a beach", "make day 3 relaxed".
   - estimate_budget: full cost breakdown with quotes kept separate from estimates.
   - query_results / present_results: filter and compare saved options, and show cards.
5. Python keeps the rules: date math, airport resolution, party and currency consistency, budget arithmetic and search limits. Invalid tool calls return a clear reason so the agent can ask or correct itself.
6. A typical turn needs 1–3 model calls. Context is the recent messages, a compact TripPlan summary and the checklist, not raw history.

## Conversation flow (emerges from the agent, not scripted)
- Discover the goal and constraints → suggest destinations if the traveler is unsure → confirm the brief → search → propose 2–3 plan options (Budget / Balanced / Comfort) → refine by chat → final itinerary plus PDF export.

## Supporting work
- Global airport and city dataset (OurAirports) so international trips work. Infer currency from the origin and ask when it is unclear.
- Store TripPlan and the catalog in their own tables (SQLite/Postgres) rather than one growing checkpoint blob.
- UI: chat stays primary; add the live Trip Plan panel; keep the existing cards, map and PDF. Trip Details becomes an optional "edit brief" view.
- Code layout: agent/ (prompt, loop, tools), domain/ (dates, routes, schedule, budget), providers/, api/. Split up router.py.

## Migration and testing
- Step 0: commit the current untracked work on a branch.
- Build behind VOYAGER_ENGINE=v5, reusing providers, scheduler and budget code. Keep specialists running until v5 matches it.
- Multi-turn dialogue tests (vague start, corrections, misspellings, Hindi or Hinglish, international trips, provider failures) run scripted offline, plus a small live set. Track success, model calls, tokens and latency.
- Then remove the legacy, classic, agent and planner engines.

## Questions for you
- Should the agent proactively suggest destinations, or only plan where you've already decided?
- Stay on Groq gpt-oss-120b, or use a stronger model for the agent?
- Is the live Trip Plan side panel what you picture, or chat only?

## Decisions (23 Dec 2026)
- Approved to implement locally for review. Defaults for open questions: the agent may suggest destinations; Groq stays the default model; add the live Trip Plan panel.

# Hardening plan (approved 23 Dec 2026)

Replace one-off patches with general rules, then add a way to find unknown failures. Offline probes confirmed every risk listed.

1. Dependency table. `DEPENDS` says what each fact affects (destination → airport, country, itinerary edits). `ALTERNATIVES` groups facts that state the same thing (checkout, nights, return date, days). Replaces the destination `if` and `supersede()`.
2. Each fact cites its own words. `update_brief` takes a quote per field. Every quote must come from the traveler. Changing a confirmed value needs a quote from the latest message, so old messages cannot undo corrections.
3. Code does all date arithmetic. Relative dates arrive as an anchor plus days or a weekday. Calendar dates need their day number in the quote, and a month named beside a day must match. Ask when the anchor is unclear.
4. Reply numbers come from tools. Tools return per-person prices, differences and nights. Money amounts in the reply must match tool results; one correction round, then a code-written caution. Code runs the estimate if a budgeted full trip skipped it.
5. `notes` keeps lasting preferences that fit no other field.
6. Assumptions are listed (return flight, nights from days, year added, currency) and shown in the panel and reply. They do not block searches.
7. Airports match airport names (Milan Malpensa, Washington Dulles) and Indian aliases (Gurugram, Puducherry). Places without an airport get a nearby suggestion to confirm.
8. `evaluation/v5_simulate.py` replays simulated travelers with hidden goals and reports mismatches and unsupported numbers. On demand only.

Each confirmed probe case becomes a regression test with paraphrases and boundaries.

## Usage meter fix (approved 23 Dec 2026)

Count only uncached tokens, matching Groq. Raise the model limit defaults in code instead of Render settings. Trim the update_brief tool text. Keep search limits tied to the SerpApi quota.

## Stalled chat fixes (24 Dec 2026)

Save supported facts and skip unsupported ones. Never ask travelers for their wording. Airport codes count as origin or destination for flights. Ask only the flight date when a stay follows it. Detect rupees for misspelled Indian cities. Compare up to six dates for "cheapest day" requests. Replay the hosted chats as tests.

## Frontend overlap fixes (approved 24 Dec 2026)

1. Give `.workspace` a `minmax(0, 1fr)` column. An implicit auto column grew to fit long chat titles and covered the workflow panel. Fix the cause instead of hiding it with `z-index` or `overflow`.
2. Position `.conversation-scroll`, so screen-reader labels cannot lengthen the page and add a second scrollbar.
3. Fold the Trip Plan when the chat becomes narrower than 1040 px, and reopen it when the space returns.
4. Limit gallery `compact` styles to `.destination-grid.compact`. They also changed workflow cards.
5. Isolate `.workspace` layers from the mobile menu.
6. Hide interface-added text in reopened chats. The planner still receives the full prompt.
7. Label the SVG favicon correctly.

Browser tests cover the long title at ten window sizes, page height, card styles, plan folding and reopened chat labels. Model and backend code is unchanged.

## More trip inspiration (approved 24 Dec 2026)

1. Add 15 places, for 24 in total: 11 in India and 13 abroad. Keep a fixed list, so Discover loads instantly and uses no model or search quota. Show no prices, because fixed prices go out of date.
2. Group Discover into Weekend, Culture, Nature, Beaches, City and Adventure sections. A place can appear in several. Add India and International filters.
3. Mix Indian and international places in the home page gallery.
4. Serve free-licence photos locally. Link their credits from Discover, because some licences require visible attribution.

## Delete chats from the sidebar (approved 24 Dec 2026)

1. Trash icon on each "Recent trips" entry: shown on hover or focus on desktop, always on touch screens, and disabled while the chat waits for a reply.
2. Confirm before deleting. Library copies stay.
3. Signed in: call the existing DELETE /trips/{id}, remove the chat without reloading, switch to a new trip if it was open, and tell other tabs to refresh.
4. Local mode: remove the chat from browser session storage.
5. Remove the Manage access "Delete this trip" button, leaving one way to delete.
6. Style the icon; long titles still shorten.
7. Tests: deletion in both browser suites, and a Python test that one user cannot delete another user's chat.

## Dark mode and a sliding, resizable sidebar (approved 24 Dec 2026)

1. Sun/moon button by the logo. The first visit follows the system setting; the choice is saved in the browser.
2. A small head script applies the theme before the page draws (the CSP blocks inline scripts).
3. scripts/build_dark_theme.py generates dark.css from the light stylesheets: every colour rule is copied under html[data-theme="dark"] with its lightness reversed in OKLab and its hue kept. Text on photos, scrims and shadows keep their colours. A test fails when dark.css is out of date. (Changed from hand-written overrides, because about 200 colours would drift as the CSS changes.)
4. The existing collapse button slides the sidebar out and in, the state persists, Ctrl+B toggles it, and reduced motion is respected.
5. A drag handle on the sidebar edge (over 800px wide) resizes it from 200 to 400px, remembers the width, resets on double-click and supports arrow keys.
6. The phone drawer is unchanged.
7. New appearance.js, appearance.css, dark.css and the generator; small edits to index.html, login.html, setup.html and the old collapse handler in discover.js.
8. Browser tests for the theme, contrast, collapse, shortcut and resize; screenshots of both themes.

## Fixes from the local real-model trace (approved 24 Dec 2026)

A local run with real Groq showed: the model filed "only me" under quotes["travelers"], so adults was never saved, search was never allowed, and it asked "is it just you?" four times; resent unchanged facts were reported as "not saved"; "cheapest day next week" became a guessed date; "complete trip" left out activities. Groq allows this account 100 requests a day per model.

1. A field without its own quote may use a quote filed under a key that is not a field name, when that quote supports the value (number, date or the value's words).
2. Resent facts equal to the saved value pass silently without a quote. An unchanged scope needs no services quote.
3. A missing quote tells the model to retry now with the traveler's words under the field name.
4. Prompt: complete or full trip means flights, hotels and things to do; cheapest day in a period means searching several departure_dates.
5. Fall back to openai/gpt-oss-20b when the main model hits a Groq limit; name the limit and its reset time in the error; count model calls per message.
6. Regression tests replay the model's real tool calls from the trace.

## General redesign: check facts, not quote labels (design approved 24 Dec 2026, replaced by the section below)

Why: the model must copy the traveler's words under the right field name. gpt-oss-120b often mislabels them, so true facts are rejected and asked for again. Patching each mislabel does not scale.

Baseline, the 6-message local trace: first search at message 3, two repeated questions, and a false price warning in all four replies with results.

1. **Keep** the Groq fallback and clearer limit errors as their own commit. **Remove** quotes, the misfiled-quote matching and the retry text.
2. **One field table** in voyager/plan.py: for each field its group (required, defaulted or optional), its default, its check and a one-line description. missing(), assumptions(), validation and the tool schema all read it.
   - Required depends on the service: flights need origin, destination and a date or period; stays need a city, check-in and length; things to do need a city and days.
   - Defaulted: 1 adult, currency from the origin, return flight when a stay follows. Ask the traveler count at most once, together with a required question. It never blocks a search alone.
3. **One check by type**, against the traveler's messages plus the options and dates Voyager just showed, so "go with that day" works.
   - Calendar dates and numbers with digits: a mismatch is not saved.
   - Places, choices and counts in words: saved and shown, never blocked, because spellings, languages and "yes, that one" cannot be matched by text.
   - Replacing a saved date or number needs support from the latest message, so an old message cannot undo a correction.
4. **Show what was understood.** Values that code could not check are marked in Please check, and the reply states defaults that affect price.
5. **Flexible dates in code.** A departure period (from, to) is a saved fact. With a period and no date, search_travel compares up to six dates itself.
6. **One number reader** that also accepts the space separators the model writes, used by saving and by the reply check.
7. **Measure.** Extend evaluation/v5_simulate.py from 13 to about 30 chats and report messages to first search, repeated questions, wrong facts and false warnings. Run small batches within the Groq quota. Keep the redesign only if it beats the baseline with no increase in wrong facts.
8. Rewrite the quote tests as fact tests, run the full suite, repeat the same 6-message trace, then ask before deploying.

## The LLM judges, code fetches facts (approved 24 Dec 2026)

**Hard rule from Partha:** code may grow to improve the prompt or the general system, never to add hardcoded attributes or rules for one kind of request. Test for any new code: would it still help with a request nobody has thought of yet?

The first redesign attempt broke this rule. It grew voyager/ from 1,410 to 1,806 lines and its third real replay picked wrong dates and invented hotels. It is kept in a git stash and is not used.

Flow: message -> the LLM updates the notes -> the LLM searches -> it reads the results -> it searches again with its own words if they are not good enough -> it decides and replies.

1. **Prompt.** Rewrite it around goals and principles instead of separate cases.
2. **Notes.** Delete the exact-words proof and the date-phrase patterns. The LLM reads the message. Code only does calendar arithmetic and reports every change as old -> new. The reply repeats the dates. The number of travelers no longer blocks a search: 1 adult is assumed and shown.
3. **Results.** One existing setting decides how much the LLM reads. The demo keeps short previews (TOOL_RESULT_LIMIT=12, at most 6 rows per service) to stay inside Groq's limit. TOOL_RESULT_LIMIT=0 with TOOL_RESULT_CHARS=16000 shows every result.
4. **Search again.** search_travel accepts the LLM's own search words for stays and things to do. The existing limits per message stay: 6 flight, 2 hotel and 2 activity lookups.
5. **Real facts only.** One reply check: amounts and bold option names must come from saved results.
6. **Dates stay put.** Choosing a flight on another day is refused once a day is saved. Comparing days uses each city's main airport.

What depends on the LLM now: reading dates, counts and wishes correctly. A misread value is saved, so the reply must state it.

Test: offline suite, then new messages that were not used in the design, with simulated searches. Report failures. Do not fix a failure with a rule for that message. Deploy only after approval.

### Status, 24 Dec 2026

Built and deployed on Partha's request for a trial, before the comparison with the previous version planned for 25 Dec 2026. If it loses, put a04ca42 back. 276 offline tests passed, 10 were skipped (PostgreSQL), and the main browser suite passed.

Live check with unseen messages, the real gpt-oss-120b, simulated flights and saved real stays. No SerpApi searches were used.
- First version, 11 messages in 9 chats judged by reading: 5 right, 6 wrong or failed in Groq. Failures: the priciest stay taken from a preview, a Thursday saved as Saturday after a rejected save lost the cities, a second city dropped silently, "I work US hours" read as flying from the US, "agle 3 din" read as three days from now, and one refused tool format.
- General fixes after that: previews say they are partial, every date carries its weekday, compared dates can be relative, a rejected call says nothing was saved, the prompt states what the tools can do, one name for the reference date, fares say they cover everyone, and a rejected reply is rewritten with its results in view.
- The rerun with GROQ_REASONING_EFFORT=medium judged only 2 new messages (1 right, 1 partly right) and cut off a third, which kept searching, before the daily limit of 100 requests ran out. The fixes above are therefore not proven live.

Next: rerun the failed and the new messages when the quota returns, comparing low and medium reasoning. Known gap: a flight landing after midnight does not fit a stay that starts on the departure date, so the full estimate skips it.

## Ask, never guess: six fixes from the Delhi to Mumbai chat (approved 24 Dec 2026)

The live chat invented a 2-night trip, called one checked day the cheapest of the week, mixed up which price belonged to which day and searched stays for other dates than the flight.

**Partha's condition:** a needed detail is never guessed. If it is missing, Voyager asks.

1. **Too many days.** `departure_dates` accepts any number of days. Code checks as many as the lookups allow, in order, and names the days it did not check. Days already saved cost nothing, so "check the rest" continues.
2. **Price per day.** A comparison returns one list with every day in it, the cheapest of each day first, plus the lowest price of each day.
3. **Ask, never guess.** The model marks details the traveler did not give, and code refuses to save them. Filling a gap that a tool just reported, within the same message, is questioned once. Nothing is searched until every needed detail of the requested services is known. All gaps are listed together, so the traveler is asked once.
4. **Same dates everywhere.** Comparing days searches flights only. Stays and things to do wait for the chosen day. The saved comparison knows which day each quote belongs to, so choosing a day reuses its quotes.
5. **Days checked are always shown.** Code writes that line on the flight cards and in the Trip Plan.
6. **Always an answer.** On the last step the model gets no more tools and must answer with what it has.

Added after the first real-model runs, for the same goals:
- A span of days is a trip fact (first and last possible day), so "next week" or "any day from 23 to 25" answers the date question and is remembered in the next message.
- A model that ends without a reply is replaced by the open questions or a pointer to the results.
- Dates are accepted in the form the tools show them, the text "None" is never a fact, an unknown field name gets the list of valid ones, the next 14 days are listed with weekdays, and a stay cannot start before its flight.

- A detail that was not saved is named in the first line the model reads, and so are saved results that no longer match the trip.

Status on 24 Dec 2026: offline suites pass. Item 3 is NOT met on the live site's model: in one run, gpt-oss-120b read "next week" as 23 Dec, invented a return on 30 Dec and a morning departure, and did not mark them as guesses. Marking guesses relies on the model admitting them, so it needs a stronger check.

None of these names a kind of request. Test: offline suite with new cases, then the same chat with a real model and simulated providers. No SerpApi searches. Nothing is deployed without approval.

## Plan My Trip: fill a form, get complete trip plans (approved 24 Dec 2026)

Technical detail for each build step: docs/PLAN_MY_TRIP.md. Steps 1 to 8 are approved to build now. Stop after step 8 and show Partha the plans.

**Goal:** you fill one form. The app searches flights, hotels and places. The AI reads all the results together, suggests up to 3 complete plans and says which is best. It's separate from the chatbot, which stays as it is.

Planned by Opus 5.6, then checked against your code. Sonnet will build it, and I'll check every step.

### The main rule
- **Optional means you may leave a box empty. Once you fill it, every plan must follow it.**
- Clear values are checked by **code**: budget, dates, cabin, nonstop, flight times, facilities.
- Wishes in your own words are judged by the **AI**, such as "hotel near a waterfall". Each is marked met (with words from the results as proof), not met, or can't confirm.

### 1. The form
- **Compulsory:** from, to, leaving date, return date, number of adults.
- **Optional:** children's ages, budget, cabin, nonstop, flight times, hotel type, facilities, interests, pace, and "Anything else you want?"
- Before any search, it shows the airports it will use, any mistakes and your real limits. Searches start only when you press "Start planning".

### 2. Budget
- **Total:** one amount for the whole trip. The AI decides the split, and every plan shows it.
- **Separate amounts:** flights, hotel, itinerary. Fill any of them, with or without a total.
- **Flexibility for each amount:** strict, 5%, 10%, 15%, 20%, or your own percentage. Strict is the default and allows not even ₹1 over.
- **Whole group or per person** for each amount.
- **Real limit = amount + flexibility.** ₹15,000 with 5% is ₹15,750. No plan above it is ever shown.
- Plans inside the amount come first. A plan that uses the extra says how much, and what you get for it.
- **Itinerary** means food, tickets, sightseeing cars and airport cars. These are estimates, so the check uses the higher one.
- **If nothing fits,** it tells you the lowest cost found and which box to change. It first runs one lowest-price hotel search, so "nothing fits" isn't said too early.

### 3. The workflow (LangGraph)
1. **Check the form** (code).
2. **Understand your wishes** (AI). Skipped if you wrote none.
3. **Search** (code). Outbound flights, return flights and places together, then hotels, because a late flight can change the check-in date.
4. **Remove what can't fit your limits** (code).
5. **Suggest plans** (AI). Reads all remaining results and picks by row number, so it can't invent a hotel. It may ask for one more search if a wish has no good match.
6. **Build and check** (code). Sets the daily times and adds up the cost. Problems go back to step 5, at most twice.
7. **Choose the best** (AI). Compares the finished plans and explains the pick and what each one gives up.
8. **Final check** (code). Every price, name, date and limit is checked again, then it's saved and shown.

**If the AI fails:** each call is tried up to two more times. If its picks still break your limits, code builds the lowest-cost plan that fits and labels it that way.

### 4. What the check changed in my first design
- The 5% reserve is left out of the total. Otherwise a ₹38,500 trip would fail a strict ₹40,000.
- The old plan cards and Live workflow panel only work on the chat page, so the new page gets its own, in the same style.
- Airports are shown for you to confirm, because the current code reads "Manali" as Chennai.
- Trips abroad need a "spending per person per day" box if you set a total or itinerary budget. Our food and car estimates are for India.

### 5. Build steps, each with its own test
1. **Form rules:** dates, airports, limits. Test: each mistake gives the right message.
2. **Budget and plan building:** test totals worked out by hand, including exactly at the limit and ₹1 over.
3. **Searches,** with results reused for 60 minutes. Test: the same search twice costs nothing the second time.
4. **AI caller** with retries. Test: two failures and then a success works.
5. **Simulated data** for Jaipur, Goa, Kochi and Dubai. Test: all four load correctly.
6. **The three AI prompts and answer checks.** Test: a wrong price, a false quote and an unknown hotel are caught.
7. **The whole workflow joined together.** Test: normal, over budget, impossible budget, failed search, AI down.
8. **First real plans from the AI,** on simulated searches. **I stop here and show you.**
9. **Full test:** 12 trips, 3 runs each.
10. **Routes, login and saving** your last 20 plans. Test: the chatbot's own tests still pass.
11. **The page.** Test: computer and phone sizes, then one real trip by you.
12. **Going live,** only when you say so.

Steps 2 to 5 can be built at the same time.

**To pass step 9:** no plan above a real limit and no wrong price, date or name in all 36 runs. At least 34 must end correctly, with a plan or an honest "nothing fits".

### 6. Files
- **New:** a `trip_agent/` folder, `web/plan.html` with its own script and style, one database file, and tests.
- **Small changes:** `main.py` (3 lines), `providers/serp_hotel.py` (one optional setting), `web/index.html` (one "Plan my trip" button), and the deploy script in step 12.
- **Not touched:** the chatbot, `app.js`, and your other session's work. My older chatbot fixes won't be deployed with this.

### 7. Limits you should know now
- One destination, exact dates, flights only, Indian rupees, one hotel room, up to 9 people, no children under 2.
- "All results" means Google's first page: about 20 hotels and 20 places. "Cheapest" means the cheapest we found.
- Flights are searched as two one-way tickets. An international return ticket may be cheaper.
- If a hotel's price doesn't include taxes, the final bill can go over even a strict limit. The plan will say so.
- The AI now writes the days, so a wish like "fort on Tuesday morning" can usually be planned. Code still moves or drops a visit when the place is closed, too far or too expensive.
- Each trip uses 4 to 7 searches. You have about 42 left this month, so 6 to 10 trips.
- Each trip uses 2 to 6 AI calls and stops at 165 seconds with whatever is ready. The site runs one request at a time, so the chat may say "busy" meanwhile.
- Going live adds two new tables to your database. Existing ones don't change.

### 8. What I'll assume unless you tell me otherwise
- To change a plan, you edit the form and run it again.
- It uses NVIDIA while only you use the site. Groq's limit per minute would mean fewer results and waiting.

---

## Plan My Trip: a complete day-by-day itinerary

**Goal:** every plan shows every day in full: morning, lunch, afternoon, evening and dinner. The budget and the comparison use those same days. The chatbot doesn't change.

Planned by Opus 5.6. I checked its main claims against your code.

### When we will build it
- **Building starts when you say "start".** My rough guess is 1 to 2 hours, including tests.
- **Then** you try it on the practice page, then one real Delhi to Kolkata trip if you say yes.
- **Going live** is last, and only when you say so.

### Why it's thin today
- The old planner allows only 1, 2 or 4 places a day, and every visit is 90 minutes.
- Its day ends at 7 pm, so there are no evenings or dinners.
- On the first day it waits for hotel check-in, even if you land at 6:40 am.

### What each day will show
- A title, such as "Forts and the old city".
- Each stop with start and end time, and travel time from the last stop.
- What the place is, in Google's words, and one line from the AI on why it suits you.
- Lunch and dinner at a restaurant from the search, near where you are.
- Ticket price if Google lists it, opening hours, and the day's cost.
- A day with nothing planned is clearly marked as a rest day.

### How it will work
1. **AI suggests** flights, hotel and places, as now.
2. **Code checks** that each plan fits your budget.
3. **One restaurant search** (new). It's skipped if nothing fits.
4. **AI writes the days** (new): which places, what order, how long, and why. It has no fixed number per day.
5. **Code works out** times, travel, opening hours and costs. A stop that doesn't fit is moved or removed.
6. **AI compares** the finished plans, and code checks everything again.

**Why this way:** the days are written before comparing, so every number you see matches the final days. Writing only the best plan's days afterwards could make the comparison wrong.

**If the AI fails** while writing days, code writes simpler ones and the page says so.

### The five page fixes
1. The money boxes lose the small arrows that can put in ₹1 by accident.
2. "Left out…" lines go under "What we removed and why".
3. "No flights found" names your route, date and cabin.
4. The practice page shows which cities work.
5. Proof for a wish is always short and complete, never cut off.

The PDF will also show the full days.

### Limits you should know now
- **Ticket prices will usually be missing.** None of the 82 real places saved from your earlier searches had one. My example showed a ticket price, but usually we'll say "not listed" and count ₹200 to ₹500 per person.
- **Totals will look higher,** because fuller days mean more tickets and travel. They still never go above your limit.
- **Searches:** 5 to 7 per trip instead of 4 to 7. Your 42 left cover about 6 to 8 trips.
- **Groq:** about 14 trips a day at most, down from about 17. Trips may take 45 to 75 seconds, sometimes nearly 2 minutes.
- **Places:** about 20 per search. For 9 nights, that's about 2 a day, plus meals and evenings. If they run out and a search is left, we search once for day trips.
- **Restaurants:** some meals may say "your choice nearby". Breakfast isn't planned. Meals are still counted at ₹500 to ₹900 per person per day.
- **Day hours:** 8:30 am to 10 pm, unless your words ask for other hours (see the change below).
- **Opening hours** are what Google shows today, so check them for holidays such as New Year.
- **First and last day** assume the hotel will keep your bags. We can't confirm that.
- **Visit lengths** are the AI's suggestion, and travel times are estimates by car.
- **What the AI reads:** up to 40 places and 16 restaurants, or 20 and 12 on Groq. Up to 3 must-see places per plan, 10 days per request.

### Build steps, each with its own test
1. **Record the shared chatbot files,** to prove at the end that they didn't change.
2. **New data shapes.** Test: plans saved earlier still open.
3. **Page fixes 1 to 4.** Test: arrows and mouse wheel can't fill a money box.
4. **Day timetable.** Test: early landing, late return, holiday hours, closing time to the minute.
5. **Fill and repair days.** Test: 9 nights in Jaipur has no empty day while places remain.
6. **Day costs.** Test: totals worked out by hand, including ₹1 over the limit.
7. **Restaurant and day-trip searches, with simulated data.** Test: never more than 7 searches.
8. **The AI day writer and fix 5.** Test: invented place, closed place, missing day, AI down.
9. **Join it all together,** then a separate checker works out the right answers on its own.
10. **Page and PDF.** Test: computer and phone sizes, light and dark, old saved plans.
11. **I show you one 9-night plan** before the long test.
12. **Full test:** 14 simulated trips, 3 runs each. To pass: none over a limit, no wrong facts, and at least 40 of 42 end correctly.

### Files
- **New:** four files for days, the AI writer, the PDF and the restaurant search, plus tests.
- **Changed:** `trip_agent/`, the Plan my trip page, its practice and test files, and the notes.
- **Not touched:** the chatbot, its shared planner files, `main.py`, and your other session's work.

### Risks
- **The "why it suits you" line could say something unproven.** Code can check its numbers and names, but not every word. I'll read the first results myself.
- **Real restaurant results are untested.** The first real trip will show whether they work well.

Approved on 24 Dec 2026. Build details: `docs/PLAN_MY_TRIP.md`, "Complete days: build details".

## Change on 24 Dec 2026: your words set the hours and the restaurants
Approved with "ok make the changes".

**Why:** some fixed rules could go against a wish. Every day ended by 22:00, meals had fixed times, and code could fill an empty meal with a restaurant that doesn't suit you.

1. **The AI reads the hours from your words:** when you leave, when you want to be back, when lunch and dinner start, or no lunch at all. Code only applies them. With no such words, nothing changes.
2. **Days can run past midnight,** with a part of the day after dinner. Late stops are planned only when Google lists their hours.
3. **The AI lists the restaurants that suit your food wish.** Code can use only those. If none suits, the plan says "your choice".
4. **Nightlife and similar wishes get their own search,** and daytime sights are still searched.
5. **Manali** now uses Kullu airport, not Chennai.
6. **The example text** in the form shows wishes like these.

**Limits:** no day runs past 05:00. After a night past midnight, the next day starts 8 hours later unless you say otherwise. A place with no listed hours is never planned after 22:00.

**Test:** 16 simulated trips, 3 runs each, with the same bar as before: nothing over a limit, no wrong facts. The database tests must pass on PostgreSQL.

### Status on 24 Dec 2026
Built, tested on one real trip and live (`ccc2889`). What the real trip changed is in docs/PLAN_MY_TRIP.md.

## Approved 24 Dec 2026. Plan My Trip: a better form, and failures you can read

**Goal:** the form looks as good as the home page, and a failed run stays on screen with its reason. Every box, rule and budget check stays the same.

Planned by Opus 5.6. I checked its main claims against the code.

### What you will see
- **Top:** a photo header with one search card on it: From, To, dates, adults and children, with - and + buttons.
- **Budget:** always open, right under it, with the Total box showing. Separate limits for flights, hotel and itinerary open with one press.
- **Flights, Stay, Wishes:** closed rows with an icon and a short summary, such as "Business, morning, nonstop".
- **Pool, Wi-Fi and the rest:** buttons you tap.
- **Bottom bar:** always visible, with your trip, your budget and the "Check my trip" button.
- **A closed part opens by itself** if it has an error or something you filled in earlier.

### When something fails
- If a search or the AI fails, the page stays on the steps and marks the failed one.
- It shows the reason, with "Try again", "See what we found" and "Edit form".
- If a run works, the results open at once, with a small "Steps we took" list. There is no fake waiting.
- "Nothing fits your budget" still opens the results page, because that page holds the advice.

### Why this way
- **One page, not step by step:** only 5 boxes are needed. Steps would hide the budget and add clicks.
- **Dropdowns stay,** with a cleaner look, because they work best on phones.

### Build steps, each with its own test
1. Failure stays on the steps page.
2. Photo header.
3. Search card with - and + buttons.
4. Budget card.
5. Closed parts that open when needed.
6. Summaries and the bottom bar. A budget option without an amount says "No limit set".
7. Styling of dropdowns and tap buttons.
8. Full check: computer and phone, light and dark, keyboard only, all planner tests.

### Files
- **Changed:** `web/plan.html`, `web/assets/plan.css`, `web/assets/plan.js`, `tests/plan_browser.cjs`.
- **Not touched:** the chatbot, the home page, and your other session's files.

### Limits and risks
- No new limits for travelers.
- On a phone, the bottom bar could cover a box while the keyboard is open. Please check that on your own phone.
- Going live is separate, and only when you say so.

## Approved 25 Dec 2026. Travel options: every sensible way to get there, cheapest first

**Goal:** a new page where you enter a start, a destination, a date and people. It shows up to 5 complete door-to-door routes, sorted by total price.

Planned by Opus 5.6. I checked its main claims against the code.

### What you will see
- **Form:** From, To, date, people. Optional: maximum price, maximum time, leave after, arrive by, train class, no night cabs.
- **Check places:** if a name matches several places, you pick the right one.
- **Results:** cards such as "Cab → train → cab, about ₹2,900 to ₹3,300, 14 h". Opening one shows each step's time and cost, with links to search on IRCTC, Google Flights or Google Maps.

### How it works
1. Find both places on the map.
2. Find good stations and airports near both ends.
3. Get trains, flights and road times.
4. Join them into full routes, with enough time for each change.
5. Remove the bad ones, add up the costs and sort.

### Rules for sensible routes
- **Cab only:** left out if the drive is over 12 hours.
- **Cab to a station or airport:** at most 6 hours, within 200 km in a straight line, and both cabs together at most 70% of the direct road distance.
- **Flights:** searched only if flying could save at least 1 hour over driving.
- **Time for changes:** 2 hours before a flight, 45 minutes before a train, 30 and 20 minutes after. Cab rides to them get 20% extra for traffic.
- **Bad options:** within one type, a route that is both costlier and slower is removed.
- **Variety:** at most 3 of the 5 routes use the same type.
- **Unknown price:** listed separately, never counted as ₹0.
- **Waiting list:** clearly marked. Trains with no seats are removed.
- **Night cabs and next-day arrivals:** marked, from 23:00 to 05:00.

### Prices
- **Flight:** from Google, as now.
- **Train:** from RailCore. It can be days old, and seats are not live.
- **Cab:** our estimate. ₹12-18 a km for up to 4 people, ₹15-22 for 5 or 6. Tolls and parking are extra.
- Sorting uses the higher end of each total, so a cheap-looking guess can't win.

### Why this way
- **No AI here:** this is joining, adding and sorting. Code does that exactly, and it uses none of your AI limit.
- **No city rules:** a test uses invented maps with made-up places, so it must work anywhere in India.
- **Own page first:** Plan My Trip keeps working and can use these routes later.

### Build steps, each with its own test
1. Try 4 real requests (3 RailCore, 1 Geoapify), save the answers, and **stop to check them with you**.
2. Data shapes and one file with all the limits above.
3. Station list with places and train counts, from free open data.
4. Address to map point.
5. Road times. If there is no road, there is no cab.
6. Cab and train costs.
7. Trains, remembered for 24 hours.
8. Flights, using the search we already have.
9. Joining, rules and choosing the 5.
10. The full run, including when one service fails.
11. Web routes, with the same login rules as Plan My Trip.
12. The page and a sidebar link, on computer and phone, light and dark.
13. A separate checker that recalculates every route and looks for a cheaper one we missed.

### Files
- **New:** a `travel/` folder, `providers/geoapify.py`, `providers/railcore.py`, `web/travel.html` with its CSS and JS, station data, a small database table and tests.
- **Small edits:** `main.py`, `providers/provider.py`, `trip_agent/search.py`, `web/index.html` (one link), Plan My Trip's page script (shared helpers), the practice page, and `scripts/sync_preview.py`.
- **Not touched:** the chatbot.

### Limits to know
- **Trains:** at most 2 requests a run, so about 250 runs a month free, and 50 a day.
- **Flights:** at most 2 searches a run, usually 1, from the same 250 a month. You had about 35 left on 24 December. Short trips use none.
- **It is not every possible route:** it checks the best station or airport pair, and a second one only if the first finds nothing. A cheaper route from another station can be missed.
- **First version:** India only, one way, up to 9 people, and one train or flight in the middle.
- **Not included:** buses, train plus flight together, booking, live seats and saved results.

### Privacy
- The address you type goes only to Geoapify. Road services get a point rounded to about 100 m. We do not save or log addresses.

### Risks
- **RailCore is unofficial.** It can change or stop, so it is built to be replaceable. Its free plan is for personal projects, not a business.
- **Not known yet:** whether its fare is per person, and how many days ahead it works. Step 1 should tell us.
- **The station data is old.** It only decides where to look, and is never shown as a timetable.
- Cab estimates can change the order of routes.

### Your decisions
1. **Two free keys, RailCore and Geoapify?** I recommend yes. Neither needs a card.
2. **India and one way first?** I recommend yes.
3. **HasData as a spare for flights?** I recommend later, only if searches run out.

Going live is separate, and only when you say so.

### Technical detail for the builder

Claims marked [checked] were read in the code by the main session.

#### Approach
New `travel/` package, plain Python, no AI, no LangGraph.
Do not reuse: `agents/routes.shortlist` (Delhi special case) [checked]; `road_matrix` (invents a drive when ORS finds none) [checked];
`trip_agent.search.Cache` for trains (TravelOption only, 60 min) [checked].
Reuse: `distance`, `Drive`, `AIRPORTS` (116 Indian airports with coordinates) [checked], `_flights` in trip_agent/search.py (make public),
`visitor`, `kept_open`, `live_turn`, `user.slot`.
`core.tracing.provider` logs only a fixed list of safe params, so an address in params is not logged [checked]. Keep it so, and test it.
`request_json` raises for a top-level JSON list and drops the HTTP status [checked]; it retries once, so a request cap must count attempts
(searches_left does this for SerpApi only).
Migrations in memory/migrations run automatically by name [checked]. CSP default-src 'self' already allows own fetches [checked].

#### Data shapes (travel/models.py)
Place(label, lat, lon, country); Hub(kind, code, name, lat, lon, well_served);
Service(kind, number, name, hubs, departure, arrival, low/high fare or None, class, seats, source, quoted_at, link);
Leg(mode, names, start, end, km, low/high, estimated, notes); RouteOption(legs, start, end, minutes, low/high, labels);
TravelResponse(options, unpriced, removed, missing, requests).
TrainSource.trains(a, b, day) and FlightSource.flights(a, b, day, people) return Service lists. find_routes(...) is the one entry point.

#### Services
- Geoapify: geocoding on "Check" only (no search while typing), up to 5 matches with district and state; CITIES offline if it is down.
- Hubs offline: AIRPORTS + datameet stations.json/schedules.json (CC0; README has no date, sizes or counts). Script -> data/rail_hubs.json
  (train count per station, ordered stops per train). Drop stations whose position implies impossible speeds.
- Roads: one ORS matrix a run; Geoapify matrix spare; both down -> straight line x 1.35, labelled rough. "No road" -> None, never invented.
- RailCore: GET /v1/routes/trains?from&to&date&quota=GN&match=city. Response has from_station_code/to_station_code per train, which may
  differ from the requested ones (docs, 17 Dec 2026): join the cab to the ACTUAL station. Cache 24 h. Max 2 requests.
- SerpApi flights: cap 2 per run. HasData later: only on quota/service failure, never on an empty answer, one source per run, source named.

#### Hubs
Score a pair = cab minutes at both ends + 60 per poorly served hub (fewer than 3 direct trains, or airport not marked large).
Real drive times for the best 3 pairs; ask the best; ask the second only if the first returns nothing usable. If the old data lists no
direct train, still make one request.

#### Constraints (travel/limits.py)
CAB_ONLY_MAX 12 h; HUB_CAB_MAX 6 h; HUB_REACH 200 km; CAB_SHARE_MAX 70% of direct km; CAB_DELAY +20% before a train/flight;
flight 120/30 min; train 45/20 min; FLIGHT_MUST_SAVE 60 min; POOR_HUB_PENALTY 60 min; SKIP_CAB 1 km; NIGHT 23:00-05:00;
cab 12-18 rupees/km up to 4 people, 15-22 for 5-6, 7-9 use both cars; cab minimum 150-250 per car (assumption);
long cab over 150 km: high end bills at least 250 km; 5 options, 3 per mode; 2 train + 2 flight requests.
Neither trains nor flights when both ends share a hub. A cab longer than the main leg is allowed and labelled "mostly by road".
Choosing 5: cheapest of each mode, then fastest, then cheapest others. Ties by time.
Trains: cheapest class with a known fare and a seat, or the chosen class. Under 5 free without a berth, others full fare.
Max price is checked against the high figure; unpriced routes are left out and counted when a max price is set.

#### Tests per step (example / boundary / failure)
1 capture_travel.py: files parse / no key inside / missing key stops clearly. STOP: fare per person? age? waiting list wording? days ahead?
  4 real requests in all: RailCore station search, busy pair, overnight pair, one Geoapify address (a public place, not a home).
2 models, limits: valid form / 9 people and today / past date.
3 build_rail_hubs, hubs.nearby, rank_pairs: direct pair / exactly 200 km / no station.
4 geoapify, places.find_places: one match / namesakes / service down.
5 roads.drives: answer / no road / both down.
6 costs.cab_cost, train_cost: 4 people / 4-5 people, 150 km, age 5 / unknown fare stays None.
7 railcore, 003_travel_cache.sql, TravelCache: fixture / 24 h and past midnight / 429, contradicting times dropped.
8 SerpFlights, ProviderError.status: Service / never over 2 / quota error. Existing provider tests stay green.
9 combine.join, allowed, choose: cab+train+cab / exactly 12 h, 120 min, max price / nothing fits gives reasons.
10 run.find_routes: all sources / short trip uses no flight search / each source failing alone. Threads need copy_context and outer_writer.
11 api: GET /travel, POST /travel/places, POST /travel/stream: run / signed out / address absent from events, database and logs.
12 shared.js (el, add, api, rupees, when, link out of plan.js; plan_browser.cjs passes unchanged), page, sidebar link:
   run / phone and dark / hostile text shown as text. "Powered by Geoapify" + OpenStreetMap credit.
13 evaluation/travel_fixtures.py, travel_eval.py, practice page: about 15 invented maps; recalculates times, waits, costs, order, limits;
   tries every combination to prove no cheaper valid route was missed among the fetched services; counts requests.
   A test fails if a city name is written in travel/*.py. The practice banner covers only /plan today [checked].
sync_preview.py must list travel/ and data/rail_hubs.json or they are not deployed [checked]. It, main.py and web/index.html have
uncommitted edits: keep them.

### After step 1 (25 Dec 2026, approved: "build the rest with these three changes"). This part wins over anything above it.

Real answers are in `tests/data/railcore_*.json` and `tests/data/geoapify_place.json`.
Found: every train had a fare for every class; fares look per person (no number of people is sent); `status` was AVAILABLE, RAC, WAITLIST,
NOT_AVAILABLE or TRAIN_CANCELLED, and a cancelled train still shows a fare; `text` holds the count ("AVAILABLE-0004"); Delhi trains used
5 different stations; dates 49 days ahead work; old station codes are accepted (ALD gives trains to PRYJ), and `/stations/search?q=CODE`
gives a station's coordinates and old codes in `aliases`.
Changes: (1) cancelled trains are removed; (2) the cab goes to each train's own station; (3) Geoapify gives road distances, and
OpenRouteService is not used in `travel/`. A run uses about 25 Geoapify credits, so about 100 runs a day. An unknown station code costs one
RailCore request to look up, at most 2 a run, kept 30 days.

#### Shapes: `travel/models.py`
```python
Kind = Literal["cab", "train", "flight"]
class Place(BaseModel):        # extra="forbid"; confirmed by the traveler
    label: str (1-200); lat: float (6-38); lon: float (68-98); country: Literal["in"]
class TravelForm(BaseModel):   # extra="forbid"
    start: Place; end: Place; date: date; adults: int (1-9) = 1; child_ages: list[int] (2-17) = []
    max_price: int | None (>0, whole group); max_hours: float | None (1-96)
    leave_after: time | None; arrive_by: datetime | None (naive, Indian time)
    train_class: str | None (^[0-9A-Z]{2}$); no_night_cabs: bool = False
    people property = adults + len(child_ages), at most 9
class Hub:        kind: Literal["station","airport"]; code; name; lat; lon      # frozen dataclass
class ClassFare:  code; fare: int | None; status: str; text: str; updated: datetime | None
class Service:    kind: Literal["train","flight"]; number; name; start_code; start_name; end_code; end_name
                  departure: datetime; arrival: datetime (both naive, Indian time)
                  price: int | None (flights: whole group); classes: list[ClassFare] (trains); stops: int = 0
                  source: str; quoted_at: datetime | None; link: str = ""
class Leg:        mode: Literal["cab","walk","train","flight"]; start_name; end_name; start; end; minutes; km: float | None
                  low: int | None; high: int | None; estimated: bool; details: list[str]; link: str
class RouteOption: kind: Kind; legs; start; end; minutes; low: int | None; high: int | None; sure: bool; labels: list[str]
class TravelResponse: status: Literal["options","nothing"]; options; unpriced; left_out: list[str]; missing: list[str];
                  notes: list[str]; requests: dict[str, int]
```
All are Pydantic models except Hub. `Drive(km, minutes, modeled)` is imported from `agents.routes`. Money is whole rupees.

#### Functions
- `travel/costs.py`: `cab_cost(km, people) -> (low, high)`; `train_choice(service, form) -> (ClassFare, low, high, seats) | None`, where
  seats is "yes", "few", "waiting" or "unknown". Everyone aged 5 or more pays. A train with any TRAIN_CANCELLED class is gone completely.
  NOT_AVAILABLE classes are gone. AVAILABLE with a count lower than the berths needed is "few". RAC is "yes" with a label. WAITLIST is
  "waiting". Any other status is "unknown" and its own text is shown. The cheapest class with seats "yes" wins, else the cheapest of the rest.
- `travel/combine.py`: `cab_only(form, drive, now)`, `join(form, service, before, after, now)`: each returns a RouteOption, or a short reason
  (str) why it was left out. `choose(routes) -> list[RouteOption]`.
- `travel/hubs.py`: `find(kind, code) -> Hub | None`; `rank_pairs(kind, start, end, drives=None) -> list[(Hub, Hub)]`, best first;
  `another(pairs, tried)`: the next pair with a hub at least 30 km (SAME_CITY_KM) from the tried one at one end.
- `travel/roads.py`: `drives(sources, targets) -> list[list[Drive | None]]`: one Geoapify matrix; None means no road; if the service fails,
  every cell is a rough Drive with modeled=True.
- `travel/places.py`: `find_places(text) -> list[Place]`. `travel/cache.py`: `TravelCache.get(kind, params, seconds)`, `.put(...)`.
- `providers/railcore.py`: `trains(a, b, day) -> list[Service]`, `station(code) -> Hub | None`. `providers/geoapify.py`: `geocode(text)`,
  `matrix(sources, targets)`. `travel/flights.py`: `flights(a, b, day, people...) -> list[Service]`.
- `travel/run.py`: `find_routes(form, now, sources, emit) -> TravelResponse`, `sources` being a small object with trains, station, flights
  and drives, so the checker and the practice page can replace them.

#### Rules made exact
- Ranking pairs: first the pairs that some train in the old data really links in that order (airports: all), then by cab minutes at both ends,
  plus 60 when fewer than 3 trains link the pair, or per airport not marked large in `world_airports.json`. Rough times rank everything; real drive times then
  re-rank the best 3. Hubs over 200 km away, over 6 h by cab, or with both cabs over 70% of the direct road distance are out.
- Cab to a hub: ready = departure - before minutes; the cab takes ceil(minutes * 1.2) and ends at "ready". After: the cab starts at arrival +
  after minutes, without extra. Under 1 km it is a walk, free, 15 minutes per km.
- Cab only: starts at leave_after, or so that it ends at arrive_by, or at 08:00 (CAB_START); on the same day never before now. Label "Leave any time".
- `date` is the day the train or flight leaves. Routes starting before `now` are left out. leave_after means the route starts at or after that time on `date`.
- Flight pre-check: fastest flight journey = cabs + 120 + 30 + 30 + straight km / 700 h. Searched only if it saves 60 minutes on driving, or
  there is no road.
- Arrival of a train = departure + duration_minutes. If that does not match arrival_time (HH:MM), the train is dropped.
- `sure` = seats "yes", or a flight or cab. A route dominates another of the same kind if it is not costlier (high) and not slower, better in
  one, and not (unsure while the other is sure).
- choose: drop dominated; the best of each kind by (not sure, high, minutes); then the fastest sure one; then the rest in the same order, at most 3 of
  a kind and 5 in all. Shown by (high, minutes). Labels "Cheapest" and "Fastest" go to the best sure routes among those shown.
- Labels: "Night cab" (any cab leg touching 23:00-05:00), "Starts the evening before", "Arrives next day" (or "Arrives 2 days later"), "Mostly by road",
  "Rough road estimate", "Waiting list", "Only N seats left", "Seats not known", "RAC: shared berth".
- A failed service is told apart from an empty answer. Only an empty or unusable answer starts the second pair, never a failure.

#### Changed while building (25 Dec 2026)
- Road times use Geoapify's normal-traffic setting. Its default assumed empty roads (Delhi to Jaipur in about 3 hours).
- A map point with no road is tried again 0.5 and 1 km around it. 14 of the 116 airports needed this, such as Mumbai and Bagdogra.
- A guessed cab time never rules a flight out. The checker found this in about 1 of 3,000 random maps.
- A route that needs a night cab no longer removes one that does not, and the cheapest train or flight route without a night cab is always
  shown. Before, cheap night trains hid good daytime ones.

## Approved 25 Dec 2026. Travel options, part 2: a general route search, with no fixed route shapes

**Goal:** the algorithm finds the best mix of cabs, trains and flights by itself, for any two places in India. This replaces the fixed list "cab, cab-train-cab, cab-flight-cab".

Planned by me (Opus 5.6), after your feedback. I tried the idea first on the old train data.

### How it works
1. **A map of points and lines.** Points are your start, your destination, 7,218 stations and 116 airports. Lines are cabs, trains and flights, each with a cost and a time.
2. **Find promising paths.** A standard route-search method (rounds, like RAPTOR) finds the best paths. It runs several times: once for people who want cheap, once for fast, and in between.
3. **Check them live.** Only the trains and flights on those paths are asked from RailCore and Google.
4. **Learn and repeat.** If a train or flight does not exist that day, its line is removed and the search runs again, until good routes are found or the request limit is reached.
5. **Final search on real data.** The same search runs on the real trains, flights, times and prices, so every valid combination is considered.
6. **Show up to 5,** cheapest first.

### What my quick test found, with no shapes given
- **Balasore to Goa:** train to Bhubaneswar, cab, flight to Goa. Also the direct train to Vasco da Gama.
- **Balasore to Leh:** train to Bhubaneswar, then a flight.
- **Dharwad to Shillong:** two trains, or a flight from Hubballi.
- It took 7 to 11 seconds a trip. That must become 3 seconds or less.
- It used old trains and guessed flights, so some paths will not exist. Step 3 above is there to catch that.

### Repairs included
1. Ask for all trains, not only those with seat data loaded. This brings back the direct train to Goa.
2. "REGRET" classes count as no seats.
3. Always say when no train or flight was found.
4. Ask for a fare estimate for up to 2 trains without a fare, marked as an estimate.

### Rules that stay (they are limits, not routes)
- Cab only: at most 12 hours. One cab to a station or airport: at most 6 hours.
- Before a flight 2 hours, before a train 45 minutes, plus 90 minutes if you arrive by train and 60 if you arrive by flight, in case it is late.
- Longest wait 12 hours. At most 3 trains or flights in one route.
- An airport can be any distance away if trains reach it.
- At most 2 routes of the same mix. The cheapest, the fastest and the cheapest without a night cab are always kept.
- Clear warning on routes with a change: separate tickets, and the next one does not wait.

### Build steps, each with its own test
1. The four repairs.
2. The network: stations, airports, cabs, old trains, possible flights.
3. The search, made fast enough.
4. The live check and the "remove and search again" loop, with a hard request limit.
5. The final search on real times and prices. It replaces the old fixed joining code.
6. Choosing the 5.
7. The page: routes of any length, the warning, computer and phone.
8. The checker: tries every combination on small invented maps and proves the search missed nothing cheaper or faster.
9. Real tests on 5 different trips, small towns first. I will show you the results.

### Files
- **Changed:** the `travel/` folder, `providers/railcore.py`, the travel page, the checker and tests.
- **Not touched:** Plan My Trip and the chatbot.

### Limits to know
- **Trains:** up to 6 RailCore requests a run. The worst case is about 83 runs a month.
- **Flights:** at most 2 Google searches a run, as now.
- **It is not perfect:** big apps have today's full timetable. We have 2016 trains to guess with, and few live requests. A new train or a better airport can be missed.
- Which airports have flights between them is a guess until Google answers.
- No buses, return trips or bike taxis.

### Your decisions
1. **Replace the fixed shapes with this general search?** I recommend yes.
2. **Up to 6 train requests a run?** I recommend yes.
3. **90 minutes for a late train?** I recommend yes. Less time shows more routes, but with more risk.

Going live is separate, and only when you say so.

### Technical detail for the builder (part 2). It wins over part 1 where they differ.

**Idea.** `network.py` guesses good paths on old data. `run.py` checks the rides of those paths live, in order, and feeds the answers back until the best
paths consist only of checked rides (lazy shortest path) or the request cap is reached. `combine.py` then tries every combination of the real services.
No list of route shapes exists anywhere. A route's `kind` is just its main modes joined with "+", for example "train+flight".

#### Data
- `data/rail_hubs.json` gains `"minutes"`: per train, total running minutes between its first and last kept stop, or 0 when the times are unusable.
- `data/air_routes.json`: pairs of Indian airports with a direct flight in OpenFlights (June 2014, ODbL 1.0, attribution in `data/README.md`).
  Both files only decide where to look. They are never shown.
- `numpy` is used in `travel/network.py` only, and added to `requirements.txt`.

#### `travel/network.py`
```python
@dataclass(frozen=True) class Ride:  kind: "train"|"flight"; start: Hub; end: Hub; price: float; minutes: float; real: bool = False
@dataclass(frozen=True) class Path:  rides: tuple[Ride, ...]; price: float; minutes: float     # guesses, cabs and changes included
def suggest(start, end, people, worth, banned=frozenset(), real=(), flights=True) -> Path | None
```
- Rounds (RAPTOR style), at most MAX_RIDES = 3 rides. A label is `price + worth * people * hours`. Vectorised with numpy: per round one running minimum along all
  trains, one airport-to-airport step, one hub-to-hub change (another hub within CHANGE_KM = 60 by cab, or the same station). Under 0.3 s a call, 1.5 s for the
  first load, under 120 MB extra memory.
- First and last cab: rough road (km * 1.35 at 35 km/h), at most HUB_CAB_MAX, HUB_REACH_KM, and 70% of the direct distance for all cabs together.
- Guesses for the group: train 0.6 rupees a km a person, speed from `minutes` else 50 km/h, distance = sum of stops * 1.15; flight 2,200 + 3.2 a km a person,
  km / 700 h + 30 min, plus 1,500 and 3 h when `air_routes` has no direct pair, at least MIN_FLIGHT_KM = 150 apart; cab from `cab_cost` (middle of low and high).
  Changes and waits use the connection times below plus WAIT_GUESS = 120 minutes per ride.
- `banned` holds (kind, start code, end code). A banned train pair covers every pair within SAME_CITY_KM at both ends, because RailCore answers for whole
  cities. A banned flight pair is exact. A ban must not hide the same train boarded in, or left at, another city.
- `real` rides are extra lines with real price and minutes; their pair is also banned as a guess.

#### Loop in `travel/run.py`
1. `direct` = real drive from start to end.
2. For each worth in TIME_WORTH = (100, 300, 20, 1000) rupees per person-hour: `suggest`. Collect the first unchecked ride of each path, in that order. Ask up to 3
   different ones at the same time. A ride's day: `form.date` for the first ride; later, the day of the earliest ready time after the checked ride before it
   (the next day when that is after 20:00).
3. Answer empty or unusable: ban the pair for that day. Answer good: add one real ride per pair of actual stations (cheapest and fastest service) and ban the
   guess. A failed service: stop asking that service in this run, say so, keep the rest.
4. Repeat until no path has an unchecked ride that can still be paid for, or 40 s have passed (EXTRA_STOP_SECONDS).
5. If the checked rides of a path do not connect, ask its last ride once for the next day, when requests remain.
6. Trains with no fare: `Sources.fare` for at most FARE_REQUESTS = 2 trains, those of the quickest routes, before the maximum price is applied.
7. Measure all roads still needed in as few matrix calls as possible, then `combine.routes(...)`, then `choose`.
- Caps: RAIL_REQUESTS = 6 a run for trains, station lookups and fares together (cached answers are free), FLIGHT_REQUESTS = 2. When a cap stops the search, a note says that
  not every idea could be checked.
- A flight ride is asked only if there is no road, or if 120 + 30 + 30 minutes + air time + cabs at straight km / 60 km/h (FAST_ROAD_KMH) is at least 60 minutes less than driving.
- Notes: "No direct train was found from X to Y on this date." when a checked start-to-end train pair was empty; the same for flights; which services could not be checked.

#### `travel/combine.py`
- `routes(form, services, hubs, roads, now, direct) -> (list[RouteOption], left_out Counter by (mode, reason))`: every chain of 1 to 3 different services
  whose first one leaves on `form.date`. `roads(a, b)` gives the Drive between "start", "end" and hub codes, None for no road, a zero Drive for the same hub.
- Connection: arrival + after (train 20, flight 30) + late allowance (LATE_TRAIN 90, LATE_FLIGHT 60) + road (cab + 20%, or walk) + before (train 45, flight 120) must
  not pass the next departure; the wait must be at most CHANGE_WAIT_MAX = 720 minutes. Same station: no "after" and no road. At the same airport, flight to flight: 30 + 60 + 120.
- In the timeline a cab between two rides leaves right after the first ride's "after" time; the page shows the rest as waiting.
- Rules of part 1 stay (cab limits, 70% for all cabs, night cab, max price and time, waiting list, unknown price). `sure` needs every ride sure.
  "Mostly by road": a cab longer than the longest ride. New label "Separate tickets" for 2 or more rides.
- A service is counted as left out only if it is in no valid route. If it was only refused for its connection, the reason is "did not connect".
- `_beats(a, b)`: no worse in price, time, sureness and night cab, better in price or time, and either the same kind, or `a` has at least one ride and fewer rides than `b`
  (then equal price and time is enough).
- `choose`: first the cheapest sure, the fastest sure, and the cheapest sure ride route without a night cab; then the best of each kind not shown yet, by (not sure,
  price, minutes); then the rest, at most PER_KIND = 2 of a kind. 5 in all, shown by price.

#### Repairs
- `railcore.trains` asks `trains=all`. Classes without a summary become ClassFare(fare None, status "", text ""), seats "unknown". A train with no classes is dropped and
  counted as "no reserved class, so its fare is not known". `railcore.fares(number, a, b) -> dict[class, fare]` from `/fares/estimate` (404 = none);
  a class filled from it has `estimated=True` and the detail says "estimate". The train cache key becomes "trains-all".
- REGRET counts as no seats. 2S joins the class list of the page.

### Changed while building part 2
- The unchecked train with the fewest old trains between its cities is asked first, not the first of the path: if it is missing, the path is dead
  after one request. A flight waits for the trains of its path.
- `suggest` also takes `absent` (pairs with no train that day: those trains are dropped at all stops), `learned` (how much worse than guessed
  the trains of a pair are) and `road` (the measured direct road, for the 70% cab limit). The same train is never changed for itself.
- In the second sweep, trains that had no confirmed seat are not tried again one stop further. Trains inside one city are never asked.
- One rail request is kept for a fare, and only for a train whose fare no other train between the same cities shows.
- After the loop, a ride asked for the wrong day is asked once for the right one, earlier or later (found by the checker).
- `combine.routes` returns only unbeaten routes, for speed. A part of a longer path that fits nowhere is counted as "did not connect".
- "GS" (general seating) is not a class to book. The badge says "Cheapest confirmed" when an unconfirmed route is also shown.

## Approved 25 Dec 2026. Route planner: home tab, progress card, go live

**Goal:** the home tab "Route planner" opens /travel, and searching shows one calm card built only from real events. Then it goes live.
Planned by Opus 5.6. Approved by the user with the name "Route planner".

### Decisions
- Name: "Route planner" everywhere (tab, sidebar, title, h1, docs). The h1 in `web/travel.html` is the reference; a test compares the others with it.
- Tab: the Flights button in `web/index.html` becomes `<a href="/travel" data-symbol="pin">Route planner</a>` inside `.planner-modes`. The tab handlers select
  `.planner-modes button`, so a link is never selected and works by keyboard. Keep `planModes.flight` (`accounts.js` cleans old history with it).
  An old unsent session with mode "flight" is shown as "trip" (`updatePlanner` in `discover.js`).
- Stages come from the `kind` of tracing events, never from their text: `road` = Roads; `paths` = Possible routes; `train`, `flight` = Live trains and
  flights; `compare` = Comparing prices; `queue` = waiting for a free place. Events with a parent and unknown kinds are ignored. `core/tracing.py` does not change.
- Possible routes and live checks alternate, so both stay active and are ticked only when `compare` starts. No tick is ever undone.
  With no live check: "Nothing to check".
- A check line: icon, "A to B", then "30 found", "None found" or the reason. `found` = trains running that day (not cancelled, unreserved ones included) or flights.
  Never "available". The day is shown when it differs from the form's day.

### Steps
1. Events: kinds in `travel/run.py` and `travel/search.py`. Road output `rough`. Check inputs `start`, `end` (hub names) and `day`; output `found`, or `reason` on
   error (then re-raise). `Spent` gives status "skipped", not failed. Nothing typed by the traveler in any event.
2. Tab, with `voyager.css` selectors for `a` (explicit, no `:is(a,b)`), then `scripts/build_dark_theme.py`.
3. Name in all places.
4. Card markup in `#progress-view`: trip header, track, `<ol id="stages">`, elapsed time, one hidden `role="status"`. Keep `#progress-heading`, `#elapsed`, `#run-problem`.
   Do not use the classes `steps` or `step`.
5. Logic in `travel.js`: state keyed by `node`, header filled from the form with textContent, status announced only when a stage is first reached.
6. Look in `travel.css`, theme variables only. Fixed space for the newest 4 checks. The vehicle loops with `transform` (no percentage); its icon follows the running
   check and changes on `animationiteration`; it stands still with reduced motion. No layout jumps, 320 px to desktop.
7. Failure: running lines and their stage become "Stopped", failed checks keep their reason, retry clears the card. One failed check does not fail the run.
8. All Python tests, four browser suites, screenshots in both themes. Then deploy: only the route planner's files and these home page lines, never the unfinished chatbot
   changes. `RAILCORE_API_KEY` and `GEOAPIFY_API_KEY` must be in Render first. Check the live site and its memory; revert if there is a problem.

### Added while building
- Route planner has its own `route` icon, the same in the tab and the sidebar.
- Page change animation, asked for by the user: `@view-transition` in `voyager.css` (every page loads it; a page without it makes the browser log an error),
  names and timing in `appearance.css`. The shared photo, the form card and the logo glide, the rest fades, 0.7 s (0.42 s was too quick to notice). Off with reduced motion.
- CSS and JS are sent with `Cache-Control: no-cache` (`main.py`), so a browser asks for a newer file each time. Without it, old styles stayed after a change.

## Approved 26 Dec 2026. Home page: forms first, chat as the helper

Planned by Opus 5.6, built directly to save usage. Each thing has one place: plan in the centre, chat at the bottom right, old chats on the left.

1. Cards show an action ("Start planning", "Find routes") as decoration; the title stays the only link. Photos under "Need ideas?".
2. A place opens `/plan#to=...` ("Plan a trip to Goa"). It replaces the destination of an old draft, clears its airport and run, keeps the rest, then removes the hash.
3. Menu: Home (leaves full-screen chat), Discover, Saved, Recent chats. No copies of the cards. The big button is "New AI chat" (`#new-trip`), asked for by the user in place of a small +.
4. "Live workflow" and "Trip details" only in full-screen chat; leaving it closes the workflow panel.
5. "Back to home" on /plan and /travel.
6. Dark theme rebuilt, browser suites, light and dark, phone and computer. Publish only after the user has seen it.

## Approved 26 Dec 2026. Hotels and Itinerary pages

Planned by Opus 5.6, built by Sonnet. Two new home cards, each with its own form page. Search tools and our own Python only, no AI call. Plan my trip, Route planner and the chatbot must not change behaviour. Do not touch core/, voyager/ or tests/test_voyager5.py.

**Design.** One package `finders/`: `web.py` (page, check and stream routes, same sign-in, `charge`, `slot` and lock as `travel/api.py`), `common.py` (shared checks), `hotels.py`, `itinerary.py`. The two tools never import each other, so a new idea in one cannot break the other. Place choice reuses `/travel/places` (India only); search with label + ", India". Progress streams through `live_turn` and `kept_open`. No lists or rules for a city or wish. Unknown prices and hours are said plainly, never guessed.

**Hotels.** Required: place, check-in, check-out (1-29 nights), adults (default 1). Optional: child ages 2-17 (at most 9 people), total stay budget in rupees, type, facilities (the existing 13), order (best match or lowest price). Shows name, stay total, tax included or not, rating, reviews, facilities, check-in/out times, link. Unknown prices form a separate group, never "within budget". Says how many were removed by facilities or budget. "One room for everyone"; no rooms field. 1 search; a repeat within 60 min uses the cache, also after changing budget or facilities.

**Itinerary.** Required: place, first day, last day (1-10 days, same day allowed), pace (default balanced; 1, 2 or 4 visits a day). Optional: up to 2 interests in the user's words, searched as "{interest} in {place}". Shows per day: visit times, that day's hours or "Hours unknown, check first", travel minutes (marked if estimated), rating, link; then places left out and empty days. Places without coordinates are listed, not scheduled. No local_cost. 1 search + 1 per interest, +1 if the general search finds nothing.

1. `common.py` and `HotelForm`: date, people and budget checks. Test each field error.
2. `hotels.py`: call `trip_agent.search.hotels` with a small object (`abroad=False, country=None`), then split by budget. Test with a patched provider: unknown price, no match, cache hit = 0 searches.
3. `web.py`, registered in `main.py` beside the travel routes. Test 401, limits, 422 shape, provider failure.
4. `web/assets/finder.js` (place choice, steppers, errors, stream reader; `travel.js` stays as it is), `web/hotels.html`, `web/assets/hotels.js`. Offline browser test `tests/finder_browser.cjs`.
5. Hotels card, CSS (four in one row on computers, as the user asked later; 2x2 in narrow windows; one column on phones; low cards with icon and short text, no buttons), dark build, `scripts/sync_preview.py` gets `finders`, `evaluation/plan_site.py` gets fixtures (`evaluation/finder_fixtures.py`), `tests/browser.cjs` card count. Hotels is complete here.
6. `trip_agent/search.py`: add public `interest()` around `_maps`. Gather general and interest places in turn, no duplicates, at most 58 plus the centre. If one interest fails, keep the rest and say so. Test search counts.
7. Schedule with `road_matrix` and `agents/schedule.py build_days` (`hotel=None`); give it copies of places with hours normalised through `trip_agent/days.py openings`, show the provider's text. Test closed day, split hours, past midnight, unknown hours, one day, too few places.
8. Itinerary page, card and browser test; then every suite.

## Approved 26 Dec 2026. Open sign-up with email or Google

Built directly, without agents, to save usage. No guest pass (invite code) any more.

1. Email sign-up: email, new password, username. The recovery code stays, because no email service exists; emails are not checked. Log in with email or username. Existing accounts keep working. The first account still needs the owner code.
2. Clear Log out on the home page and the form pages.
3. "Continue with Google": code flow on the server with state, nonce and PKCE. We keep only Google's ID number and the username. A Google account is never joined to an email account by address, since addresses are unchecked. The button shows only when GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are set.
4. 5 searches a day for each user (USER_SEARCH_DAILY changes it), none for the owner.
