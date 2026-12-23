# Voyager conversational planner

## Default chat architecture (4.0)

`VOYAGER_ENGINE=agent` runs one conversational supervisor with ten native tools. The [system prompt](../core/prompts.py) is `CHAT`. The [tool registry](../tools/chat.py) supplies each description and schema. The model chooses what to call and when to answer. There is no separate intent model, required section list, saved objective or trip-edit tool in this path.

### When the supervisor should use each tool

| Traveler goal | Tool sequence |
|---|---|
| Ask what happened | Read recent tool statuses or call `retrieve_memory` with kind `tools`. Report the recorded outcome and stop. |
| Clarify dates or gateways | Use `resolve_dates` or `resolve_locations` where needed. Ask about ambiguous required inputs before provider work. |
| Get flights, stays or activities | Use `search_travel` for independent missing searches together. Use `query_results` for existing quotes, filtering, ranking and selection. |
| Create a daily schedule or improve the route | Get activity results first. Use `build_itinerary` for daily visits or `optimize_routes` for routing. |
| Combine a full trip | Get compatible flight, hotel and activity IDs, then call `compare_plans` with the stated budget. Display the returned comparison with `present_results`. |
| Calculate expenses | Use `calculate_budget` for arithmetic beyond the comparison. Keep estimates separate from quotes. |

The supervisor must check tool outcomes before claiming success. These instructions guide the model. The runtime validates individual tool arguments and enforces resource limits.

### Follow a request through the system

1. `/chat` and `/chat/stream` authenticate the thread and check the turn ID for a completed response. The server supplies the local date and timezone.
2. [Chat context](../core/chat.py) supplies the current message, recent user and assistant messages in their original roles, recent tool summaries and a bounded index of result IDs. Older dialogue and result metadata are accessible through `retrieve_memory`. Prior tool data stays outside the system instructions.
3. The supervisor can answer, clarify or request tools. For example, a request for a business flight for one adult and a room for two can produce this single `search_travel` call.

```json
{
  "requests": [
    {"service":"flight", "origin":"BBI", "destination":"DEL", "departure_date":"2026-12-25", "adults":1, "cabin":"business"},
    {"service":"hotel", "city":"Delhi", "country":"India", "check_in":"2026-12-25", "check_out":"2026-12-28", "adults":2, "preferences":"luxury"}
  ]
}
```

4. [Search execution](../tools/requests.py) validates each request against a fresh set of inputs, resolves dates, removes duplicates and checks the remaining provider allowance. If a request is incomplete or invalid, no search runs in that batch. Mandatory amenities need a matching phrase from the traveler. A mention alone cannot prove intent, so the supervisor still interprets qualifications and corrections.
5. Independent work runs in a pool of up to four workers. Multiple native search calls in one round share preflight and execution, with an individual result for each original call ID. Compatible independent read tools also run concurrently. A later operation that needs an ID waits for the returned evidence. If one provider fails, the other results survive.
6. Each result has its own ID, request snapshot, quote time and full set of returned options. The model receives bounded previews. It can filter and compare saved data with `query_results`, present selected rows or all matches with `present_results`, or answer directly in text. A preview limit never sets the number of cards. A selection made in the UI refers to a position in a specific displayed view.
7. `resolve_dates`, `resolve_locations` and `calculate_budget` use explicit arguments. `build_itinerary`, `optimize_routes` and `compare_plans` work on explicit dataset IDs. A party mismatch is legal for independent searches and blocks combining them into one estimate. A full comparison needs matching flights, accommodation and activities. Use a filtered view to constrain a plan to one choice. Comparison IDs last for the current turn. Search evidence and itinerary datasets remain accessible in the thread.
8. The same supervisor sees tool results and writes the answer. Live workflow shows sanitized inputs, worker branches, results, cache reuse and failures. If the model stops after lookups, available evidence and queued cards survive. Completion indicates execution status, not a certification of answer quality.

### Boundaries and migration

- Chat has no mutable trip profile. SQLite retains the dialogue, bounded tool summaries, result catalog and recent responses for retry. These records are scoped to the authenticated thread. A model can still misunderstand a message. Start a new chat for unrelated travel.
- `departure_dates` accepts up to six ISO dates or integer offsets from today. A turn has six flight provider attempts, two hotel attempts and two activity attempts. Return legs and airport alternatives consume that allowance. Model rounds, tool counts and context are bounded separately in `core/supervisor.py` and `core/registry.py`.
- The default preview is 12 rows across a search batch, subject to `TOOL_RESULT_CHARS`. Route planning considers up to ten stays and thirty attractions. Exact saved searches reuse dated evidence until a refresh is requested. Hotel amenity, ranking and price filters operate locally on one set of quotes per identical provider request within a turn. Hotel prices are totals for the stay. Recheck prices before booking. The local directory cannot resolve every airport. Known city coordinates can exclude distant results, and missing coordinates cannot establish location.
- Trip Details keeps the previous form workflow and its own editable fields. Completed form searches can be referenced from chat. Chat searches leave the form alone. Existing databases need no destructive migration. `classic` selects the previous native supervisor. `planner` and `legacy` stay available for compatibility.
- Run `python -m unittest discover -s tests -q` and `node tests/browser.cjs`. The live `python -m evaluation.travel_smoke --alternatives` uses simulated travel providers and consumes configured model quota.

---

## Archived 3.0 design

The remaining notes describe the previous supervisor, now selected with `VOYAGER_ENGINE=classic`.

### Classic supervisor

The previous engine is `classic`. Its system message identifies Voyager as a travel planner. All eleven tools are available from the first round. The supervisor sees the original message, recent conversation, saved trip and dataset inventory separately. It can answer, ask a question or request tools. Each tool returns evidence to the same supervisor. There is no required plan document and no model call dedicated to summarizing intent.

The optional `intent` on `update_trip` or `search_travel` carries a free-text description of the current goal. It is scoped to the saved trip, excluded from travel provider parameters and cleared on a new trip. It may be absent. Search arguments and confirmed facts still have types so dates, budgets and provider results can be checked independently.

### One supervisor and parallel searches

For normal chat, the supervisor either replies or calls a tool. Each tool result returns to that same model. The agent has no plan validator, automatic completion retry or Python rewrite of a successful reply. A failed tool request can still receive one schema correction. The separate structured planner and manual form retain their own validation.

The tool descriptions explain when to use each capability. To find flights and hotels together, the supervisor can supply the known facts directly.

```json
{
  "services": ["flight", "hotel"],
  "origin": "Delhi",
  "destination": "Jaipur",
  "departure_date": "2027-01-09",
  "nights": 3,
  "cabin": "business"
}
```

1. `search_travel` validates the shared inputs and checks saved datasets. It dispatches independent misses concurrently, subject to provider limits. A destination that is only a known airport code requires a city for local searches.
2. Each requested service returns evidence or its own failure. The model can inspect more rows, build a dependent itinerary or answer from the available data.
3. `present_results(dataset_id=["flight","hotel"], display_count=1)` queues one result per service locally. The model can use separate calls for different counts or positions. The backend does not need native parallel model calls.
4. The model writes the reply. Cards, provider results and current-turn status are saved separately. A partial status describes tool outputs and presentation, not a semantic evaluation of the answer. If the model is interrupted before display, saved result counts can be reported without repeating searches.

A service list on `update_trip` is optional and scopes only the current turn. Previous objectives, pending flags, previous progress and requested sections do not instruct the agent. The response still includes `requested_sections` for the UI. Comparisons expose `last_compared_departures` as context, distinct from a confirmed departure. New trips and confirmed route or departure changes clear the date comparison.

### Comparing alternatives

- `search_travel(services=["flight"], origin="BOM", destination="BBI", departures=[4, 5, 6])` compares three offsets from the traveler's local today. ISO date strings also work.
- `search_travel(services=["flight"], alternatives=[{"cabin":"economy"}, {"cabin":"business"}])` inherits confirmed route and date. Alternatives can also vary routes, destinations, stay dates and other trip fields. Each variant is resolved against the same saved trip.
- Matching evidence is reused. Independent requests run concurrently and get separate dataset IDs. A display starts with one row per alternative. The supervisor can change the count or request all rows. Comparing choices leaves saved dates, cabin and selections alone. A later explicit edit can adopt a date and reuse matching results.
- A turn allows up to 12 tool calls across 8 rounds, with 4 calls per model batch. Provider budgets allow 6 flight requests and 2 each for hotels and activities. Return legs, retries and alternative airports consume this allowance. Results can cover fewer nearby gateways per day than an individual date search. A comparison can show missing or partial results. It cannot establish the cheapest option across unchecked dates or airports.

Run `python -m unittest discover -s tests -p test_alternatives.py` offline. The optional `python -m evaluation.travel_smoke --alternatives` exercises the live model with simulated travel providers and consumes model quota.

## Previous structured planner

Select `planner` to run the earlier plan-and-execute engine. The first supervisor response gives the objective, the traveler's changes, exclusions and any extra tasks. Python validates the whole decision before a provider request. The following plan validation and round limits describe this engine.

1. [The planner](../core/planner.py) builds the provider schema and validates structured model output. A trip length has its own unit. Relative dates use an anchor and a signed offset. The calendar resolver calculates dates locally. A duration repeated as an end offset from the same source phrase counts once. A separately stated conflicting date requires clarification.
2. [The executor](../core/execution.py) checks task IDs, argument types, exclusions, resource limits and dependencies. It orders the work before editing the session. A blocked trip returns one question and retains valid facts. Saving facts or inspecting existing datasets does not trigger a new fare, accommodation or attraction search.
3. [The travel session](../tools/session.py) reuses compatible evidence and dispatches the requested flight, hotel and activity lookups concurrently. Tasks that edit shared state run in dependency order. A flight lookup may check multiple airports and return legs. A failed provider does not erase successful results.
4. The executor schedules visits and compares full trips where applicable. It prepares the cards before requesting a review. The model can choose displayed recommendations or ask for one additional batch of operations on saved data. The app renders planning facts from the selected records. Conversational answers and analysis can use model prose.
5. The workflow graph includes the compiled plan. Select it to inspect dependencies, or select **Validate trip** for resolved dates and a blocking validation reason. The graph and timeline mark incomplete outcomes as partial. Traces omit raw model output and private prompts.

Each turn allows up to three supervisor rounds. A plan correction uses the same round allowance as refinement. There are at most 12 registered calls including automatic display operations. An airport fallback can make an additional model request, and transport retries can add requests within a round. The default display count is three per list. Explicit counts and all are separate from the model preview cap. Combined comparisons still use the existing ranked bundles.

Groq uses a JSON response schema with optional fields. OpenAI uses the closed strict variant with nullable fields. Both go through the same Python validators. A quote can establish that words were present but cannot prove the model interpreted them correctly. Review the direction of travel, dates and preferences in the result. Provider prices and availability still need confirmation.

### Follow-up validation

The planner treats each response as changes to the active trip. Omitted facts persist. Repeating the same confirmed value is harmless, including during inspection or selection. To recognize stale time quotes, the validator sees only the bounded previous traveler messages supplied in the current trip context. A historical phrase can suppress a redundant edit to an already saved date. It cannot set a new one. Explicit dates and relative offsets in the latest message take priority. Only a new relative instruction runs against the current clock.

If the proposed date cannot be verified, Voyager keeps valid changes and asks about the affected date before searching. A stale relative phrase outside the available history can still require clarification. Clears and new trips exclude old values from reuse. Schema, task scope, dependency and resource checks remain in force. A malformed plan can still require one correction. The validator cannot detect every misinterpretation of natural language.

### Run and compare

~~~powershell
$env:VOYAGER_ENGINE = "agent"
$env:PLANNER_DB = "voyager-preview.db"
.\venv\Scripts\python.exe -B -m uvicorn main:app --host 127.0.0.1 --port 8001
~~~

For an isolated comparison, use a separate database and port. Select `planner` for the structured planner or `legacy` for the original extractor. The manual form, retries and explicit selections still use their existing paths.

Run `python -m unittest discover -s tests -p test_execution.py` offline. The optional `python -m evaluation.travel_smoke --relative-trip` uses model quota and simulated travel providers. It checks the actual departure date, service coverage and four itinerary days. Add `--engine agent` for comparison.

## Model setup

Set `VOYAGER_PROVIDER=openai` and `OPENAI_API_KEY` in the local, ignored `.env` file. The default `OPENAI_MODEL=gpt-5.4-mini` supports tool calling and structured output. The same setting covers the agent, the legacy planner, airport resolution and optional live evaluation. Restart the backend after changing environment settings.

This installation uses GPT-OSS 120B with low reasoning effort. For Groq, set `VOYAGER_PROVIDER=groq` and supply `GROQ_API_KEY`. Set `GROQ_MODEL=openai/gpt-oss-120b` or override it with another compatible model. When the provider is unset, Voyager selects OpenAI if its key is present, otherwise Groq. A missing key for an explicitly selected provider leaves the manual form available. Failed requests never switch providers.

OpenAI API usage is billed separately from ChatGPT Plus. Check the [API organization's billing page](https://platform.openai.com/settings/organization/billing/overview) for credit availability. Voyager reports exhausted credits separately from temporary rate limits. It never retries a depleted balance automatically.

For a live model comparison use `python -m evaluation.intent_checks --case complete --effort low` and repeat with `--effort medium`. The override is local to each run. Use `python -m evaluation.travel_smoke --complete` for the end-to-end test with simulated travel providers. These checks consume model quota. The default for Groq GPT-OSS is `GROQ_REASONING_EFFORT=low`.

## Maintaining the prompts

Keep shared decisions about scope, corrections, preferences and evidence in [core/prompts.py](../core/prompts.py). Each planner adds only its own output instructions. Keep traveler data out of system messages. Define argument meanings in tool schemas. Put new phrasings and regressions in tests.

Run `python -m unittest discover -s tests -q` and `python -m evaluation` offline. The scripted checks verify the workflow but cannot measure live intent accuracy.

The optional `python -m evaluation.intent_checks` uses the configured model’s API quota for synthetic requests. Use `--case complete`, `--case partial` or `--case correction` for one case. It checks saved intent before a provider search, runs only local updates and date calculations, and never reads saved chats. It does not verify final recommendations or cards.

## Model context and saved evidence

The agent starts with six tool definitions when there is no evidence. Once a result set or plan exists, the supervisor also receives the five tools for querying, displaying, optimizing, scheduling and comparing results. Saved data can enable them on the first call of a follow-up. The registry always holds all eleven tools. This choice uses the session state only.

A preview factors values common to its rows into `shared_by_preview_rows`. These values only describe the visible page. The latest batch stays intact. Earlier duplicate or oversized pages retain their dataset identifiers, counts and paging information. The model can query those datasets again without running another travel search. The user can still request every stored match.

The model trace reports input and output token counts when the provider supplies them. The character budget controls previews, independently of provider token limits. Multiple model calls in one turn, other sessions on the same account, or a long search can still cause throttling.

## Capabilities

| Tool | Responsibility |
|---|---|
| `retrieve_memory` | [Read saved options](../tools/memory/README.md) for this trip, filter by cabin, name, stops or price, and page through results. |
| `update_trip` | Merge fields, clear facts, start a separate trip, preview edits or select a current flight or stay. |
| `resolve_dates` | Apply an offset in days, weeks, calendar months or a weekday relative to today or a saved date. Preview leaves the trip unchanged. |
| `resolve_locations` | Inspect nearby gateways from the local India index or explicit airport codes, estimated transfers and eligible road alternatives. |
| `search_travel` | Search any combination of flights, hotels and attractions. Validate the request, reuse compatible results and run independent lookups in parallel. |
| `query_results` | Filter or sort the entire saved dataset, select positions and calculate group counts, averages, minima and maxima. |
| `present_results` | Stage the requested quantity as cards, a table or a comparison. The supervisor receives confirmation and the validator checks what will appear. |
| `optimize_routes` | Compare bases using the saved places, travel matrix and feasible visits. |
| `build_itinerary` | Create day cards with travel buffers, opening windows and pace constraints. |
| `calculate_budget` | Compute a full estimate or sum, subtract, split or count affordable units using amounts and current quotes in one currency. |
| `compare_plans` | Evaluate compatible combinations with the current selections, reserve, unknown expenses and budget ceiling. |

The [registry](../tools/travel.py) defines tool contracts. [TravelSession](../tools/session.py) holds a working copy for one turn. Searches reuse the existing provider adapters and ranking logic. Local scheduling and comparison share the same computed routes within a turn.

## Objective and completion

The agent keeps the requested outcome in the existing session checkpoint, separately from trip facts, lookups and visible results. No new model or database migration is required. An objective points back to the original user turn. A later user turn may revise it. Advice and questions about saved data may still get a direct answer.

The supervisor declares an `objective` in `update_trip` when initiating or changing a request.

| Objective | Expected delivery |
|---|---|
| `complete_trip` | Flight, hotel and a scheduled itinerary, minus explicit `exclude` entries. When a budget applies to all three services, a budget comparison is required. |
| `itinerary` | A day-by-day schedule, with any additional requested services. |
| `options` | Evidence-backed listings for the declared services. |
| `save_only` | Save the edits without launching provider searches. |

`search_travel.services` describes only the current lookup. The supervisor can use one shared search or several separate calls in any order. A request without a declared or inherited objective cannot launch travel searches. A missing or conflicting required fact stops provider work until clarified.

[Completion checks](../core/objectives.py) derive progress from current evidence, staged cards and displayed comparison plans. A list of places alone cannot satisfy an itinerary. A displayed plan bundle can cover several deliverables without duplicate cards or requiring the traveler to select a flight or hotel. Previously displayed historical quotes cannot serve as current evidence.

The latest tool result can include a compact progress update. A premature final answer gets one opportunity for recovery within the existing limits of eight supervisor decisions and twelve tool calls. The correction includes structured gaps and excludes the rejected draft. If work is still missing, Voyager reports a partial outcome. Provider failures remain visible and automatic recovery reuses results. Explicit user retries are separate.

The native planner returns a `completion` object on planning turns. Live workflow shows the objective and validation outcomes. For planning results, the app writes a short confirmation from validated data. Advice and conversational answers remain model-written. This cannot guarantee semantic intent accuracy, preference matching or the truth of every conversational statement. A model that misclassifies a request or skips tools entirely can still miss the traveler's goal.

## Selecting services

For a traveler who wants flights and hotels only, the supervisor sets `objective` to `options` with both services in `update_trip`. It can then issue this `search_travel` call.

~~~json
{"services": ["flight", "hotel"]}
~~~

The `services` list must contain one to three entries from `flight`, `hotel` and `activity`. Repeated entries run once. If `update_trip` explicitly set the scope for this turn, searches may use a subset. Any extra service causes a clarification before provider calls. Missing dates or other required details also stop the search before launch.

Each service checks its own saved dataset. Only uncached services need workers. `refresh` defaults to false and applies to the requested services. To refresh only one service, request it separately. A sightseeing `focus` only affects the activity lookup. The live workflow graph shows child branches for actual lookups and cache hits.

A single service returns its normal preview. Multiple services return one tool message with a report per service under `data.services`, in request order. Mixed outcomes have status `partial`, so the model can use successful results and retry only the failed service. The previews share one row and character budget. Full datasets stay available through `query_results` and `present_results`.

Attraction discovery can run alongside flights and hotels. `build_itinerary` and `compare_plans` run later using the saved evidence. A flights-and-hotels request never schedules an itinerary automatically.

## Preferences and requirements

The three preference fields are optional strings. For example, "I love historic, elegant places but skip crowded museums" belongs in `activity_preferences` as one sentence. A follow-up can add a preference, correct it or clear that field. Older stored lists load as comma-separated text. No database rewrite is needed.

The agent reads the saved wording and reviews provider evidence such as hotel amenities, flight details and place descriptions. It can order cards with `selected_positions`, or use `query_results` to select a subset for scheduling and comparison. For sightseeing it can send a short positive category such as "heritage gardens" through `search_travel.focus`. Search results and previews are bounded. Missing evidence means the preference is unverified.

Dates, cabin, budget, nonstop requirements and mandatory amenities use dedicated fields. `hotel_requirements` remains a list so every required amenity can be checked. Direct form search runs without the supervisor and uses literal phrase matches. Use agent chat for trade-offs and exclusions.

## How a request works

1. The supervisor receives the trip, a compact inventory of the active and recent datasets, recent conversation, and the new message.
2. A search validates inputs and reuses a compatible dataset, or calls the relevant provider. An explicit refresh skips local fare reuse. The server keeps all eligible, deduplicated matches from those provider calls in the scoped SQLite checkpoint. The alias `flight`, `hotel` or `activity` points to the active dataset.
3. Every tool returns a validated result to the supervisor. A search or query can return a compact page and statistics. Neither action displays successful listings. The supervisor can query the full collection, including records outside the preview.
4. The supervisor calls `present_results` to choose a quantity, one-based positions or all matches. The UI receives the chosen records independently of the preview. The alias `last_display` tracks the displayed order. `last_query` tracks the full filtered set before preview paging.
5. Presentation also returns a tool message. When the model proposes a reply, the validator compares the current evidence and staged results with the objective. If the model fails after a successful operation, the app preserves saved data and shows a failure notice alongside any already staged results.

### Example with 48 eligible flights

- A search saves 48 and normally previews 12. The model can present 3 or all 48.
- A price-sorted query can filter nonstop departures before noon across all 48. A preview limit of 2 still allows a presentation of the first 7 matches.
- The second and fifth positions of `last_display` refer to the options the traveler saw. Arithmetic can use the same positions. A filtered dataset can also constrain itinerary, route or comparison tools when it belongs to the active trip.
- A cabin change preserves the earlier dataset. The active alias now refers to the new cabin after a successful lookup. Historical comparisons keep the earlier quotes separate.

### Configuration

Set these values in your local `.env` and restart the agent server to change them.

~~~dotenv
TOOL_RESULT_LIMIT=12
TOOL_RESULT_CHARS=4000
~~~

The first setting limits records per model preview. Zero disables the row limit. The second limits the serialized preview to 1,200–16,000 characters. A long record may reduce the page size. Use `next_offset` to continue. Neither setting limits how many matching options the user can request. The overall model context guard and provider search budgets still apply.

Search coverage depends on the provider, route shortlist and request budget. Showing all means all stored matches in the chosen dataset. Route computation works from up to 10 candidate hotels and 30 places before stay ranking. A narrower query can select particular candidates before that step.

## Try a conversation

1. Open the workflow view and send “Find affordable economy flights from Mumbai to Delhi aftr 10 days.”
2. Ask “What else was shortlisted?” and inspect the tool trace for saved evidence.
3. Ask “Check business class for the same trip.” A new search may be needed.
4. Ask “Put everything you previously showed me together.” Saved cards show cabin and quote time where available.

These are examples for testing. The agent has no phrase-specific router. The model decides when a journey request needs clarification. The search functions enforce minimum inputs for their own service.

## What runs where

| Area | Responsibility |
|---|---|
| `main.py` | Requests, authorization, session identity, locking, replay and streamed replies |
| `config/models.py` | Configured model creation |
| `core/graph.py`, `core/supervisor.py` | Native tool loop, context, direct answers and follow-up calls |
| `core/registry.py`, `core/state.py` | Tool contracts, execution, per-turn cache and scoped context |
| `core/tracing.py` | Filtered events for the graph, timeline and inspector |
| `memory/` | SQLite evidence journal and session-bound storage |
| `schemas/planner.py` | Trip, result, form and chat contracts |
| `providers/` | Existing SerpApi, Tavily and network adapters |
| `agents/` | Working travel workflow and calculations kept during migration |
| `tools/` | Production travel tools. Synthetic tools stay under evaluation. |

## Try the supervisor

Run these in the repository root with the Python environment installed. The first command exercises the actual graph and streaming endpoint with a scripted model, two independent synthetic calls and an in-memory database. The second sends the synthetic request to the configured model and uses quota.

~~~powershell
.\venv\Scripts\python.exe -B -m evaluation.agent_demo
.\venv\Scripts\python.exe -B -m evaluation.agent_demo --live
~~~

The offline model requests both readings in a batch. The Groq check on 19 December 2026 chose two sequential tool calls and a final response in three rounds. The readings were 31 and 16, and both runs returned 47. This validates the tool protocol only.

To try direct conversation with the experimental engine, start a second server on a different port. Use a new trip for testing. The manual form, selections and retries still use the working planner. Live chat consumes Groq quota and real searches can consume provider quota.

~~~powershell
$env:VOYAGER_ENGINE = "agent"
$env:PLANNER_DB = "voyager-preview.db"
.\venv\Scripts\python.exe -B -m uvicorn main:app --host 127.0.0.1 --port 8001
~~~

Stop the preview with Ctrl+C and remove the two shell overrides with `Remove-Item Env:VOYAGER_ENGINE, Env:PLANNER_DB`. The running server on port 8000 is independent. In a normal deployment restart with `VOYAGER_ENGINE=legacy` to roll back.

## Execution and data boundaries

- The model gets the current month, structured trip fields, current service context, up to six prior messages shortened to 600 characters each, and the current request. The date tool receives the exact local date. Temporary tool exchanges stay outside persistent conversation checkpoints. A 24,000-character context guard limits individual rounds. Reported token counts in the inspector come from the model.
- The model can reply or request tools. The registry accepts only registered names and strictly validated arguments. Context is injected server-side. Ordinary tool messages are capped at 2,400 JSON characters. Dataset pages use their separate configurable budget. Only approved scalar fields can appear in tool previews. Failed calls return a safe error.
- Each turn allows eight model rounds including the final response, at most four calls per batch, and twelve requested calls overall. The registry executes a combined search after preceding trip edits and before subsequent tools. Cache entries depend on the current revision. The combined search runs up to three independent workers. Repeated searches share the per-turn provider allowance.
- A rate-limited model round can wait once for a numeric provider retry delay up to 30 seconds within the turn time budget. The retry repeats only that model invocation. Longer requests may still hit the quota or client timeout.
- The agent uses [low reasoning effort](https://console.groq.com/docs/reasoning) for the configured GPT-OSS 20B or 120B model to reduce usage per call. Other configured models keep their defaults.
- The SQLite journal uses the existing authenticated thread key and trip scope. Each new eligible turn stores the structured search response, flight shortlist remainder where available, comparison and selection references. A new-trip reset creates a separate scope. Ordinary messages are not copied to the journal. Records are retained locally in the planner database. Older checkpoints remain intact and are not backfilled into the journal.
- No old conversation is uploaded by the migration. Normal configured chat calls still send the applicable conversation context to the model. The existing chat and stream API shapes are unchanged. No external bookings are made.

## Regression checks

~~~powershell
.\venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\venv\Scripts\python.exe -B -m evaluation
npm install --ignore-scripts
npm run test:browser
~~~

Node and locally installed Chrome are needed only for browser tests. Set `BROWSER_CHANNEL=msedge` for Edge. The HTML tests use intercepted requests and cover both former Streamlit regression cases, including reload, stable retry identity, source links and targeted retry. The Python suite checks the agent protocol, concurrency, invalid calls, failure behavior, session isolation and the existing planner.

## Evaluation status

The Python suite replays the 59 [travel scenarios](../evaluation/scenarios.py) through the native registry with scripted tool calls and simulated evidence. It also checks multi-turn memory, fare revisions, session isolation, date-first execution, selections, caching, partial failures and arithmetic. The browser checks cover historical quote cards and the inspector. These checks measure execution given structured operations. The [44 conversational follow-ups](../evaluation/dialogues.md) have no live model pass score yet.

To run the synthetic model checks, use these commands. Both consume model quota and use an in-memory database with simulated travel data.

~~~powershell
.\venv\Scripts\python.exe -B -m evaluation.travel_smoke --follow-up
.\venv\Scripts\python.exe -B -m evaluation.travel_smoke
~~~

On 19 December 2026 the follow-up check displayed 15 business-class records with zero provider requests and two supervisor calls. The separate new-search check used five supervisor calls, a single simulated flight lookup and 42 seconds of provider-requested waits. These results measure the tested conversations only.
