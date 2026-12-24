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
