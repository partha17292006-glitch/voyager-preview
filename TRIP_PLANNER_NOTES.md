# Trip planner changes

## Voyager 5 conversational engine, 23 December 2026

- Added `VOYAGER_ENGINE=v5`: one chat agent that builds a trip plan by conversation. It serves exactly the requested scope (flights, stays, things to do or a full trip) and asks only for details those services need. See [the v5 guide](docs/VOYAGER_5.md) and [PLAN.md](PLAN.md).
- Python keeps a per-chat Trip Plan with confirmed facts, results, selections, itinerary and estimate. Search requests come from those facts, so services share dates and party. Changed facts mark results stale. Itinerary and pace edits reuse saved places.
- Facts need the traveler's own words. Live Groq checks caught 9 January saved as the 10th and as 2026. Saved calendar dates must now match the stated date, and a date without a year means the next one.
- Added a worldwide airport index for cities outside India and the live Trip Plan panel. Earlier engines are unchanged.
- Offline: 265 Python tests (8 PostgreSQL skips) and both browser suites passed. Live Groq with simulated providers: flight, Hinglish stay, undecided and full-trip chats used 2–4 model calls on most turns. One flight turn hit the Groq rate limit before the date fix and kept its saved facts. Real SerpApi results were not used.
- Correcting the destination after a finished plan keeps the other facts, clears the old country, chosen stay, itinerary, skipped places and estimate, and refuses costs until a new search. Udaipur had no airport because the Indian city list drops duplicate names. Indian airports are now a fallback in the world index.
- `VOYAGER_ACCOUNTS=off` runs locally without sign-in. Render ignores it.
- Hardening (see PLAN.md): each saved fact cites its own words, and only the latest message can change a confirmed fact. Relative dates are computed by code from an anchor. Calendar dates need their day in the quote. Money amounts in replies must match tool results, with one rewrite and then a caution. Budgeted complete trips always get an estimate. Dependencies and trip-end alternatives are tables. Notes keep lasting wishes. Assumptions appear under "Please check". Airports match airport names, and Indian former names are mapped. `evaluation/v5_simulate.py` replays 13 simulated travelers. Offline: 278 tests passed (9 PostgreSQL skips) and both browser suites. Live Groq: the flight-only traveler passed with the new quote format; three others stopped at the Groq rate limit and were not judged.
- The LLM judges, code fetches facts, 24 December 2026 (see PLAN.md): saved facts no longer need the traveler's exact words, date-phrase patterns are gone, and wishes stay in notes for the model to judge. The model can search stays and things to do in its own words (`look_for`), compared dates can be relative, dates show their weekday, previews say they are partial, and replies are checked for real option names as well as amounts. A flight on another day cannot replace a saved date. Rule from Partha: never add a hardcoded attribute or rule for one kind of request. An unseen-message check with the real model got 5 of 11 right before the last general fixes, which are not yet proven live.
- Usage meter, 23 December 2026: a hosted v5 prompt failed in 86 ms with "The model usage limit was reached". The app's own meter counted cached prompt tokens, which Groq does not count, and a full-trip prompt re-sends about 12K tokens over three calls against an 8K-per-minute default. The meter now counts uncached tokens. Defaults rose to 30K tokens and 30 calls per minute, 500K tokens and 300 calls per day, and 150K tokens and 80 calls per person per day. Search limits are unchanged because they follow the SerpApi quota.
- On request, every usage limit (messages, model calls, tokens, searches) is now unlimited unless a VOYAGER_* variable sets it. A hosted chat had hit the 20-messages-a-day default. Groq and SerpApi quotas still apply, and usage is still counted.
- A hosted Bhubaneshwar-to-Delhi chat took 9 messages without a search. The model asked the traveler for "exact words", one unsupported field discarded every fact in the save, an airport code did not count as the origin, check-in was asked before the flight date, and "cheapest day next week" got a request for a fixed date. Saves now keep supported facts and skip the rest, the prompt forbids asking for wording and compares up to six dates for a period, and misspelled Indian cities count for rupees. A replay reaches the search in three messages.
- Chats can be deleted from the sidebar with a trash icon (hover or focus on desktop, always shown on touch screens). Signed-in deletes reuse DELETE /account/trips/{id}, which already removed turns, evidence and checkpoints; local chats leave browser storage only. The Manage access delete button was removed.
- Dark mode: scripts/build_dark_theme.py generates web/assets/dark.css from the light stylesheets by reversing each colour's OKLab lightness and keeping its hue, so it follows CSS changes instead of drifting. Run it after editing a stylesheet; tests/test_dark_theme.py fails otherwise. appearance.js runs in <head> so the saved theme and sidebar state apply before the first paint. The sidebar now slides closed (Ctrl+B) and resizes from 200 to 400px; the old `.app.rail-folded` rules in voyager.css are unused.
- A pre-existing mobile issue remains: after a chat starts, the top bar overflows a 390-pixel screen by about 60 pixels.

## Typography, copy and motion, 23 December 2026

- Paired locally served Fraunces headings with DM Sans body text. Gave sign-in, the planner, destination guides and replies a clearer hierarchy. Updated the examples for each planning mode. Destination cards now show the suggested trip length.
- Added a drawn headline underline, a sliding mode indicator, directional gallery transitions, save feedback, dialog entrances, planning dots and new-message motion. Motion is decorative and respects the device's reduced-motion setting. Earlier chat bubbles stay still as new ones arrive.
- Made short fare tables fit narrow screens and preserved scrolling for longer comparisons. Checked a four-column example at 375 pixels. Added browser checks for heading motion, carousel cleanup, planner selection, draft preservation and reduced motion.
- Kept the photography, model prompts, travel providers and account storage unchanged.

## Traveler experience and saved places, 23 December 2026

- Redesigned sign-in, the home screen and the chat composer for desktop and mobile. Full trip keeps the original prompt. Flights, Stays and Itinerary add the selected mode to the first message only. Follow-ups stay untouched. Trip details opens with the corresponding scope.
- Added nine curated destinations with filters, local photographs, suggested highlights and editable drafts. Browsing, saving and drafting make no model or travel-provider requests. These ideas carry no live prices or availability. Photo sources and font licenses live in the assets directory.
- Saved destinations share the existing private, revision-checked account library with trip versions and preferences. The backend accepts up to 100 short destination identifiers. Existing libraries still load without a migration. Local guest mode keeps saves in that browser.
- Added recent-trip title filtering over loaded history, a dedicated editor for Trip details defaults, and a clearer owner usage and invitation panel. The travel tools, model configuration and authentication rules are unchanged.
- Verified signup, invitations, two-account isolation, favorites across reloads, preference defaults, draft handling, mode scope, chat retries and live workflow in Chrome. Python discovery ran 239 tests with 231 passes and 8 skipped because no isolated PostgreSQL test database was configured. Offline tests used fixtures and SQLite. Reviewed desktop and mobile screenshots.
- Pushed preview commit `53e92a1` to GitHub. Verified the new public sign-in and five deployed assets against the local build. Render reported accounts ready and chat enabled. No production chat or traveler account was used for verification.

## Private beta infrastructure, 23 December 2026

See [the Render and Neon guide](docs/DEPLOY_RENDER.md) for first sign-in, rollout and limits. These notes supersede earlier statements about anonymous access and browser-only persistence.

### Verified rollout

The preview repository received commit `7336f7e`. The hosted homepage returned HTTP 200 with the private setup screen. Its health endpoint reported `accounts=setup_required` and `chat_enabled=false`. No external database, hosted owner credentials or provider keys were configured during this rollout. The local test site runs on [port 8002](http://127.0.0.1:8002) using `voyager-accounts-local.db`, separate from the earlier port 8001 preview. Repeat that local launch in PowerShell with `$env:PLANNER_DB="voyager-accounts-local.db"` and `venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8002`. The local setup command generated a private owner code in the ignored .env file. Never share it or reuse it on Render.

All 239 backend tests passed, including tests on a disposable PostgreSQL 17 database and SQLite. Both Chrome suites passed with simulated providers. The temporary database was then stopped and removed. No live provider or production capacity test was performed.

- Added invite-only registration, Argon2id password hashes, one-use recovery codes, seven-day revocable HttpOnly sessions and owner controls. The owner can cancel unused invitations, disable or re-enable accounts and see aggregate usage. Account changes in another tab cannot write to the new account under the old tab’s identity.
- `core/accounts.py` owns account access and transcript APIs. Authenticated users only provide a trip ID. The server binds it to the verified account. Saved preferences and plan copies use revision checks. Reports and streams share the auth boundary. Historical anonymous chats remain separate.
- `memory/storage.py` uses the same PostgreSQL database for LangGraph checkpoints, the evidence journal, sessions, trips, saved plans, exact-query inventory cache, quota windows and queue leases. Local SQLite remains available. Startup migrations run once per database. Use a direct, dedicated encrypted PostgreSQL connection on Render. The hosted application locks itself if permanent account storage is missing.
- `core/capacity.py` handles bounded admission, per-user fairness, attempt limits and reported token counts. Turn retries return the stored answer for the same request. Reusing a turn ID with a different request returns a conflict. Specialists still run concurrently inside an admitted turn. Provider calls and retries consume limits, including calls from parallel branches. Completed model calls supply token counts when available. Live limits can still be reached. No supervisor or specialist prompt changes were required.
- Tests use injected models and travel providers. Run `venv\Scripts\python.exe -B -m unittest discover -s tests -q` and `npm.cmd run test:browser`. Optional `TEST_PG_URL` must refer to a disposable localhost PostgreSQL database with schema creation rights. Tests create and drop only isolated random test schemas. Keep this setting out of production.
- On a fresh checkout use `venv\Scripts\python.exe scripts/setup_local.py` before the local launch. Read the local owner code in .env for first registration. Use separate credentials for the hosted site. Offline test apps use an explicit in-memory database and the earlier test session contract.
- After tests, `venv\Scripts\python.exe scripts/sync_preview.py` copies only runtime assets and deployment notes to the existing preview checkout. Review its diff and any obsolete files before committing. This script never pushes. Keep secrets, test directories and local databases out of Git. Database snapshots, public signup, billing, automatic backups and background jobs are outside this private beta.

## Voyager 4.0 specialist tools, 22 December 2026

The local preview at `http://127.0.0.1:8001/` now uses `VOYAGER_ENGINE=specialists`. The chat API, manual form, saved conversations and evidence catalog keep their previous formats. The `/health` endpoint reports the active engine and whether a chat model is configured. To restore the previous chat behavior set `VOYAGER_ENGINE=agent` and restart the server with the same database. The preview uses `voyager-preview.db`.

### Where the instructions live

- [Supervisor](prompts/supervisor.py) asks for a self-contained natural-language brief per requested service. The [tool descriptions](prompts/tool_descriptions.py) explain delegation. The older engine still uses `core/prompts.py`.
- [Flights](prompts/flight_agent.py), [hotels](prompts/hotel_agent.py) and [activities](prompts/itinerary_agent.py) each have a separate system prompt. The specialist sees the relevant brief, date, timezone, scoped saved evidence references, search allowance and private functions. Its temporary messages do not become the chat history.
- [Delegation](tools/specialists.py) exposes one `travel_tool` with optional `flight_task`, `hotel_task` and `itinerary_task` strings. The supervisor also has date, location, memory, query, calculation and presentation tools. A flight-only brief starts one flight agent. The other two agents consume no calls. Independent agents run concurrently, check their first requests before provider work and merge evidence in a stable order.
- [Service functions](tools/specialist_search.py) use the existing search adapters, evidence checks, cost arithmetic and scheduling engine. Compatible full trips get a comparison with costs and schedules. An itinerary can use explicitly linked saved quotes. Multiple unresolved alternatives may need narrowing before computing a compatible combined itinerary.

### Behavior and limits

- The flight agent can request a batch of up to six dates. Identical and overlapping same-route calls in one round share work when their filters are compatible. Strict nonstop-only requirements remain filters. The comparison uses the cheapest returned nonstop and connecting fare on each date, computes savings for the whole party, then checks the threshold before rounding. Missing categories remain unknown. Provider coverage can be incomplete.
- `FLIGHT_SEARCH_LIMIT`, `HOTEL_SEARCH_LIMIT` and `ACTIVITY_SEARCH_LIMIT` default to 6, 2 and 2 SerpApi attempts per turn, including retries. Cached data can be reused. Optional routing calls are separate. The model preview defaults to 12 rows and is subject to `TOOL_RESULT_CHARS`. Display counts are independent of preview length.
- Each specialist gets at most three model rounds, with the last reserved for synthesis. Supervisor and specialists share a 65-second processing budget and coordinated cooldowns. Transport retries can mean more actual requests than rounds. A timed-out in-flight model request may still finish at the provider. Groq quotas still apply.
- When a model stops after a successful search, verified quotes or schedules can be shown directly. Check the workflow inspector for a redacted brief preview, internal functions, remaining allowance, provider outcomes and timing. The workflow distinguishes model rounds from model request attempts. The preview truncates free text to 120 characters.
- The supervisor generates the brief at runtime. It can still omit a preference or misinterpret a request. Model-generated recommendations are not independently certified. Verify prices and availability with the provider before booking.

### Verification

The offline suite passed 223 Python tests and the browser harness. Fixtures cover four date searches, overlapping requests, strict versus conditional nonstop rules, exact savings boundaries, simultaneous branches, single-service follow-ups, budgeted plans, session separation, partial provider failures and rate-limit fallback. The installed Groq adapter was exercised using a mock HTTP transport and no paid requests.

Run `venv\Scripts\python.exe -B -m unittest discover -s tests -q` and `node tests/browser.cjs` from the project root. Run `venv\Scripts\python.exe -B -m evaluation.specialist_eval` to compare the two engines on the same simulated Bhubaneswar to Delhi search.

| Scripted four-date run | Model rounds | Flight lookups | Local elapsed |
|---|---:|---:|---:|
| Previous agent | 2 | 4 | 20.6 ms |
| Specialists | 4 | 4 | 21.2 ms |

These times measure one local fixture run. They do not predict live latency. Scripted models supply no token measurements and cannot establish real language understanding. For optional live model evaluation with synthetic travel providers, add `--live-model --engine specialists` and choose `--case original`, `--case explicit` or `--case mixed`. This sends synthetic test messages to the configured model and uses its quota. Review the actual recommendations as well as the measured search coverage, token usage and timing.

## Supervisor tool workflow, 21 December 2026

- Updated the active chat prompt in `core/prompts.py` and the tool descriptions in `tools/chat.py`. The supervisor separates questions about previous actions, general advice and requests to plan travel. History questions use recorded outcomes. A failed attempt cannot establish a successful comparison.
- For a complete trip, reuse compatible results and search for missing services together. Pass actual flight, hotel and activity IDs to `compare_plans` and show its daily schedules with `present_results`. For visits alone use `build_itinerary` or `optimize_routes`. A flight and hotel request by itself needs neither activities nor a full comparison.
- The instructions require evidence before quoting prices, respect exclusions and call for a partial answer when a dependency fails. The model still chooses calls. No mandatory router, extra intent pass or stored trip profile was added. A workflow marked complete describes execution and does not certify the answer.
- Added regression tests for the active prompt, failed tool history and completing a trip from prior quotes with one activity search. Scripted tests check the contracts and data flow. Live decisions can vary with model and quota.


## Readable chat results, 21 December 2026

- The original three-date reply included a Markdown comparison followed by 31 structured flight options. The browser previously printed the comparison as plain text. It now renders tables, headings, emphasis and lists, including in existing conversations after a reload.
- For multiple departure dates, each full flight table opens independently. Its summary shows the date, number of displayed options and lowest priced option in that group. Comparisons use the stored option prices without another provider request. The assistant's written claims are unchanged and may differ from provider quotes.
- Bundled Marked 15.0.12 and its MIT license under web/assets/marked. Only the lexer is used. The renderer creates DOM nodes from known token types, treats HTML as text and checks links. The browser suite covers nested controls, price summaries, link handling and a 375-pixel viewport.

## Conversational supervisor, 21 December 2026

- Replaced shared trip edits in default chat with a conversation and an index of prior evidence. Kept manual Trip Details and the earlier engines available. See the [architecture and example](docs/VOYAGER_3.md).
- Implemented a single parallel search tool with complete inputs per request, including date alternatives. Separate native search calls share preflight and run in the same pool. Each call receives its own result. One invalid search blocks the batch before provider usage.
- Added explicit result references for filtering, budgets, route planning, itinerary building, plan comparisons and card selection. Kept row preview limits separate from the number the traveler wants to see.
- Updated workflow inspection, date labels and card selection. Stored quote evidence survives interrupted model replies. The initial live check caught a missing service discriminator. The tool schema now exposes the service enum inline. A second check caught invented mandatory hotel amenities, so those filters require traveler wording.
- Added [offline regressions](tests/test_chat.py) with synchronized workers, provider errors, separate traveler counts, date ranges, reuse, isolation and result limits. The prior supervisor tests run in classic mode. Browser tests cover selecting a saved chat result. Live Groq checks used synthetic conversations and simulated providers. The hotel replay retrieved Delhi stays for two guests once, then Groq throttled the final summary. Displayed results survived. The bounded retry waits only for the model, with a one-second margin on the provider delay. A subsequent replay completed after one quota delay and no repeated hotel lookup. Its prose also mentioned the previous flight, so the evidence index now precedes the recent conversation and the supervisor is instructed to answer only the current request. The next replay focused on hotels but incorrectly described the full-stay price as nightly and changed a local filter between two provider calls. Added explicit stay-total labels to previews and cards and a thread-safe quote cache for identical hotel requests in one turn. Tested both fixes with simulated data. Model wording can still vary.

## Supervisor and parallel tool calls, 21 December 2026

- Simplified the default agent to a supervisor and tool loop. Removed automatic completion retries and reply replacement. Old pending services and objectives no longer steer follow-ups. The optional structured planner still runs separately.
- Rewrote all 11 tool descriptions. Searches accept dates, cabin and preferences directly. Independent services and alternative dates share a parallel search, and one display call can queue several service cards. The model chooses the services and display counts.
- Preserved confirmed trip facts separately from previously compared departure dates. Known airport codes alone cannot trigger a hotel or activity lookup. This input check does not verify every property's geographic location.
- Replayed the saved flight-to-hotel switch with scripted model responses, without changing the database. The tool requested hotel check-in details. Added tests for grouped calls, exclusions, dates, premium cabins, missing details and interrupted searches. The synthetic evaluator accepts inline facts without calling providers.
- A live Groq check with simulated travel providers requested both services in one search and showed one flight and one stay. A repeat after adding grouped display hit Groq's rate limit before presentation. Grouped display and resuming after model failure were checked offline. The new fallback reports saved counts when a model request fails before display.
- [Workflow guide](docs/VOYAGER_3.md) ? [Supervisor](core/supervisor.py) ? [Tools](tools/travel.py)

## Native supervisor and independent alternatives, 20 December 2026

- Switched the default from `planner` to `agent`. The active system prompt is a short travel-planner identity. The model receives all 11 tools on its first call and chooses its own actions. It can include the traveler's intent in a normal update or search. No extra model call generates that paragraph.
- Added parallel comparison of dates, airports, cabins and stays. Searches use independent copies of saved details, share existing provider limits and save results separately. A repeated presentation updates its existing comparison card. A query for a specific service can proceed without a separate objective declaration.
- The first Groq run compared all three dates but displayed duplicate sections. A separate follow-up test exposed a loop around missing objectives and hit a rate limit. After the fixes, Groq handled the misspelled Bombay to Bhubaneswar request, asked for the date and compared December 24, 25 and 26 from the follow-up alone. Three simulated fare requests ran. The saved departure remained unset. The successful exchange used five supervisor rounds across the two messages, including a presentation call. No live flight prices were checked.
- [Supervisor guide and limits](docs/VOYAGER_3.md) and [native alternative tests](tests/test_alternatives.py). Earlier entries refer to previous engines.

## Destination corrections and conversation evaluation, 20 December 2026

- The Bombay to Bhubaneswar chat failed when a proposed clear operation contained an unknown field. On the next turn the inspector reported a simultaneous clear and set, followed by an invalid calendar representation. No travel provider ran on those two turns. The inspector does not store the exact invalid field.
- The planner schema now enumerates fields that may be cleared. Unknown entries go through planner correction before any trip edit. A quoted replacement supersedes a redundant clear. Read-only answers and inspections discard incidental trip facts before parsing them. They still cannot authorize a provider search, release or reset.
- A reproduced spelling failure affected both endpoints together. The local resolver can now use two unambiguous directory matches on the same route. Unresolved airport questions are surfaced instead of a generic prompt. Multiple competing departures require one choice. Searching multiple dates together remains unsupported.
- Added [60 conversations with 155 messages](evaluation/CHAT_SCENARIOS.md) and [offline and live replay instructions](evaluation/README.md). Only the four-turn destination correction was sampled with Groq in the new runner. The first run exposed the spelling issue, and the repeat completed all four turns with 14,319 reported tokens and simulated fares. No change was made to the user's existing saved trip.

## Follow-up validation, 20 December 2026

- The failed `bbi to shilong` turn reached the time-quote check twice and made no travel API calls. The trace did not retain the rejected model values. A repeated date and a genuinely unsupported date could previously produce the same error.
- The planner now compares proposed edits with the active trip. A repeated saved date or recognizable earlier time phrase can be ignored without recalculating a relative date. An unsupported change prompts a focused question and blocks searches while keeping valid details. A literal ISO date in a current date quote takes precedence over a conflicting model calculation.
- Read-only and selection requests can include unchanged typed trip fields. Unchanged cabin, direction, nonstop and mandatory amenity values can be reused without another quote. New restrictions still need evidence. Clear operations and separate trips cannot use the old value to bypass validation.
- Extra route fix for the reported input. A known Indian airport code can be supplied in lowercase. A missing doubled letter in a long city name can be restored only with a known Indian endpoint and a unique directory match. A city search can still compare nearby airports.
- The two-turn Groq check used simulated fares and a disposable database. Both turns completed with a planner call and a review call each, retaining 25 December 2026 and cheapest-first ranking. No live flight availability was checked. Offline regressions also cover midnight rollover, conflicting edits, resets, read-only turns and ambiguous spelling. The full run passed 170 Python tests, 59 legacy evaluation scenarios and the browser checks.

## Flight validation and saved-trip lookup, 20 December 2026

- The Bhubaneshwar to Meghalaya trace rejected a model-supplied airport override, then rejected the retry's incomplete date. A separate saved-trip question failed twice because the model omitted the memory task.
- The planner now asks for one location per endpoint. The route resolver chooses nearby airports unless the traveler supplies a code. On a known Indian route, one extra letter in a long city name can be corrected when exactly one directory entry matches. Ambiguous names retain the existing resolution path.
- A complete relative date phrase can supply a missing anchor through the shared calendar resolver. An unresolved date triggers a focused question while keeping valid trip facts. Read-only inspection without a named task uses current-trip memory and handles an empty chat.
- Verified the original flight message with Groq and simulated fares. The test resolved 25 December 2026, searched only flights and compared BBI to SHL, GAU and IXS. Meghalaya uses Shillong as the reference for ground estimates. The check used two model calls and 4,316 reported tokens. No live fares were fetched.

## Planner and executor migration, 20 December 2026

- Set `planner` as the default chat engine. Retained the earlier supervisor as `agent` and the original extractor as `legacy`. Existing SQLite checkpoints, session isolation, manual forms and travel adapters are reused.
- The model declares the trip objective, service scope, facts and optional dependent tasks. Python validates, reuses evidence, searches the requested services in parallel and builds the cards. The review can request one bounded refinement. A late model failure leaves verified work available.
- Added an execution plan and dependency details to Live workflow. Validation shows resolved dates and blocking reasons. Incomplete objective checks appear as partial. Planning replies use verified records and disclose the flight direction.
- Tested the original Delhi wording with a scripted model and a paraphrase with live Groq and simulated providers. Early runs exposed invalid output, hard filters inferred from preferences and a duration incorrectly reused as a return offset. The last synthetic Groq run completed four days across all three services in two supervisor calls and 4,271 reported tokens. This is one observation, not a guarantee. Groq inferred round-trip travel without explicit confirmation. No live fares, rooms or opening hours were verified.
- The [workflow guide](docs/VOYAGER_3.md) covers the current contract, limits, testing and rollback. Earlier entries below describe historical versions.

## Objective tracking and completion validation

- Kept one supervisor and eleven tools. `update_trip` captures the requested outcome and explicit exclusions. A search can cover a subset without changing the goal. The original user turn stays in the session journal. Corrections and new trips respect session boundaries.
- Added [objective checks](core/objectives.py) before a planning reply is accepted. Missing evidence, missing presentation, unmet itinerary length and budget comparison are tracked separately. A visible plan bundle can satisfy multiple outcomes. Clarifications, empty inventory and provider failures are distinct from successful delivery.
- Rejected drafts stay out of chat history. One bounded correction can recover unfinished work. The latest observation carries progress information when space allows. The server prepares the planning confirmation from displayed data. Advice remains model-written. No mandatory extra model call was added.
- The chat response exposes completion status. Live workflow shows the objective, validation outcome and any repair. Incomplete work is labeled partial. The scoped checkpoint retains evidence and progress for follow-ups.
- Added regression tests for the Mumbai to Delhi request, alternate phrasings, narrowing, corrections, exclusions, interruptions, session isolation, limits and replay. The [workflow guide](docs/VOYAGER_3.md) covers the contract, test commands and supported limits.
- Both reasoning settings identified the complete objective in a synthetic relative-date check. Both inferred unsupported facts. The medium run used 6,199 tokens over three rounds. Kept low as the default. A conflicting checkout after the last travel day now blocks a new provider search and asks for clarification.
- Live GPT-OSS 120B testing used simulated providers. The model requested all three services, but Groq throttled the later planning rounds. Verified partial results survived. A fully successful live itinerary is still unverified.
- Passed 140 Python tests, 59 offline scenarios and the headless Chrome checks. Both local servers returned HTTP 200 after restart. The objective workflow runs on port 8001. Port 8000 keeps the legacy planner.

## Groq free-tier setup

- Switched this deployment to Groq's `openai/gpt-oss-120b` with low reasoning effort. OpenAI remains available by explicit selection. No automatic cross-provider fallback is enabled.
- Before any results exist, send six relevant tool definitions. The other five appear when Voyager has data to work with. This preserves the supervisor's choice of services. The first call on the same synthetic flight request went from 2,335 to 1,680 input tokens, about 28% fewer.
- Set a 4,000-character model preview budget and retained the 12-row cap. Common preview values appear once, and older duplicate or oversized pages can be reopened from the saved dataset. Full results and display quantities stay independent. See the [workflow guide](docs/VOYAGER_3.md).
- Verified 127 tests and 59 offline scenarios. A live Groq check with a simulated flight provider resolved the departure date, searched once and displayed two economy flights. Five model responses used 11,530 tokens in total. Groq requested waits of 5 and 20 seconds. The account reported a limit of 8,000 tokens per minute.
- A separate full-trip check resolved the relative date and requested all three services, but failed validation. The model used airport codes in place of city names, omitted the saved service scope and added unstated cabin and night values. The check stopped before a travel search. No live fares or complete itineraries were verified.

## OpenAI integration

- Added GPT-5.4 mini through the installed LangChain OpenAI client. The agent uses the existing travel tools and the legacy planner keeps structured output. Both use the selected provider for airport resolution. [Model setup](docs/VOYAGER_3.md#model-setup) explains how to switch providers.
- Kept all keys in the backend environment. The model client requests no stored completion. Voyager still saves local trip history. Failed requests never transfer a conversation to a different provider.
- Confirmed model access with OpenAI. The live generation request returned `credit_balance_exhausted`. Voyager now distinguishes billing failures from short-term throttling and avoids waiting or retrying when the balance is exhausted.
- Added offline HTTP tests for both planner integrations, tool round trips, provider selection, missing credentials, API failures and non-disclosure of provider diagnostics.

## Traveler intent and prompt redesign

- Both planners share one [travel policy](core/prompts.py). The supervisor instructions went from 659 to 174 words. The legacy extractor went from 823 to 179. These counts exclude tool schemas, which grew to preserve field meanings and valid null values. They do not measure billed tokens.
- The current request stays verbatim. The planner sends saved trip details, pending work and recent conversation as separate data. It uses up to six earlier messages with up to 600 characters each, redacts common secrets there and respects the trip boundary.
- A full plan includes travel, accommodation and a daily activity itinerary. Travelers can narrow the scope, correct a fact or ask about existing results. The model chooses the tools. Python still handles calendar arithmetic, validation and evidence.
- Groq rejected an unspecified budget because the tool schema stripped null even though Python accepted it. The schema now preserves nullable fields. The existing single retry can name a rejected field from the local schema without replaying raw provider output. No new model round was added.
- Live synthetic checks showed that the model can still make invalid choices. A flight-and-hotel request passed. A full trip produced an invalid budget mode, and Groq rate-limited the next check. The targeted retry change has offline coverage. Full-trip behavior still needs live verification.
- All 120 tests and 59 scripted scenarios passed offline. Both local servers returned HTTP 200 after restart.

## One search tool for independent services

- Replaced three model-facing search definitions with `search_travel`. The model chooses one or more services. For `{"services":["flight","hotel"]}` the flight and hotel lookups can overlap and the activity worker stays idle.
- Validate the scope before starting providers. Reuse compatible results independently, preserve successful results on a partial failure and show the service branches in Live workflow.
- Return one result to the supervisor. The model preview shares the configured row and character limits across services. Full datasets remain available for presentation. Scheduling and comparison are separate decisions.
- The [tool guide](docs/VOYAGER_3.md) describes the service list, scoped refresh, activity focus and combined response format.
- Verified 113 Python tests, all 59 offline scenarios and headless Chrome. The concurrency tests require the mock providers to meet at a barrier for every service combination. These checks use scripted model calls and no live Groq quota.

## Free-text preferences

- Changed `flight_preferences`, `hotel_preferences` and `activity_preferences` to optional strings across the model tools, trip data, saved profile and form. Existing lists load as text, including stored search criteria. This supersedes the earlier list format below.
- Kept required hotel amenities as a list and preserved the existing structured limits for prices, dates and cabin. Clearing a preference leaves other fields intact.
- The agent uses the existing model loop to weigh preferences against result previews. It can send a short sightseeing focus to search, choose cards in order or build a plan from a filtered dataset. Direct form search uses literal matching without calling the model. See [the tool guide](docs/VOYAGER_3.md).
- Fixed hotel scoring so the length of a sentence cannot dilute its weight. Long preferences are preserved in agent context and memory retrieval even when the inspector shows a shorter preview.
- Checked 105 Python tests, the Chrome form and both running API schemas. A live two-turn Groq test saved “I love historic palaces but want to skip museums” as text and asked for the missing stay length. The live test used simulated travel providers. A previous run missed the expected preference, so the supervisor now explicitly saves new facts before asking for missing details.

## Groq preference handling and recovery (earlier version)

Groq rejected a single activity preference before Voyager could run the tool. The old error suggested checking the model, even though authentication had succeeded.

- The `update_trip` schema now accepts either one string or a list for activity, flight and hotel preferences and hotel requirements. Voyager stores each as a list and rejects invalid item types.
- When Groq reports `tool_use_failed`, the supervisor asks the model to correct its arguments once. It preserves completed tool results and keeps the rejected payload out of the retry prompt. A repeated rejection before any work now produces a specific message.
- The supervisor distinguishes a departure offset from a stay length. Searches for a full trip check the required details across all three services before contacting providers. A flight-only request can still proceed independently.
- All 99 tests passed, including a same-request retry and recovery after a simulated flight search. The live check `python -m evaluation.travel_smoke --preferences` used two synthetic messages, an in-memory database and simulated travel providers. Voyager asked for the stay length, saved museums as a list and made no travel searches.

## Voyager 3.1 tool preview

Open the agent preview at [localhost port 8001](http://127.0.0.1:8001). The earlier planner stays available on port 8000. The [tool guide](docs/VOYAGER_3.md) covers the current tools, settings, execution limits and live checks.

- Removed the direct-to-cards shortcut. Every tool call returns to the supervisor, including presentation. The model writes the final reply on successful chat turns.
- Added [saved datasets and views](tools/results.py) for flights, stays and activities. Compatible searches reuse stored results. An explicit refresh requests new data. Existing active flight shortlists can be read with their remaining options.
- Added full-dataset filters, ordering, numeric summaries and comparisons. Choosing a display count, specific positions or all matches is independent of the model preview. The HTML app supports cards, tables and side-by-side comparisons.
- Set `TOOL_RESULT_LIMIT=12` by default. Use `0` to disable the row cap. Character and model context limits still apply. The workflow inspector shows tool calls and quota waits.
- Verified 94 Python tests, 59 simulated travel scenarios, Chrome checks including mobile width, and two live Groq examples with simulated inventory. A request for all 15 saved business fares required no travel lookup. The fresh-search example encountered Groq throttling and completed after waiting.

## Earlier framework changes

- Added a model-driven supervisor, strict tool registry, per-turn duplicate protection, parallel read execution, bounded context and runtime limits. Live workflow shows each supervisor round and tool call, with reported token usage when available.
- Added a session-scoped SQLite evidence journal for new searches, recommendations and selections. Older chat checkpoints remain intact.
- Moved provider adapters to `providers/`, shared contracts to `schemas/planner.py`, model configuration to `config/models.py` and tracing to `core/tracing.py`. Retired the Streamlit client and dependency after transferring its regression cases to the HTML browser suite. Removed generated caches and empty temporary folders.
- Verified the scripted and native Groq tool demonstrations with synthetic inputs.

## Run locally

Use Python 3.13. Your existing virtual environment can run the app. For a fresh environment, run the commands below in PowerShell.

~~~powershell
py -3.13 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
~~~

Use [.env.example](.env.example) as a reference when creating or updating your local `.env`. Set `GROQ_API_KEY` for the chat model and `SERP_API_KEY` for travel searches. Set `TAVILY_API_KEY` for chat searches outside the local airport index. Searches with two explicit airport codes such as BOM and DXB skip that lookup.

Run FastAPI to serve both the HTML frontend and its API.

~~~powershell
.\venv\Scripts\python.exe -m uvicorn main:app --reload
~~~

Open [Voyager](http://127.0.0.1:8000/).

## Live workflow

Refresh Voyager and open **Live workflow** in the top bar. On a phone, use the branching icon. Leave it open while sending a message, or select **View workflow** on a reply. The graph follows the active trip. Expand it with the top-right control, zoom with the footer buttons, or press Escape to close. On smaller screens the panel covers the chat, so send a request first and open the running workflow.

- **Graph** shows the request, supervisor, actual validation and routing steps, parallel specialists and any schedule or budget work. Skipped branches made no new search. Reused branches read saved results. Fast tasks may finish within one browser frame.
- **Timeline** lists observations in delivery order with elapsed time from the server. **Inspector** opens a node's sanitized inputs, outputs, child searches and JSON. For example, enter a flight request with no date, then reply `aftr 10 days`. Inspect **Resolve dates** and **Update trip details** to compare the calculation with the saved fields.
- Model calls count planner invocations. API calls count outgoing travel, lookup and route HTTP attempts, including retries. Cache hits count fare cache reads and completed-turn replays. Reusing saved sections is labeled separately. Failures count failed steps, so an unsuccessful API call and its failed agent can both appear. These counters are diagnostic, not billing totals.
- The HTML client uses authenticated `POST /chat/stream` with the same body as `POST /chat`. Each newline-delimited JSON record contains `type`, `turn_id`, `seq` and `elapsed_ms`. A `start` is followed by zero or more `step` events with node, parent, kind, title, status and allowlisted data. The terminal event is `result` with the ordinary chat response or `error` with a safe code and detail. Invalid input or authentication can fail before streaming. The original JSON endpoint remains available to API clients.
- LangGraph custom events share the existing execution and per-session lock. Losing the stream can leave a run finishing on the server. Retry with the same turn ID to recover the cached result. The trace labels that replay and does not reconstruct missing events. Workflow history is tab-scoped and bounded to 40 runs and about 650,000 serialized characters. Oldest traces are evicted first. The trace omits message bodies, model prompts, raw provider data and headers. It can contain trip locations, preferences, dates and budgets. The ordinary chat and server checkpoints retain their existing storage behavior.
- Run unittest discovery below for stream ordering, permissions, error handling, replay, privacy and checks of both endpoint paths across all 59 offline scenarios. Browser checks used synthetic trips and delayed local provider responses. They do not establish live provider performance.

## Voyager 2.0 phase 6 — Evaluation and fixes

The [evaluation notes](evaluation/README.md) describe the benchmark, evidence and remaining checks. Run `python -m evaluation` from the project root in the virtual environment. The offline scenarios also run during normal unittest discovery.

- The flight adapter checks the requested airports and local departure date in both directions. It discards a return departing before or at the outbound landing time. Missing airport identifiers cannot verify a match.
- The supervisor must explicitly supply the services for each turn. A full trip requests flights, hotels and activities. An empty list can continue an existing request. If the planner has no active request and the service is unclear, it asks which services to search.
- Editing only pace, daily food, entry allowances or extras on a successful full trip reuses the prior quotes and discovered places. The itinerary and expense totals update while selections stay fixed. The reply discloses reuse. A route matrix may still be requested if configured. Submitting the same search again requests a refresh under the usual provider cache policy.
- Retrying the same saved chat prompt and turn ID can return its cached response even when the model key is unavailable.

## Conversational dates

The existing supervisor extracts relative date instructions for complex phrasing, shorthand, number words and mixed-language requests. Each instruction specifies the travel date to change, its starting point, unit and amount. Python performs calendar arithmetic against the configured local date or a confirmed trip date. A return can reference a newly calculated departure. The next named weekday is strictly after the starting point, and a calendar month ends on the last valid day if necessary.

A short unambiguous follow-up such as `aftr 10 days` can use the active flight or stay request without a model call. Fuzzy matching is limited to date tokens. A duration such as `stay for five days` is separate from a date offset. Missing references, conflicting instructions and reported ambiguity prompt a question before provider searches. This is not exhaustive language coverage. Confirm important dates in Trip details, especially for complex or ambiguous phrasing.

## Voyager 2.0 phase 5 and flight follow-ups

- Calendar calculations use the shared date resolver. Quotes already saved retain their original dates. Re-enter the date to start a corrected search.
- Meghalaya uses Shillong as a stated reference point, with Guwahati as a nearby airport candidate. Delhi compares its main airport with up to two arrival airports inside the three-pair search limit. Airport locks still take priority. Choose the actual town for a more suitable endpoint.
- Cheapest-flight requests sort by quoted fare. Cards show airline flight numbers when provided. Flight-only searches retain up to 15 shortlisted results. "Any other options?" pages through previously unseen results in groups of three. If exhausted, the planner reports that clearly. A single result does not establish that every other route is unavailable.
- Open **View plan & map** on a full-trip comparison. Each day has a numbered route, a timeline and a hotel marker when coordinates are available. Straight segments indicate visit sequence. Leaflet 1.9.4 is served locally from web/assets/leaflet with its BSD license. Clicking **Load street map** requests visible map tiles from OpenStreetMap. Until then the markers work on an offline grid. The budget bars show the high end of each priced item.
- **Save version** keeps a snapshot in this browser's local storage. **Saved plans & preferences** opens the library. Replan a copy fills a new form while preserving the old snapshot. The separate opt-in preferences button stores form defaults for new trips. Saved data is local, readable by anyone using this browser profile and removable in the library. Ordinary chat history stays tab-scoped.
- **Download PDF** sends the selected structured plan to the local POST /itinerary.pdf endpoint. ReportLab generates the file in memory with travel dates, daily schedule, cost assumptions and warnings. Install requirements.txt after upgrading. No external PDF service is used.

## Voyager 2.0 phase 4

Select **Trip details → Full trip**. Enter a group target or per-traveler amount, set the limit and optionally specify daily food per person, an allowance per unpriced entry per traveler, and group extras. The optimizer also runs without a target. Individual service searches still work separately.

- The coordinator shares the existing route matrix and discovery results with the optimizer. It combines up to three returned flights with five stays and three visit priorities (interest order, free entries first and highest rating first). Each candidate uses the flight's actual arrival and departure buffers. The optimizer makes no additional search calls. Flights incompatible with the quoted hotel dates require a new stay search. A one-way plan covers only the requested outbound journey.
- Group amounts are added in integer hundredths. Count the flight quote and entire stay once, then airport transfers and local travel separately. Never add the precomputed journey total or effective hotel cost on top of those entries. Include a reserve of 5% of the group target or 5% of priced expenses without a target.
- Default INR assumptions are ₹500–900 per person per calendar day for meals and ₹200–500 per person per unpriced visit. These are planning allowances, not live market prices. Free listings count as zero. A plain INR admission amount is assumed per person. Other currencies need user food and ticket allowances. Unknown amounts, unconfirmed taxes, excluded extras and provisional opening hours are shown explicitly. Adjust amounts in the form, including zero if prepaid.
- If every compatible plan exceeds the ceiling, up to two local adjustment rounds try fewer visits while retaining flight and stay choices. Any reduction is disclosed. Overnight returns include meals for the home arrival date. The high end must fit the strict ceiling or the 110% flexible ceiling. A partial estimate does not confirm affordability. The optimizer prefers fewer missing amounts. Balanced weighs preferences and visits (35), convenience (15), cost (30) and time (20). Budget minimizes the upper estimate. Comfort prioritizes quality, convenience and time. Overlapping winners appear once. The dated schedule in each card belongs to that combination. Individual sections can show a different base.
- **Use this plan** locks the chosen flight and hotel without booking. It reuses the latest session comparison from the five-turn replay cache. **Compare all again** in the form releases both choices. Route and date edits can invalidate a flight. An unavailable locked hotel requires a new choice. Saved quotes can change and need checking before booking.
- POST /chat accepts select_plan_id as a mutually exclusive action. Full searches return comparison with checks, locks, estimated ranges, expense basis, schedules and warnings. The HTML view displays these details.
- Tests cover arithmetic, family allowances, unknown prices, strict and flexible ceilings, incompatible dates, alternative selection, lock and release, session isolation and replay.

## Voyager 2.0 phase 3

Use **Trip details → Hotels and itinerary** with a destination, check-in date and number of nights. The itinerary starts at the first recommended hotel. Choose **Use this stay** on another hotel to recompute the days from that base. This uses saved hotel and attraction results, with an optional new route matrix if configured. No booking is made. A fresh search can replace the choice.

- The activity worker tries SerpApi Google Maps for coordinates and weekly opening hours. If it returns no places, the second query tries Google Search. Known closed listings are excluded. Maps and hotel lookups have a 20-second read timeout with the existing bounded retry policy.
- The coordinator compares up to ten eligible hotels and displays five. It prioritizes the number of visits that fit, then scores cost (30), location (25), optional preferences (25), reviews (15) and reported cancellation flexibility (5). Required amenities still need structured evidence. Hotel-only results use city-centre distance where known.
- Each hotel can produce a different route. Effective cost is the stay quote plus modeled local car trips to visits and back, excluding flights, airport transfers, food, tickets and any missing fees. Do not add local travel again to that figure. No price is invented for incomplete routes or unavailable room totals.
- The scheduler starts with preferred attractions, groups nearby stops and tests every possible order for up to four stops per day. The default window is 08:30 to 19:00 local time, with 90 minutes per visit, 10 minutes between visits and a reserved 12:30 to 13:30 meal break. This is a heuristic across days. It does not guarantee the globally shortest route.
- Selected arrival flights reserve baggage, transfer and settling time. Departures reserve two hours plus the transfer. Check-in and checkout have 30-minute buffers, with displayed 15:00 and 11:00 defaults if the hotel supplies neither. An unselected return day stays free. Check-in and checkout constrain sightseeing on those days.
- Weekly listings can miss holiday closures. Missing hours and undated schedules are provisional. Missing coordinates receive a 20-minute allowance per unknown leg and no combined travel price. The phase 2 driving model applies when the routing key is absent. Distances and prices are estimates. Confirm venue hours and hotel rates before booking.
- POST /chat now accepts select_hotel_id as an alternative to a prompt or search. Day plans retain activity_ids for older clients and add timed visits, notes, return time and estimated local cost. The HTML client displays the schedule. Automated tests cover weekly and split hours, short windows, grouping, transfer buffers, changing hotel without repeating searches, session isolation and replay.

## Voyager 2.0 phase 2

Use **Trip details → Flights** and enter two Indian cities. Leave codes blank to compare nearby airports or lock either end with an IATA code. For example, Mumbai to Goa checks airports near Mumbai and Panjim. An unrecognized place in the form needs an airport code. Chat can use the existing evidence lookup for unresolved places.

- The local index uses 116 Indian airports marked for scheduled service and 3,585 unique Indian city names. See [data sources](data/README.md). Coordinates are city and airport reference points. They do not represent the traveler’s exact door or hotel.
- Consider up to three airports per end within 150 km straight-line distance. Skip same-airport pairs and impractical detours, then search up to three pairs in increasing ground time. The provider must return an actual fare. This is a bounded search, not an exhaustive guarantee.
- Optional `ORS_API_KEY` enables the openrouteservice driving matrix. Restart the server after setting it. Only indexed coordinates are sent to this service. Missing routing data uses a rough model of 1.35 times geographic distance and 35 km/h. This can be inaccurate for mountains, islands and road closures. Neither method measures live traffic.
- The adjustable INR car assumption starts at ₹18/km per four-person vehicle, excluding tolls, parking and minimum charges. It is an illustrative input, not a verified taxi tariff. Other currencies have no transfer price. Allow 120 minutes for reporting and 30 minutes for arrival per direction. Round trips count both flight durations and all four transfers.
- Best overall weights comparable costs 35%, time 30%, stops 15%, preferred departure window 10% and other preferences 10%. Distinct winners for cost and time appear first with the best overall option. Missing ground estimates fall back to flight-only comparisons. For city pairs up to 350 modeled road km, a separate one-way driving comparison includes a map link. No rail timetable or ticket feed is configured.
- Successful fare searches are reusable in process for 15 minutes, up to 64 entries keyed by credentials and parameters. Cached results retain their original lookup time. A turn allows six SerpApi flight attempts, two stay attempts and two activity attempts including retries. Three round-trip pairs can each check one outbound token. Other pairs can check up to two. Partial failures leave other pairs visible.
- Tests cover route selection, a more expensive fare winning on combined cost, round-trip time accounting, quota limits, cache reuse, missing fares, provider failures and optional matrix data.

## Voyager 2.0 phase 1

Open **Trip details** in the HTML header to search without Groq. Pick a service or combination, enter the trip and submit. Phase 2 adds local city discovery to the original explicit-code form. The codes bypass model and Tavily lookups. SerpApi is still needed for travel results. Chat, the form and flight selection share the same thread.

- Five calendar days normally mean four nights. A selected overnight flight moves the start of the stay without automatically extending the trip. Older stored durations retain their previous night count and inferred return date.
- The form starts in INR. Chat uses a domestic India hint plus a limited local place list when the model omits the hint. Specify currency explicitly for ambiguous places. Currency changes do not perform foreign exchange.
- Enter whole currency units for a trip budget. The server multiplies per-traveler amounts by adults plus children, asks about ambiguous group budgets and calculates a strict ceiling or a 10% allowance. Known flight and stay prices above the ceiling are excluded individually. These results do not establish that the combined trip fits. Phase 4 combines these results on full-trip searches.
- Required hotel amenities need a matching structured amenity. Preferred amenities influence ranking. The hotel search cannot verify a multi-room rate, so those prices are hidden. The flight search checks requested cabin on every segment and supports passengers aged two and over. Ages 12 and above count as adult fares. Relaxed, balanced and packed plans target up to one, two or four attractions per usable day.
- POST /chat accepts exactly one of prompt, retry_sections, search or select_flight_id with the usual session and turn identifiers. A search contains sections, changes and optional clear fields. Responses include trip, requested_sections and budget_summary. Monetary summary fields use hundredths of a currency unit for INR and USD. The UI keeps the returned values in the current browser session.
- Test locally with `venv\Scripts\python.exe -B -m unittest discover -s tests -q` and `node --check web/assets/app.js`. Provider fixtures cover prices and dates without consuming live search quota.

## What changed

- **Model configuration.** The default Groq model is `openai/gpt-oss-20b`. Change `GROQ_MODEL` to use another Groq model that supports JSON Schema output. One structured model call interprets each successful new chat turn. City-to-airport resolution can use a second call. The workers rank provider results in Python. Repeating one of the five most recent completed turn IDs replays its saved reply.
- **Trip state and routing.** SQLite keeps normalized trip fields, pending searches, and the current saved options across turns in a session. For chat, the model extracts the user's intent and changes. Python merges the changes, checks dates and counts, asks for missing fields, and dispatches each requested worker once. A question about earlier recommendations can use saved options without issuing a new search.
- **Search inputs.** Flights carry passenger count, one-way or round-trip type, currency, cabin, nonstop preference, and a flight budget when specified. Round trips fetch return legs for up to two outbound choices. Hotels use explicit check-in and check-out dates where provided. Hotel nights and calendar days are stored separately.
- **Airport clarifications.** The planner looks up each side of a flight independently and checks each proposed code against the corresponding search evidence. If it needs a more specific city or airport, it asks for that detail and retains the date while it waits. A completed search with no fares shows the route and date, with a link to check directly on Google Flights.
- **Coordinated itinerary.** Initial trip searches can run in parallel. Until a flight is selected, an inferred hotel check-in uses the departure date and is marked provisional. After the traveler picks a listed flight, its local arrival date updates the activity plan and any inferred hotel check-in. Explicit hotel dates take precedence. Evening arrivals and selected return days stay free of scheduled activities.
- **Results and failures.** Workers return typed options with stable IDs, provider links, estimated prices where available, and search timestamps. Some links open the provider's search or a map listing. Activity plans reference only retrieved places and leave unfilled days open. Each worker reports success, no matches, or a provider failure. A retryable failure can be rerun by itself. Search HTTP calls use connect and read timeouts and one bounded retry for transient errors.
- **Chat API and UI.** The responsive HTML interface displays structured result cards, itinerary days, source links, and retry controls. It sends a random browser session token to isolate checkpoint threads. The API returns the current answer and sections plus the list of sections eligible for retry.

## Extras added

- Added a pinned dependency list, an environment example, and ignores for SQLite databases and sidecar files.
- Added a travel photo for the welcome screen using the built-in ImageGen tool. The result is stored as [amalfi-coast.webp](web/assets/amalfi-coast.webp). The generation prompt is recorded below.
- Added regression tests for multi-turn edits, deduplicated routing, passenger counts, hotel-only dates, selected-flight timing, round-trip return legs, session isolation, idempotent retry, sparse provider data, and partial failures.
- Kept paid-provider requests out of the automated suite. Run the tests with the command below. The SQLite database used by backend tests is in memory.

~~~powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

## Costs and current limits

Groq lists `openai/gpt-oss-20b` on its Free plan. Its published baseline is 30 requests per minute, 1,000 per day, 8,000 tokens per minute, and 200,000 per day. Check your Groq organization for its exact limits and billing tier. Groq-hosted GPT-OSS uses the Groq API key. Direct OpenAI API usage has separate billing from ChatGPT. [Groq rate limits](https://console.groq.com/docs/rate-limits) · [Groq account limits](https://console.groq.com/settings/limits) · [OpenAI billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)

SerpApi and Tavily have their own quotas. SerpApi currently lists 250 searches per month on its Free plan, and Tavily lists 1,000 monthly credits on Researcher. A full trip can use several search requests. [SerpApi pricing](https://serpapi.com/pricing) · [Tavily billing](https://help.tavily.com/articles/8298987937-billing-credits-usage-limits)

## Scope

This is a local planner. The HTML view stores conversation history in the current browser tab. A public deployment would need account authentication, usage limits, and a shared persistence plan. Activity schedules are suggestions. Opening hours, travel times, and booking availability still require provider confirmation. Live provider behavior and account quotas were outside automated verification.

## Welcome image prompt

> Use case: photorealistic-natural. Asset type: wide hero photograph for the Voyager travel-planning web app. Create a premium travel editorial photograph of the Amalfi Coast in Italy at golden hour, framed horizontally. An Italian coastal village of cream and terracotta buildings climbs the rocky cliffs on the right, small white sailboats on blue-green water, soft warm Mediterranean light and clear sky. Keep the left third predominantly open dark teal water and a quiet distant shoreline to leave room for white UI text. Architectural details and natural film texture, rich but restrained color grading, wide aerial perspective, realistic geography, magazine-quality composition. No text, overlays, graphics, watermark or logos.
