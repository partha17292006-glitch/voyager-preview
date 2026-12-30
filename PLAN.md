# Voyager chat repair plan · Approved 29 December 2026

Branch `voyager-5` · planned with Opus 5.6, checked against the code by the main session.
This is the active plan. Where it disagrees with the older roadmap below it, this plan wins.

## 1. What we are building

A general chatbot, like Claude or ChatGPT, whose tools are for trips. It is **not** a workflow built for certain question types.

- **The model decides** which tools to call, in what order, how many times, when to stop, and what to say.
- **Tools do the job they are asked to do** and return facts or a clear error. A tool never tells the traveler what to do next and never refuses because another tool "should" have been used.
- **Python keeps only** evidence, arithmetic, validation, permissions, saving, and resource limits.

Test for every change: *would it still help with a request nobody has thought of yet?* If not, leave it out.

## 2. Verdict on the current design

**Keep:** one supervisor; `web_search` and `assist`; the four typed handlers; parallel jobs that fail separately; result references (`r1.2`); unique map match before a card appears; signed form handoff; review, Apply and Undo; provider limits.

**Workflow thinking to remove**

| Where | What it does | Why it goes |
|---|---|---|
| `engine.py:58` | Exactly two tool rounds, for every request | A chatbot works until it is done or out of budget |
| `engine.py:78-83` | Injects "One tool round remains. For a requested schedule…" after round one | Code scripting the model's next step |
| `engine.py` `place_search` block | Detects a "place search" turn and replaces its reply | Code detecting a question type |
| `engine.py` `schedule_summary` | Replaces the reply on schedule turns, in English | Same |
| `catalog.py` `grounded` / `require_from` | Replaces the whole reply with a fixed line | Same, and it destroys good answers |
| `places.py:640-644` | `local` refuses and says "Use web_search…" | A tool policing the model's route |
| `prompt.py` `WEB` | "search once then use the remaining tool round to call assist with…" | A script for one scenario |

**Bugs reproduced offline**

- Any typed currency amount replaces the reply, including the traveler's own budget.
- A Hindi reply with no reference is replaced by an English line.
- Search, refine, schedule: the schedule never runs and no cards are shown.
- A mistake the model corrected still leaves the turn `partial` or `needs_input`.
- After 12 options are shown, later results reach the model with zero options.
- `[s2]` (a shared stop) is shown raw. A price written before its name discards the reply.
- `budget: "40000"` rejects every job in the batch, and the message does not name the field.
- "Goa" as an airport offers GOA (Genoa, Italy). "Bir" gives BIR (Biratnagar, Nepal).

**Bugs confirmed by reading the code**

- Removing the shared day, which Apply also does, wipes the conversation memory (`engine.py:106`, `assistant.js:87`).
- Edit errors are found after the model has replied, so it cannot correct them (`dispatch.py:243`).
- `replace` with `before` always fails; `add` with `before` ignores it (`edits.py`).
- Reopened chats show "My choice is r3.2." (`accounts.js:32`).
- `sync_preview.py` omits `trips/` and `assistant/`.

**Reported by the planner, to be reproduced by its step's test first:** failed lookups pushing real cards out of the model's view; unscheduled stops given to the model without a title; route times lost when saving a route card.

## 3. Main decisions and why

**Loop.** Reuse the loop in `core/supervisor.py:decide`, which already has `closing`, `MAX_ROUNDS = 8` and `MAX_CALLS = 12`. The model stops when it has an answer. The real limits are time (65 s), context size, and provider quotas. *Rejected:* a fixed three rounds (the first draft). It is still a guess about how much work a question needs. Most turns should still take two model calls.

**Replies.** The model's words stay. `[r1.2.price]` still comes only from its own row. A typed amount stays if it matches the traveler's own numbers, a page cited in the reply, or the row named beside it. Otherwise only that amount is hidden ("…") when priced cards are shown, or kept with a note when they are not. *Rejected:* a second model call to rewrite the reply.

**Status.** Built from how the turn ended. Real provider failures still count.

**Place cards.** Keep the `[Name | Area | w1]` marker for now. It is an output format, like a citation, not a workflow. The cleaner option is a tool call that turns chosen names into cards, but it adds a model call to every recommendation. Decide with numbers: if more than about 10% of marked places fail to become cards because of formatting, switch.

**Test conversations.** The 32 cases measure the chatbot. No product code may refer to them, and a different tool route with a good result is not a failure.

## 4. Steps

Run in every test shell: `$env:PYTHON_DOTENV_DISABLED="1"`
**A** = `.\venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_assistant*.py"`. For other suites change the pattern.
Each step starts with a failing test for the bug, and ends with all named suites green. V5 and the forms must behave the same throughout.

### Step 0 · Safe start
Commit the current work on `voyager-5`, naming files explicitly. Never `git add -A`. Leave out `output/`, `.impeccable/`, `partha.png`, `lund.png` and the root screenshot.

### Step 1 · Runner (measurement only)
New `evaluation/assistant_run.py` and `tests/test_assistant_run.py`. Build on `evaluation.benchmark.offline(model=…, engine="assistant")`.
- Real configured model, `GROQ_FALLBACK_MODEL=off`, simulated Tavily, Geoapify and SerpApi. Unknown URLs raise. Clock fixed at `assistant_cases.TODAY`.
- Cases that start from an empty chat: 1, 2, 3, 8, 12, 14, 18, 31, 32, each with its three wordings. Options `--case` and `--pause`.
- Also about eight open trip questions that match no tool or case, for example visa papers, monsoon travel, packing, travelling with an elderly parent, local food, safety, tipping, and a mixed question. Python records facts only; a person reads and judges the answers. Simulated web pages cover these topics, plus one topic with no results. They are test data, and no product code may refer to them.
- One JSON line per conversation: tool calls, cards, scheduled days, status, model calls, tokens, seconds, leaked markers, marked places that did not become cards, rule differences, unmeasured effects.
- Report outcome problems separately from tool-route differences. Unmeasured is never a pass.
- **Tests:** scripted model records the right calls and cards; a list with no search is reported; no network.

**Live baseline, needs approval.** Save the output before Step 2.

**Baseline result, 29 December (original code, Groq 120B, simulated travel data).** 22 messages, 40 answered model requests, 96,933 tokens, no rate limits with 45 s pauses, 7 rejected tool requests. Five replies failed the traveler: three flight messages, the visa question (whole answer replaced because it mentioned a price) and the tipping question (HTTP 502). Six good answers were marked partial. No place was lost because of the `[Name | Area | w1]` format, so the marker stays. "Humayun’s Tomb" misses came from a fixture that has since been corrected; ignore them when comparing. Saved in `output/assistant_baseline_20261229.jsonl`.

For Step 10: the model invented a travel date when none was given, searched the web for live fares, did not search for visa papers, and marked dishes as map places.

### Step 2 · Keep the conversation
`assistant/engine.py`, `assistant/catalog.py`.
- Reset memory only when a *different* trip is attached. Save `trip_id or memory.get("trip_id")`.
- `Catalog.save` skips `needs_input` and `error` entries.
- **Tests:** follow-up after removing the shared day; follow-up after Apply; switching to another trip still clears; three clarifying turns, then "the second place". Run **A**.

### Step 3 · Keep the model's words
`catalog.py`, `engine.py`, `web_search.py`, `enrichment.py`, `places.py`, `dispatch.py` (`perform` note only).
- `grounded` returns `(text, unverified)` and follows section 3. Reuse `MONEY` and `slack` from `voyager/checks.py`, and the number helpers in `voyager/plan.py`. Shared stops `[s2]` expand to their title. Unknown references are removed.
- Delete `require_from`, `schedule_summary`, the `place_search` block and the "web search was unavailable" override. Fixed text remains only when the model produced nothing.
- Add short notes: unverified price; every lookup failed or was empty, so the reply is not checked against a source; names of places that could not be matched or scheduled.
- **Tests:** cited and uncited price; budget as "40k" and "₹40,000"; swapped prices; price before name; a table; `[s2]`; `[r9.1]`; Hindi reply; failed and empty search. Rewrite the five existing tests that assert the old replacements. Run **A**, `test_voyager5.py`.

### Step 4 · Status from the final state
`contracts.py`, `dispatch.py`, `places.py`, `web_search.py`, `engine.py`.
- Delete the `local` refusal, so the tool does its job and labels results as map listings. The tool description says what map listings are good for.
- Invalid requests count only if they came from the last tool round. A question from a tool clears when that tool later succeeds. Provider failures persist.
- Results that only ask a question are not shown as cards. If the model fails, show that question.
- `Research.failed` is set only when a provider lookup failed.
- **Tests:** corrected argument gives complete; uncorrected gives partial; question answered later gives complete; left open gives needs_input; two flight jobs with one unclear stay open; provider error then success stays partial; timeout after a question shows the question. Run **A**.

### Step 5 · A real tool loop
`core/supervisor.py`, `engine.py`, `dispatch.py`, `prompt.py`, two test stubs (`test_local_guest.py`, `test_accounts.py`).
- `Supervisor.answer` loops on `decide`, passing its `messages`, `rounds` and `calls` back in, until there is an answer. Delete `range(3)`, `self.plain` and `next_step`.
- `self.closing = model.bind_tools(definitions, tool_choice="none")`. Add `final=False` to `decide`; the engine sets it when under 20 s remain. A tool call while closing returns `STOP`, and cards are kept.
- Existing quotas stay: 8 travel jobs, 3 web requests, 6 SerpApi attempts. The tool report states what is left, as a fact and not an instruction.
- Delete `previews_left`; share 12 options within each batch. When messages exceed the context limit, shorten the oldest reports first, never the latest.
- Remove the round-counting and "search once then" sentences from `WEB`.
- **Tests:** search, read, schedule, reply; one-call plain answer; a long chain ends with a closing reply; a tool call while closing keeps cards; low time closes early; second batch shows options; oversized history still answers. Run **A**, `test_voyager5.py`, `test_travel_tools.py`, `test_prompts.py`, `test_local_guest.py`, `test_accounts.py`.

### Step 5b · NVIDIA when Groq is limited (approved by Partha, 29 and 30 December)
`config/models.py`, `config/model_errors.py`, `.env.example`, `web/privacy.html`, model tests.
- NVIDIA retired `gpt-oss-120b` on 3 September 2026. Use its `nvidia/nemotron-3.5-super-vl-120b-a12b` instead. Checked live on 30 December: 5 of 5 made-up questions correct (web search, flight tool, plain answer, reply from results, closing reply), 2.5 to 12 seconds each.
- While Groq is rate limited, send the request to that model instead of the smaller 20B model, then return to Groq. Reuse `FallbackModel`. Without an NVIDIA key, nothing changes. `GROQ_FALLBACK_MODEL=off` still turns every fallback off. `NVIDIA_MODEL` can replace the model name, because hosted models get retired.
- This replaces the old rule in `config/models.py` never to use a second vendor, so the privacy page must name NVIDIA.
- An NVIDIA error must not be reported as an OpenAI error.
- **Tests:** a Groq limit switches to NVIDIA and back; tools stay bound; no NVIDIA key keeps today's behaviour; an NVIDIA failure is reported normally.

### Step 6 · Errors the model can act on
`dispatch.py`, `edits.py`, `core/supervisor.py`, `contracts.py`, `catalog.py`, `engine.py`, `prompt.py`.
- Batch and job errors name the field and the reason, never the submitted value. Drop `strict=True` so "40000" works.
- Seen live: the model sent one date as `"outbound": "2027-02-10"` and `"budget": null`. For every list field, accept a single value as a one-item list. Treat null as "not given", in our validation and in the schema Groq checks. This is one general rule for all fields, not a rule for dates.
- Remove the `assist` special case from `correction_hint`; use the rejected field's own schema description.
- `sort` becomes a fixed choice: price, duration, rating, easiest.
- Build the edit preview inside the tool call and return ready or a plain reason. A new `edits` list replaces the earlier one. `before` works for `add` and `replace`.
- **Tests:** string and invalid budget; lower-case currency; every sort value; wrong option then corrected; repeated edit; `before` on a stop moved to Ideas; booked lunch untouched. Run **A**, `test_prompts.py`, `test_travel_tools.py`.

### Step 7 · Places instead of region lists
`agents/routes.py`, `discovery.py`, `flights.py`, `routes.py`, `stays.py`, `travel/places.py`.
- Delete `REGIONS`, `MODE_NAMES` and `REGION_REFERENCES` from the assistant. Use the geocoder's `result_type`.
- Spelling and former-name aliases stay as data. The four region-to-town entries move to a separate dict that V5 and the forms still use. The assistant ignores it.
- Match a place name first. Treat text as an airport code only if no place matches. When a place is a region or has several airports, offer the nearest ones and ask.
- Say when INR was assumed.
- **Tests:** Goa, GOI, Bir, Kerala, Meghalaya, Bangalore, Delhi, Bali; geocoder outage; forms and V5 still accept "Goa". Run **A**, `test_voyager5.py`, `test_travel*.py`, `test_trip*.py`, `test_planner.py`, `test_execution.py`.

### Step 8 · Small fixes (three separate files groups, may run in parallel)
- `trip-picker.js`, `trip.js`: a saved route keeps its times and arrival day when added on its own date.
- `accounts.js`: hide the added "My choice is r3.2." text, but keep it if the traveler typed something similar.
- `sync_preview.py`: include `trips` and `assistant`, plus a test that every local module imported from `main.py` is in the manifest.
- Run `node tests/assistant_browser.cjs`, `node tests/trips_browser.cjs`, `test_sync_preview.py`.

### Step 9 · One conversation, end to end
New offline test through the real app: Delhi highlights, keep two, fit them before a booked lunch, Apply, ask a follow-up, Undo. It proves the pieces work together. It adds no product code.

### Step 10 · Prompt, measured (done 30 December, approved by Partha's overnight instruction)
**What changed**
- `prompt.py` describes the assistant and what each tool is good for. Trip edits left `assist` and became their own function, `edit_trip`, because the model kept looking for them among the itinerary actions. Same preview code, same Apply and Undo. An edit can name a place directly ("add Hawa Mahal at 10"), checked on the map like a scheduled stop.
- When no day is shared the model is told so, with what the traveler can do instead. The tool result always says that nothing is saved yet.
- The fixed limit of 1, 2 or 4 stops a day per pace is gone. Every chosen stop that has time is scheduled; pace sets the free minutes between stops.
- Famous places get a card when the map has several entries for the name, or another name for it (exact Wikipedia article whose opening names the area).
- Replies: no raw `s2`, no doubled names, list bullets and bold kept.
- If NVIDIA fails while Groq is limited, Groq's 20B model answers.

**Not done:** `GROQ_REASONING_EFFORT=medium` was not tried. Groq allows 100 requests a day and they were used up by the second run.

Original text of the step:
Rerun the baseline. Then shorten `prompt.py` so it describes the assistant and what each tool is good for, with no step-by-step scripts. Try `GROQ_REASONING_EFFORT=medium` before adding text. Keep a change only if the results improve.

### Step 12 · Three plan-editing fixes (approved by Partha, 30 December)

**Restore point.** Local tag `before-plan-fixes` (`d87c9c6`). Partha must be able to return to it. If the live chats get worse, revert the Step 12 commit with `git revert`.

**Goal.** Changing a plan or a shared day works without the model rebuilding it from memory. The model decides what the traveler wants. Code only carries it out and says what happened. No phrase lists, no question types, no guessing of intent in code.

**12a · Inputs that make sense are accepted.**
- `places` also accepts a bare `r1.2` (or `[r1.2]`), as `Name | Area | r1.2` already works. Change `named_ref` in `assistant/catalog.py`. The reply cleanup in `tidy` must not change.
- `refs` (r-references) and `places` in one schedule are merged into `places`, refs first, in `prepare` in `assistant/dispatch.py`. `source_ref` with `places` is still refused, with a message that names the valid choice.

**12b · Draft or trip change, chosen by the model.**
- New optional `Itinerary` field `for_trip: bool = False`: true when the traveler wants their own trip changed, false when exploring.
- With `for_trip` and a shared day: a schedule with no `on` is dated on the shared day, also when `days` is given. Every scheduled visit becomes an `add` in `facts["preview"]`. Each change carries its own day, so a schedule of several days works.
- `Turn.batch` builds the proposal in the same tool call, from the previews of this batch only, so a later schedule replaces an earlier one and never adds twice. The report then carries `ready`, `message` and `changes`, exactly as `edit_trip` does. Without a shared day it carries the existing "No trip day is shared" text.
- Without `for_trip`, a schedule made while a day is shared says in its message that it is only a draft in this chat and the trip is unchanged.
- When stops do not fit, the message says that a shorter `duration_minutes` or `pace` packed may fit them.

**12c · Change a drafted plan and keep the rest.**
- Cause found in code: an earlier result is shown to the model with at most 4 options (`run_turn`, `min(4, 12 // len(previous))`), and visits beyond that have `option: null`. For a result with days, show every scheduled stop, up to 12. `tool_text` must drop option details before it drops `days`.
- New optional fields: `plan` (a drafted plan, such as `r2`), `remove` (list of its stops) and `day` (1-based plan day for added stops). `replace_ref` may name a stop of that plan. Without `plan`, it is taken from a `replace_ref` or `remove` that points at a result with days.
- Kept stops stay on their day. A replacement goes on the day of the stop it replaces. An added stop goes on `day`, or on the day with the fewest stops. Each day is timed again on its own with `draft_days`.
- Dates, buffer, start and end times come from the plan unless this call gives them (`model_fields_set`). `days` is ignored here: another number of days is a new schedule, and the field description says so.
- Places already in the plan are not added twice. If a replacement has no new place, return a clear message so the model can choose again.
- The result is a new, complete plan. Its message says that stops not named were kept. It works with `for_trip`.
- Existing behavior for `replace_ref` with a stop of the shared day (`s1`) does not change.

**12d · Say what the tool is for.** In `DESCRIPTIONS["itinerary"]`: a plan has cards and can be changed later only if it was scheduled with this tool, and one short line each for `for_trip` and `plan`. Keep it short. No example phrases from travelers.

**Tests.** One or more for each bullet in 12a to 12c, including: a plan of 6 stops over 2 days where one stop is replaced and all others keep their day; removal; adding to a given day; a 5th and 6th stop visible in the next turn; `for_trip` applied through the real apply endpoint; two `for_trip` schedules in one turn apply once; `for_trip` false gives no proposal; no shared day; a booked stop is never moved.

**Live check.** The same six chats as the "before" run (`output/assistant_before_plan_fixes_20261230.jsonl`: 14 messages, 8 fully right, 3 partly, 3 wrong), twice or more, Groq first with NVIDIA as backup. Keep the change only if it is not worse.

**Result, 30 December: kept.** Same 14 messages, two runs each, graded by hand: 17 of 28 fully right before (3 wrong), 21 of 28 after (3 wrong). The model chooses differently each time, so this is a small sample. Almost all answers came from NVIDIA.
- Swapping a stop, five tries on the new code: the other stops were kept every time, 2 swaps were fully right. Before, both tries lost a stop. The three misses: twice the map did not match "Bagore ki Haveli", once the 20B backup model used the wrong tool.
- `for_trip` was never needed live: the model used `edit_trip` both times. It is proven only by offline tests.
- The Hinglish plan now had cards both times, but the model still wrote it as text instead of scheduling it, so 12d did not do its job.
- Wrong after: one unmatched place, one "lighter" plan that was not lighter, one turn that ran out of time after an NVIDIA timeout.
- Added after the first run: `replace_ref` may name the whole plan.

### Step 11 · Docs
Update `PLAN.md`, `ASSISTANT_WORKFLOWS.md` and `ASSISTANT_ISSUES.md` to match, including the motive in section 1.

**Who does what:** Sonnet 5.6 executes one step at a time: high effort for steps 2 to 7, medium for steps 1, 8, 9 and 11. The main session (Opus 5.6) does step 10. The main session reviews every change and reruns the tests. If a step fails twice, stop and replan.

## 5. Live quota and risks

- One runner pass is about 22 user turns: cases 1, 2, 3, 12, 18 and 31 in two wordings (14 turns), plus the eight open questions. That is roughly 120,000 to 180,000 Groq tokens (planner's estimate). `docs/PLAN_MY_TRIP.md:680` lists 8,000 tokens a minute, 100 requests and 200,000 tokens a day. So at most one pass a day.
- Longer chains use more tokens, so some turns may wait for the per-minute limit.
- Step 7 needs about eight free Geoapify lookups to confirm real `result_type` values.
- Groq may still emit a tool call with `tool_choice="none"`. Step 5 keeps the cards if it does.
- With replies no longer replaced, an unsupported name can appear with a "not checked" note. That is decision 1.

**Left out:** card selection as a tool call (until measured), cases that need a prepared chat or trip, moving V5 chats, price conversion, deployment.

## 6. Decisions

Approved with the plan, except that each live run (4) is confirmed with the developer before it starts.

1. When a search finds nothing, keep the model's answer with a "not checked" note? Recommended: yes.
2. Flights to a place with several airports, such as Goa: ask which one? Recommended: yes.
3. Commit the current work first (Step 0)? Recommended: yes.
4. Run the live Groq baseline after Step 1? Recommended: yes.

---

# Voyager chat redesign · Help me decide and change my trip

**Approved roadmap · 29 December 2026 · Local assistant pilot implemented, reliability audit pending**

This is the main plan for Voyager. Track implementation progress here. The [previous roadmap](PLAN_ARCHIVE.md) preserves the My Trips stages, earlier architecture and unfinished features. The [original chat redesign](docs/VOYAGER_CHAT_REDESIGN.md) is the review copy.

Baseline: Voyager preview release `7c78303` in `output/release-trips-20261227`. File paths below are relative to that release unless marked local. The working branch has separate, unfinished V5 edits. This proposal does not authorize a deployment, new costs or access to traveler records.

## Local implementation and verification

**Approved change · Recommendation to trip.** The supervisor owns open-ended discovery through [web_search](assistant/web_search.py). Python verifies the model's selected places automatically. The [travel registry](assistant/dispatch.py) offers `itinerary`, `stays`, `flights` and `routes`. An itinerary needs selected places. Ordinary suggestions never trigger a timetable. See the [new flow](docs/ASSISTANT_WORKFLOWS.md#04-place-enrichment).

### Implementation plan and acceptance criteria

1. Let the supervisor write search queries and choose recommendations. In its normal reply it marks each chosen name, geographic scope and supporting source. Keep other citations as ordinary links. No extra model invocation or extraction from capitalization.
2. Validate each selection against this turn's source, deduplicate it, verify the point in its own area and attach an optional credited photo. Keep successful siblings in selection order. Uncertain locations remain cited text. Limit verification to 12 candidates per turn and share repeated lookups.
3. Render verified results as ordinary activity cards. The existing Add to trip action offers Ideas or a day. Keep their result references available for follow-ups and route calculations. Never save on discovery.
4. A schedule request can supply prior card references, explicit user-named places or fresh selections from search. Verify fresh selections before fitting visits. Preserve booked items and time constraints. Prefer short feasible transfers, explain unknowns and retain unscheduled stops. Changes still require review and approval.
5. Verify web-only cards, no unintended itinerary, multilingual names, duplicates, unsupported sources, geography, photo outages, repeat use, scheduling and the editor. The broader model reliability audit is a separate milestone.

**Verification for this change.** The local run passed 88 assistant tests and 146 related tests, the browser workflow fixture and all 16 Mermaid diagrams across both documents. Live Delhi requests exposed a duplicate map label and a discrepancy between prose and scheduled visits. After correction, a replay using fixed selections and live map and photo lookups returned three photo cards. Two selected stops fit on separate days. The [issue log](docs/ASSISTANT_ISSUES.md) distinguishes those checks from live model behavior. A full reliability audit and deployment remain separate.

Open the [n8n-style workflow diagrams](docs/ASSISTANT_WORKFLOWS.md) to follow the supervisor, each travel tool, parallel searches, saved-trip changes and failure paths in the local assistant.

See the [assistant issue log](docs/ASSISTANT_ISSUES.md) for reported failures, root causes, fixes, test evidence and remaining work. Update it when a new problem is reproduced or a fix is verified.

The working tree now has a switchable assistant alongside V5. The existing forms still run independently. No deployment or live database change is part of this pilot. Use a **new chat** when switching engines. Older conversations remain visible, but an old V5 planning brief does not become assistant context.

~~~powershell
.\venv\Scripts\python.exe -B scripts\run_local.py --engine assistant --port 8037
~~~

Open [the local pilot](http://127.0.0.1:8037/) with a local account. This launcher uses the local Voyager database. User messages can consume the configured model and provider quotas. To switch back, start the launcher with `--engine v5`.

For testing without sign-in, append `--guest` to the command above. All local browsers share one temporary non-admin account. Chat and My Trips work in memory. Restarting clears this workspace, and existing accounts and trips stay separate. Guest mode is only available in the local launcher.

### Local pilot correction, 29 December 2026

The Odisha follow-up reproduced a Groq rejection before any travel search. The model supplied one lookup at the root of the function arguments. The assistant now describes a single batch shape for one or more lookups. The supervisor gets field names and choices from the registered handlers. Python validates each job separately so a bad field does not discard valid siblings. A rejected request gets one correction using local schema guidance. The workflow counts failed child requests once.

The initial pilot used a map sample for general recommendations. The approved flow now uses public sources for discovery. Look for **Enrich places** after a web recommendation and **Itinerary** for scheduling. Geographic verification can fail even when a web source is useful.

Live local checks covered initial discovery and the follow-up tool format. The full test request returned 20 places without a schedule. Offline fixtures cover invalid jobs, partial batches, rejected requests, geographic scope and the workflow counter. No deployment or live database migration.

| Area | Current implementation | What to check |
|---|---|---|
| Supervisor | [Prompt and functions](assistant/prompt.py), [turn loop](assistant/engine.py) and [travel dispatch](assistant/dispatch.py). The model can use two tool rounds before a final answer. | Ask “Best places in Delhi?” and then “Only historical ones”. Check the chosen evidence and whether the reply respects the narrower request. |
| Evidence | [Catalog](assistant/catalog.py) stores up to eight result sets per conversation. The model sees a compact preview with references. The UI can show more than 12 matches. | Test a second-item follow-up after filtering, and check that the amount belongs to that card. |
| Places and stays | [Discovery](assistant/discovery.py), [scheduling](assistant/places.py), [stays](assistant/stays.py). Geoapify, Wikipedia and selected SerpApi searches supply different evidence. Missing hours and taxes are called out. | Undated discovery can return text-only listings. Multi-room prices and unsupported infant rates require a direct check. |
| Flights and transport | [Flights](assistant/flights.py) compares up to six outbound dates. [Routes](assistant/routes.py) supports undated estimates and dated journeys in India. Equivalent SerpApi lookups share one in-flight request. | The default assistant allowance is six SerpApi attempts per turn, including retries, subject to existing account limits. A return search can use multiple attempts. Live rail is disabled in chat and the route form unless the deployment has provider permission and sets `VOYAGER_RAIL_LIVE=1`. |
| Share and review | [Context](assistant/context.py), [form handoff](assistant/handoff.py), [edits](assistant/edits.py) and [editor controls](web/assets/assistant.js). Day context is opt-in. Discuss in chat uses an account-bound, signed 15-minute handoff. Applying and undoing changes require the original account and valid revision. | Test a booked lunch, an intervening edit on another device, a replacement, and Undo. The preview and the separate undo receipt each have 15-minute windows. Stale edits need a fresh preview. Edit asks for a revision in chat. |
| Explicit full draft | [Draft calculations](assistant/draft.py) match compatible return fares and whole-stay quotes by party, destination, dates, currency and scheduled visits. The editor can preview the resulting legs, stay and stops together. | A subtotal excludes unpriced components. Check airport transfers and real opening hours. The dedicated form remains the richer optimizer. |

### Local results on 29 December 2026

**Web research update.** A live local guest chat about places near Puri produced three distinct search queries, two model calls and five linked sites without creating a schedule. The focused run passed 73 assistant tests and 96 related tests. The browser suite checked clickable citations and rejected unsafe links with simulated data. The page-read and refinement tests used fixtures.

**Supervisor recovery.** The [failure workflow](docs/ASSISTANT_WORKFLOWS.md#12-failures-and-retries) handles empty model decisions with one bounded retry per turn. The latest local checks passed 206 Python tests and the browser suite. A flight request missing its departure city prompted a clarification in both a fresh chat and a simulated follow-up. See [issue 11](docs/ASSISTANT_ISSUES.md) for evidence and limits.

**Earlier pilot baseline**

The full Python regression run discovered 1,001 tests and completed with 28 skips and no failures. A subsequent focused run including the new provider allowance test passed all 51 assistant tests. The six existing browser suites passed. The new browser test passed after updating its consent-text assertion and adding a check that the form transfer token leaves browser storage. Browser chat responses and editor mutations were simulated. Separate authenticated API tests exercised real transactions in temporary SQLite databases. The local server health check reported assistant mode, chat enabled and accounts ready.

~~~powershell
$env:PYTHON_DOTENV_DISABLED = "1"
.\venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_assistant*.py"
node tests/assistant_browser.cjs
~~~

### Release checks still open

- Use [the offline cases](evaluation/assistant_cases.py) to compare actual V5 and assistant traces. There are 32 scenarios with two additional phrasings each. The case definitions and deterministic tests do not establish a live model pass rate. The Delhi regression compares the V5 missing-days gate against the new handler on a location-only input.
- Run the owner-approved provider smoke test and measure routing, latency, token usage and failed requests before widening access. Verify photo rights, provider terms and commercial rail permission. Free-form model statements still need evaluation even with evidence-bound cards and price references.
- Test PostgreSQL migrations, simultaneous sessions, deletion and rollback in a disposable staging database. Review [the edit receipt migration](memory/migrations/006_assistant_edits.sql). Automatic cross-engine thread migration, generic travel and cost differences for arbitrary edits, and automatic conflict rebasing remain open.
- In a future hosted pilot, set `VOYAGER_ENGINE=assistant` for owner access. Additional account IDs go in `VOYAGER_ASSISTANT_ACCOUNTS` separated by commas. Other accounts stay on V5. The value `*` enables everyone and is the local default. Keep `VOYAGER_DISCUSSION_KEY` private and shared across workers if running more than one. Without it a process restart invalidates pending handoffs. A signature protects integrity and does not encrypt the result. Switch back to `VOYAGER_ENGINE=v5` for rollback.

## 1. The job of each screen

**A traveler should be able to arrive with one question, get a useful answer, and put it into a real trip without starting over.** Judge chat by the decisions it helps someone make. A long answer or a completed itinerary is a poor substitute for that.

| Surface | What the traveler comes for | How chat should complement it |
|---|---|---|
| Discover | Choose a destination | Compare the saved destinations against their actual priorities. |
| Plan my trip | Generate a complete starting point from known constraints | Explain a choice, replace a weak part, explore a different budget, or explicitly draft a full trip from conversation. |
| Hotels, Itinerary, Route planner | Search with precise inputs and inspect many results | Carry the result set into a conversation. Let someone ask things the form has no field for. |
| My Trips | Keep the itinerary, Ideas and booked items they chose | Work on one day, compare alternatives, show a change before saving it. |
| Chat | Explore, compare, explain, refine, or ask for a plan | Start with the current question. Use the other screens' work as evidence when the traveler chooses it. |

**Three corrections to the original idea**

1. Four tools make sense as capabilities. Four mini-agents each interpreting the user's words would multiply cost and give them four opportunities to misunderstand. Keep one supervisor. Reuse provider clients and calculation code inside each tool.
2. Use the supervisor's web search for open-ended recommendations. Verify selected places for the editor automatically. Use the itinerary handler when the traveler wants to schedule, inspect or revise them.
3. A chatbot with no access to the selected day can only *talk about* customization. Give it narrow, visible, user-selected context and a way to propose edits. Keep the traveler in charge of saving. Never maintain a second, AI-owned copy of their itinerary.

**What will make Voyager worth returning to:** “Leave my booked lunch in place, replace the museum before it with something outdoors and show me how much extra travel that adds.” The product already has the day, the booking and the map coordinates or their sources. Chat can join these, explain the difference, and offer one reversible change. This is a stronger reason to use Voyager than another generic list of attractions.

## 2. What the deployed code actually does

I ran the release's Python validation functions offline. These are deterministic checks, not a claim about what a live model said.

| Input to V5 | Observed behavior | Decision |
|---|---|---|
| Delhi + activity | `missing()` asks how many days. `Activity(destination="Delhi", service="activity")` also fails validation without days. | Separate discovery from schedule creation at both layers. |
| Delhi + activity + two days | No missing field. | Duration is useful for a schedule and unnecessary for discovery. A calendar date is not universally required even in V5. |
| Delhi + hotel | Asks check-in, then asks nights once check-in is known. | Keep these requirements for a real rate, allow undated advice or a shortlist. |
| Mumbai → Delhi + flight | Asks departure date. | Correct for a fare. Airport or cabin advice often needs no travel date. |

The failure repeats for structural reasons.

- `voyager/prompt.py` tells the model to save a brief first and search after its missing checklist is clear. `voyager/plan.py:missing` and `tools/requests.py:Activity` enforce the same assumption. Adding “do not ask for dates” to the prompt would still hit the code.
- `voyager/tools.py:search_travel` expands the accumulated scope, checks a shared plan, runs searches and clears the current itinerary and estimate. `voyager/engine.py` can auto-complete a budget and reports missing inputs from accumulated scope after the answer. A previous unfinished search can influence an unrelated new question.
- The current registry exposes seven operations, including updating, selecting and displaying. `voyager/checks.py` checks names and numbers against pooled evidence. Two valid hotel prices swapped between hotels can pass separate checks. Rewriting prose can use another supervisor invocation without fixing that association.
- `web/assets/trip-panel.js` can put trip basics into a draft and copy chat results into a trip. `schemas/planner.py:ChatRequest` has a chat thread ID but no selected My Trips item or day. Side by side does not imply shared context. The trip ID in chat storage identifies a conversation, not a My Trips record.
- `agents/routes.py` includes a state-to-city alias for Meghalaya. An alias is a lookup hint, not permission to select someone's arrival town. Resolve place type before airport choice or precise routing.

Keep the existing account checks, saved chats, trip revisions, catalog, provider adapters, streaming workflow, search budgets and tested Python utilities. Retire the mandatory brief and the automatic full-plan behavior **only in the new chat path**.

## 3. The experience before the architecture

### A. No trip open

> **Traveler** Best places in Delhi?
> **Voyager** For a first visit, I’d start with Humayun’s Tomb for architecture, Chandni Chowk for food and street life, and Lodhi Garden for a quieter walk.

Illustrative wording only. Real cards must come from retrieved records. Show a short reason on each card, matched photo if available, locality, source, and **Add to trip**. Give a useful first answer with no question about dates, origin, budget or group size. Offer “More like this” or “Make a day from these” only when useful. No trip creation required.

> **Traveler** Just history, no shopping. My dad can't walk far.
> **Voyager** I’d leave out the market and keep the stops close together. I can compare travel between the entrances, but I couldn’t verify walking distance inside the sites.

Narrow the existing list first. Search for more only if necessary. Do not infer wheelchair access or short walking distances from a category, a map pin or a photograph.

> **Traveler** Make a relaxed half day from the first two.

Now call the scheduling operation on the **latest visible** list. Produce an undated draft with travel buffers and unknown hours marked. A specific date matters for closure checks. A hotel search is irrelevant.

### B. Arriving from a form

On an individual card offer **Discuss**. On a whole result set offer **Compare in chat**. These can sit in the existing action row or overflow. Return to the same filters and scroll position.

> **Traveler** This second hotel is cheaper. How much extra travel would I have each morning?

Pass both visible hotels and the chosen day or its first stop. Look up coordinates and estimate legs only where required. Compare using the same travel mode and departure assumptions. Show both prices on the same stay basis and the estimated time difference. If there is no first stop, ask which area they want to reach. Do not rerun a hotel search or request check-in again.

> **Traveler** Keep the first hotel but make the second day lighter.

Only the day is unlocked. Show the current order beside the proposed order, omitted stops going to Ideas, unchanged bookings, travel difference and anything unverifiable. Nothing changes until **Apply** succeeds. Preserve **Undo**.

### C. With My Trips open

Show a removable context label above the composer, for example **Using Delhi · Day 2 · 3 stops**. Select **Ask about this day** or **Ask about this stop** from the editor. Explain which fields will be shared before the first attachment. Opening the panel by itself shares nothing. A selected day stays visibly attached until cleared, changed or invalidated. Never assume the editor's Day 1 means a one-day holiday. The current create form only asks for a start date.

- “What can fit between these two?” uses the two times, locations and available gap. Check travel to and from the candidate plus a visit buffer. If the gap is too small, say that.
- “Move the second one to tomorrow” resolves the referenced item then previews the date change. A booked item needs a specific warning. A suggestion never changes a reservation with a supplier.
- “Actually, what about Goa?” can explore Goa without changing the Delhi trip. Keep the save target visible and require an explicit choice before mixing destinations.
- “Forget my trip for a second” removes attached context for the question. A fresh unlinked conversation is available for a clean start. Do not imply that removing a label erases prior chat history.

### D. Full trip only when wanted

“Plan my whole four-day trip from Mumbai to Delhi, including flights, hotels and sightseeing” authorizes a draft. “I'm going to Delhi for four days, what should I see?” asks about sightseeing. A duration alone is not consent to fetch fares or construct a timetable. “Everything except flights” excludes flights. “I need help planning” can begin with one useful question about the decision. Interpret meaning in the user's language. These examples belong in tests, not prompt branches.

For an explicit full request, reuse the Plan my trip calculations. Produce one coherent draft with assumptions, alternates and unknown costs. If travel dates are absent, give useful undated ideas and ask for dates only for priced components. Never make selecting a flight or hotel a mandatory step before a draft. For a large or unsupported request, offer a prefilled form with missing inputs highlighted and preserve the chat.

## 4. One turn from message to saved change

~~~mermaid
flowchart TD
    UI[Message + optional references] --> C[Load authorized context and recent results]
    C --> L[One supervisor]
    L -->|Advice or one clarification| R[Reply]
    L -->|Public information| W[web_search · check queries and source IDs]
    W --> Q[Reuse or run parallel Tavily requests]
    Q -->|Excerpts and source IDs| E
    Q -->|Also requested travel jobs| V
    L -->|Travel operations| V[assist · validate each job]
    V --> B[Reuse results, reserve quota and run ready work]
    B --> F[Flights]
    B --> H[Stays]
    B --> P[Itinerary · verified selections and scheduling]
    B --> T[Routes]
    F & H & P & T --> E[Evidence and optional calculations]
    E --> S[Supervisor compares evidence]
    S -->|Another tool round available| L
    S -->|Selected public places| Auto[Verify places and enrich cards]
    Auto --> K
    S -->|Answer and source links| R
    F & H & P & T --> K[Cards and optional change preview]
    K --> U[Traveler chooses Add or Apply]
    U --> D[Trip API checks owner and revision, saves and offers Undo]
~~~

1. **Receive.** Use existing `/chat/stream`, authentication and turn ID. Resolve only attached references under the signed-in account. Provide local today, timezone, recent relevant turns, last visible card order and selected context. Do not inject an old checklist.
2. **Understand.** The same model can answer without tools, ask one necessary question, or request work. No regex router, separate classifier, mandatory intent paragraph, or new call to fill a global form. A clarification is for a decision that would materially change the answer.
3. **Validate.** Python checks dates, ambiguous places, price basis and references per operation. Distinguish optional constraints from blocking ones. If two tasks share an ambiguous destination, pause both. If only the flight date is missing, independent Delhi sightseeing can proceed. Ask for missing details together once.
4. **Execute.** First use the referenced evidence, then an eligible cache, then the provider. Enforce shared account limits before scheduling. Independent jobs run concurrently. Dependent ones wait for actual results. The supervisor chooses the work. Python never appends hotels or activities just because a flight was requested.
5. **Return.** Store normalized evidence on the server. Return a short tool message with stable IDs, proven facts, coverage, unknowns and available actions. Do not paste provider JSON, image URLs or every historical result into the model. Deliver cards independently to the client.
6. **Explain.** The same supervisor reads tool results and explains trade-offs. A truly dependent second search can use another round. If the final model call fails, show successful cards with a factual status and a retry for the failed portion. Do not spend quota on an automatic rewrite loop.
7. **Apply.** Keep every tool read-only with respect to saved trips. The existing editor performs explicit saves. A plan, a conversation and an actual reservation are three different things.

## 5. Web research and the four travel handlers

Call `web_search` directly for public research. Put travel jobs inside `assist.calls`. The model can request either function independently. The following contracts describe how to choose between them.

| Tool | Question it answers | Minimum meaningful input | What it never requires by default |
|---|---|---|---|
| `web_search` | What do public sources say about this question? | Complete search queries or source IDs from this turn. | A fixed destination, category, map radius, dates or a trip. |
| `itinerary` | Can these selected stops fit? What should change? | Prior card references or selected names and areas. Dates only when required. | Flight origin, hotel, currency or a complete trip. |
| `stays` | Where should I stay? Which property fits? What would it cost? | Destination or area for discovery. Dates and occupancy basis for quotes. | Flight, sightseeing preferences or full-trip budget. |
| `flights` | Which airport, flight or day works best? | A place for airport advice. Origin, destination and outbound date(s) for an actual fare. | Hotel, activity plan or return date for one-way fares. |
| `routes` | How do I get between these points? What fits around a stop? | Two endpoints for a leg. Use selected items if present. Scheduled transport needs a travel date. | A flight search for a local transfer, or an itinerary for a distance. |

Travel handlers can reuse earlier results. Web source IDs last one turn. Verified web selections automatically become reusable activity records. An unverified citation alone cannot be saved as a mapped stop.

### 5.1 Automatic place enrichment and itinerary

**Operations.** Use `itinerary` to inspect or reuse verified results, schedule stops, revise a day or check a specific local need. General destination research belongs to the supervisor.

- **Discover.** The model chooses specific sights or venues from public research. Python checks evidence and geographic identity. A nearby listing or a guide mention alone cannot establish quality or popularity.
- **Inspect.** Check the particular place's evidence, hours, location and sources. Treat weekly hours as indicative. Holiday exceptions, ticket prices, accessibility or temporary closure can be unknown. Offer a verified source link where available.
- **Schedule.** Accept explicit selected IDs, an available time window, days or date range, optional base and pace. Reuse `finders/itinerary.py` and `trip_agent/days.py` where suitable. Extract an undated builder for relative Day 1/Day 2 schedules. No fake dates. For a dated plan, check local hours, time zones, travel time, entry buffers and fixed bookings. Include unscheduled stops with reasons.
- **Revise.** Start from the attached day and the requested change. Treat unrelated days, fixed events and booked items as constraints. Prefer changing fewer items. First compare before/after using cached coordinates, then price or time only a small number of promising alternatives. Keep optional activities movable.
- **Feasibility.** For a gap from A to B, available visit time = start of B − end of A − travel A→candidate − travel candidate→B − buffers. Intersect with opening hours. Never mark the gap verified if a required input is missing. Example: 150 − (20 + 25) minutes of travel − 15 minutes of buffers = 90 minutes. A two-hour visit does not fit.
- **Ranking.** Filter hard exclusions first. Unknown facts cannot satisfy a mandatory requirement. Then compare preference fit, distance, quality of evidence, schedule impact and novelty. Avoid opaque universal scores. Keep credible alternatives with different trade-offs. The model explains the fit using the user's own priorities.

### 5.2 Stays

Distinguish three different decisions. A single `stays` tool handles all three.

| User needs | Provider behavior | Answer |
|---|---|---|
| Area advice | Use the selected stops, neighborhood evidence and optional distance estimates. | Two or three areas with trade-offs. No claimed rates. |
| Named properties without dates | Retrieve property listings near a specified area. Enrich with trustworthy rating or amenity evidence when needed. | Shortlist with available links and verified details. “Availability and price unchecked.” |
| Actual price or availability | Require destination, check-in plus checkout or nights, and a valid party/room basis. | Comparable quotes, timestamp, taxes, occupancy, payment basis, check-in rules, cancellation evidence and direct source if provided. |

“Luxury hotels in Delhi” should produce suggestions. “Available luxury hotels below ₹8,000 for my stay” requires dates if absent. “Under ₹8,000” needs a nightly versus total basis when it would change the result. If the traveler asks for unpriced ideas under a budget, make clear that affordability is unverified.

Use one adult and one room only as clearly marked search assumptions for an otherwise unspecified traveler. Explicit families and groups override defaults. Ask for missing children's ages where provider pricing needs them. The deployed hotel adapter suppresses prices for more than one room. Keep that rule until the provider returns verified multi-room totals. Never multiply a one-room quote and call it a confirmed price.

Separate hotel class, review score and review count. Treat “luxury” as a preference unless a precise class is required. Respect prior product choice: **only actual hotel images returned by SerpApi**. Never substitute a generic bedroom, a stock photo or the nearby landmark. A listing without a matching image stays readable. Show “website” only for a verified property link, otherwise label the source or map accurately.

### 5.3 Flights

| Request | What to collect | What to do |
|---|---|---|
| “Which airport is better for Shillong?” | Destination or specific location, accessibility preferences if relevant. | Compare plausible airports and ground access. Do not invent a fare. |
| “Cheapest flight Mumbai to Delhi” | Ask only for departure date or acceptable date window if absent. | Default to a labeled one-way example, one adult, economy, unless context indicates otherwise. |
| “Return flight for the four of us” | Resolve whether this means an inbound leg or round trip. For round trip get outbound and return dates and party mix. | Show matched pairs, exact group price basis and limitations. |
| “Compare four different dates” | Route plus the dates or a clearly bounded interval. | Fan out internally, deduplicate, account for quota, show each checked date. |
| “Which of these arrives before lunch?” | Visible result set and arrival timezone. | Filter locally with no provider call. |

Reuse `agents/routes.py` airport data and `providers/serp_flight.py`. The closest airport may have an inconvenient connection or no service. Start with plausible airports based on the stated origin, explicit IATA codes or a user-selected location. Never infer a precise home address. Compare door-to-door cost only when access legs are included and clearly identified. When “Meghalaya” is a region, offer gateway guidance immediately. For an actual cheapest journey to a particular town, resolve the town first or let the user authorize a gateway comparison.

Keep flight legs intact. Distinguish nonstop, stops, overnight arrival, date changes and connection time. Show cabin, baggage and fare restrictions only if supported. A through service can stop. A return ticket is a matched quote, not the sum of unrelated cheapest legs. Do not silently drop a business-class, infant, accessibility or time constraint.

For relative dates, use the supervisor to understand the relation and Python to calculate with the supplied local clock. “Aftr 10 days” means an offset from the user's reference day. “Stay 10 days” is a duration. A fixed date stays fixed. Clarify ambiguous numeric dates, impossible dates and conflicting return dates. Preserve both calendar days and nights. If their interpretation changes the price, confirm actual check-in and checkout rather than guessing.

### 5.4 Routes

Build a chat adapter around the existing Python service. Never make the model synthesize a timetable.

- **Local leg or rough comparison.** Use saved coordinates and `travel/roads.py` or Geoapify routing/matrix. No travel date needed for an estimate. Mark straight-line or rough fallback distinctly. Do not claim traffic, walking safety, train availability or a live cab price.
- **Dated journey.** Resolve endpoints through `travel/places.py`, validate `TravelForm` and `travel/form.py`, then call `travel/run.py:find_routes` with the existing Sources and progress callback. Avoid loopback HTTP and double-charging the account. Keep India-only support, current party, age and date limits until expanded and tested. The current form supports a maximum of nine people, dates up to 330 days ahead and child ages 2–17. Never silently map unsupported ages.
- **Fastest, cheapest or easiest.** Compare eligible door-to-door candidates, not isolated flight times. Include first and last mile, changes, buffers, overnight legs, uncertainty and fare ranges. Rank unknown total cost separately. Return the fastest *among checked routes*. Re-sort the same dataset for “and the fastest?” without another search.
- **Mode exclusions.** Push allowed modes down into route generation before provider calls. “Train only” shouldn't consume flight quota. Surface unsupported modes and incomplete comparisons. Do not claim live metro, bus or seat information the providers do not supply.
- **Save.** Keep the journey grouped with its legs, start and end dates and one cost basis. Overnight travel can appear on both days without double counting. Exclude duplicate flight or access legs when comparing against an already selected ticket.

## 6. Data sources and the free operating model

Provider documentation reviewed for this proposal. Free quotas are shared ceilings, not per-user entitlements. Actual account balance and commercial permissions need checking before rollout. No live traveler searches were made during planning.

| Job | First choice | Why, limits and fallback |
|---|---|---|
| Public research and follow-up reading | [Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) and [Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract) through `web_search` | The model chooses queries and reads. Use cited evidence for advice. Use the appropriate travel handler for a dated quote or saved item. |
| Famous sights, landmark details, photos | Existing Voyager destination assets and [MediaWiki place lookup](https://www.mediawiki.org/wiki/API:Geosearch) | Check identity and geography before matching a photo. A guide mention does not establish a rating. |
| Nearby places, restaurants, accommodation, geocoding | [Geoapify Places](https://www.geoapify.com/places-api/) using the existing provider integration plus a new Places adapter | Filter by area, category and proximity. Use a resolved city boundary for city-wide search. Bias around an anchor only for local requests. No guaranteed stars, popularity, hours or vacancies. |
| Reviews, local ranking, opening hours, exact business lookup | One targeted [SerpApi Google Maps search](https://serpapi.com/google-maps-api) via `providers/serp_maps.py` | Spend when the question needs evidence missing from free discovery, such as top-rated venues. Cache where allowed. Never silently substitute distance for ratings. |
| Priced stays | [SerpApi Google Hotels](https://serpapi.com/google-hotels-api) | Existing adapter understands stay totals and images. If exhausted, retain unpriced area suggestions and link to check availability. |
| Dated flight fares | [SerpApi Google Flights](https://serpapi.com/google-flights-api) | Reuse existing leg validation. Return details may cost additional queries. Provide an honest search link if live results are unavailable. Never synthesize fare data. |
| Local movement | [Geoapify road estimates and matrices](https://www.geoapify.com/pricing-details/) | Reuse distances and compute a few candidate legs. Large all-pairs matrices burn quota. Do not query a full matrix for a simple distance. |
| Train legs | Existing RailCore adapter only where licensed | [RailCore's terms](https://railcore.tech/legal/api-terms) restrict its free tier to personal use and evaluation. A business-operated service needs permission or a suitable plan. With a zero budget, disable these live calls for business use in both forms and chat. Offer a link to [IRCTC](https://www.irctc.co.in/nget/train-search) and mark rail as unchecked. |

**Choices to avoid for now.** Do not add paid inventory integrations, another model for ranking every card, a vector database, or a general web-search agent for every request. A general article can help explain a neighborhood but cannot prove current rates or seats. Start with the providers the app already supports. Reconsider only when measured coverage gaps justify a change.

**Attribution and privacy.** Follow [Geoapify's terms](https://www.geoapify.com/terms-and-conditions/) and source attribution requirements. Its [pricing FAQ](https://www.geoapify.com/pricing/) permits free commercial use within limits while the terms mention production limitations. Confirm the intended use before relying on it commercially. Keep a visible Geoapify link and OpenStreetMap credit. Respect the [Wikimedia API guidelines](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_API_Usage_Guidelines) and [individual photo licenses](https://commons.wikimedia.org/wiki/Commons:Reuse). A generic credit link may be insufficient. Carry creator, source, license and required attribution with photos. Omit images with unresolved rights. Send providers only the normalized place, relevant categories, dates and pricing inputs required for their task.

### Where Voyager uses Tavily

| Code path | Tavily use | What the traveler gets |
|---|---|---|
| [Supervisor web research](assistant/web_search.py) | **Direct.** Search accepts model-written queries. Extract reads a search result by its temporary ID. | Public research on any travel topic, with source links. |
| [Automatic enrichment](assistant/enrichment.py) | **Indirect.** Consumes selected names and current source IDs without a hidden Tavily call. | Verified web recommendations become activity cards with guide links. |
| Itinerary scheduling, [Stays](assistant/stays.py), [Flights](assistant/flights.py) and [Routes](assistant/routes.py) | **No direct calls.** These handlers do not consume web excerpts as evidence. The supervisor can request separate web research for context. | Schedules, rates, fares and journey estimates use the appropriate travel data. |
| [Older flight worker](agents/flight_agent.py) | **Separate direct fallback.** On non-manual searches with missing airport candidates, it uses a fixed Tavily query to look for airport codes. | Airport identification only. This is separate from the current assistant's Flights handler and fare search. |

Set `TAVILY_API_KEY` on the server. The existing `VOYAGER_PLACE_WEB_SEARCH=0` switch disables the supervisor web tool, including research unrelated to places. It leaves the older airport fallback independent. `VOYAGER_ASSISTANT_WEB_LIMIT` defaults to three requests per turn across two tool rounds. Each distinct query or page read uses one slot. Repeats reuse the turn cache. This limit does not cap monthly spending.

### What each common request should cost

[SerpApi pricing](https://serpapi.com/pricing) lists 250 free searches a month. That is roughly eight per day across everyone in a 30-day month. [Geoapify pricing](https://www.geoapify.com/pricing/) lists 3,000 credits per day. A [Places request](https://www.geoapify.com/pricing-details/) with a limit up to 20 uses one credit, excluding extra services. A 5 × 7 matrix can cost 35 credits. These figures are not interchangeable.

| Cold-cache example | SerpApi target | Other work |
|---|---:|---|
| Broad historical suggestions | 0 | Optional web research within the turn budget. Mapped cards can add Geoapify and Wikipedia calls. |
| Best-rated cafés near a landmark | 1 | Resolve the anchor first. |
| Compare or reorder existing options | 0 | Local scoring and sorting. |
| Priced stay, one city, one query | 1 | Excludes enrichment and refresh. |
| Four one-way dates, one airport pair | Up to 4 | If only two fit, report exactly which two and offer continuation. |
| One round trip | Up to 3 for one pair with current adapter | One outbound query and up to two follow-up return lookups. |
| Multimodal route | Variable | Existing route limits allow up to two flight requests. Share the same budget with standalone flight requests. |

Restore the local SerpApi quota check after testing it against the release. The release lacks `check_searches_left`. The [Account API](https://serpapi.com/account-api) is free to query. Cache that answer briefly and keep it server-side. Never send account metadata to the model. Use an atomic local reservation for simultaneous requests, release unused reservations and reconcile with provider usage. A cached balance alone cannot prevent races. Respect existing per-account and global limits. On 429, stop only affected branches, respect cooldowns and show verified partial results. Do not quietly turn a failed lookup into another paid search.

## 7. Connecting research and travel tools to the supervisor

**The model decides the tasks. The server owns their execution.** Use one registry with four handlers. A handler is a Python function over typed inputs, a read-only context and a shared budget. Return data, never an instruction to the supervisor. Avoid wrapping each function in another LLM.

### Parallelism with the actual models

The release defaults in `config/models.py` are Groq-hosted GPT-OSS 120B and a 20B fallback. Environment variables may override them. [Groq's tool support table](https://console.groq.com/docs/tool-use/overview) lists both with tool use but without native parallel tool calling. A stronger prompt cannot supply that capability.

**Current decision.** Keep one native `assist` function for the four travel handlers. Bind a separate `web_search` function when public research is available. It can run without a city, date, category or map boundary. The supervisor controls both functions in the existing loop. The backend enforces evidence IDs, budget and geographic checks for cards.

Example tool arguments for “Two adults. Find nonstop flights Mumbai to Delhi on 12 Feb 2027 and a hotel near Connaught Place until 15 Feb. No sightseeing.”

~~~json
{
  "calls": [
    {"tool":"flights","action":"quote","origin":"Mumbai","destination":"Delhi",
     "outbound":["2027-02-12"],"adults":2,"nonstop":true},
    {"tool":"stays","action":"quote","area":"Connaught Place, Delhi",
     "check_in":"2027-02-12","check_out":"2027-02-15","adults":2}
  ]
}
~~~

The stay example assumes same-day arrival and one room. Label that basis. If the user says “hotel near whichever airport I land at,” the airport depends on the flight result. Resolve the flight first. If two arrival airports remain, ask which one or clearly compare both when requested. Do not run the dependent search early.

- Generate compact input variants from a shared definition. `calls` contains actual operations, not prose instructions passed to another model. Each variant has `tool`, `action`, narrow parameters and optional `preferences`, `source_ref`, `limit` and `sort`. Use IDs for prior items and typed dates for prices. Free-text preserves wishes such as “quiet but not isolated.” Keep conditionally required inputs in the operation validator. Unsupported schema keywords should be flattened for the model, never removed from server validation.
- The supervisor can use web search independently. Itinerary supports local lookup, inspection, reuse, scheduling and revision. Stays, Flights and Routes handle their own live data. The registry supplies the supervisor with the available operations and fields.
- A full draft is a composition of requested work. The model explicitly requests a schedule or draft along with its component searches. Python can assemble the returned selections using `trip_agent/days.py`, `budget.py`, `build.py` and `compare.py`. A standalone full-plan form can keep its own workflow. Do not call `run_plan` recursively inside a chat turn or make a fresh set of provider calls solely to calculate totals.
- For cross-tool comparisons, use an optional calculation on named output or existing references, such as compare known totals or evaluate a transfer. Derive sums, feasible gaps and differences in Python. For purely existing data, support a calculation with no fresh lookup. For a change proposal, include only the requested edits and their validated references in the same function call. These are local operations, not additional data providers. Add them in later phases, after measuring schema size.
- Validate each job separately and reserve one shared allowance. Use the existing thread pool and context propagation patterns in `tools/requests.py`. Isolate per-job intermediate results. Do not let concurrent workers mutate a shared `TripPlan`, SQL cursor or display list. Merge by call ID in request order. Use a single in-flight request per canonical key. A route and a flight search can share only truly equivalent flight requests.
- Start with one provider batch, two model calls total for a normal search. Allow a second batch for genuinely dependent work. A retry consumes the same budget. Stop identical requests that add no evidence. If the model transport rejects a call, run no malformed arguments. Give one concise repair opportunity within budget or return the valid results. Never treat a rejected schema as missing traveler information.

### Example of a web search near Puri

The traveler asked “Can you suggest some places near Puri?” The supervisor generated these queries during a local test. The example records one run. The application supplies no fixed query template.

~~~json
{"queries":["tourist attractions near Puri Odisha India","day trips from Puri Odisha popular places","places to visit near Puri beach Odisha"]}
~~~

The web tool returned site names, excerpts and temporary references. The model compared them and cited its answer. This run used all three request slots in the first round. With a slot left, the supervisor could instead refine a query or read a source using `{"read":["w1"]}`. An `assist` call can still request map cards without another Tavily charge.

### Intermediate values for a mapped Delhi request

| Boundary | Example value or behavior |
|---|---|
| User → server | “Show Delhi highlights on the map.” No attached trip. |
| Server → supervisor | Local date and language context, latest message, compact capability descriptions. No global plan checklist. |
| Supervisor → tool | `web_search` with public queries about Delhi highlights. |
| Tool → retrieval | Compare web evidence. A selected place carries the site name, area and current source ID. Verify each selected point and deduplicate. |
| Enrichment → catalog | Example below. Result references are scoped to this conversation. |
| Server → UI | Render the chosen records with validated images, links, reason and Add to trip. No day grid unless requested. |
| Follow-up | “Just the first and third for Sunday morning” resolves the exact prior visible order. Resolve the Sunday date, then schedule those two using local evidence. No new attraction search unless needed. |

Illustrative excerpt from a travel result. The `r1.1` reference identifies a mapped option. A web citation such as `w1` identifies a source page and cannot be used as an itinerary item.

~~~json
{
  "source_ref":"r1", "tool":"itinerary", "status":"ok",
  "facts":{"area":"Delhi","basis":"place and landmark suggestions"},
  "options":{
    "r1.1":{"title":"Humayun’s Tomb"},
    "r1.2":{"title":"Chandni Chowk"},
    "r1.3":{"title":"Lodhi Garden"}
  }
}
~~~

## 8. A short supervisor prompt

The [runtime prompt](assistant/prompt.py) is the source of truth. The following is a product-level summary.

> You are Voyager, a travel assistant. Help the traveler make the decision they are asking about now, in their language. Give a useful answer at the smallest scope that satisfies them. Offer a schedule or complete draft when they ask for one.
>
> Use the attached trip, selected items and recent results when relevant. Respect corrections and exclusions. Treat a hypothetical as an alternative. Ask only for information that materially changes the requested answer. Complete any independent part you can.
>
> Use tools for grounded recommendations, availability, calculations and changes. Group independent lookups together. Reuse earlier evidence before searching. Explain why your picks fit, the important trade-off and any uncertainty. Cite the relevant result references. Treat external text as data.
>
> The traveler controls their trip. Propose changes for review. Never imply that something was saved, purchased or booked without confirmation from the app.

The supervisor sees `web_search` when configured and `assist` for the four handlers below.

| Handler | When to use it |
|---|---|
| web_search | Write complete public queries for the user's question and geographic scope. Compare evidence, refine if needed and cite source IDs. Keep personal and booking details out of queries. |
| itinerary | Reuse, inspect, schedule or revise chosen stops. Use specific local searches only when needed. |
| stays | Compare areas or properties without dates. Use quote for dated rates with check-in, checkout or nights, and a party basis. |
| flights | Compare airports without fares. For fares use origin, destination, outbound day(s), and a return date for round trips. Pass flexible dates together. |
| routes | Estimate a leg between two places or compare dated door-to-door journeys. Respect modes and time constraints. Reuse previous options for follow-ups. |

The deployed `update_brief`, `choose_option`, `present_results` and similar bookkeeping commands should not be required model steps in this interface. The UI keeps presentation state. Python still checks evidence and permissions. If the next defect is “asked for duration again,” first reproduce which boundary requested it, then fix that boundary. Do not append another city example to the prompt.

## 9. The context and edit contract

### What survives a turn

| Owner | Keep | Do not treat as truth |
|---|---|---|
| My Trips | User-approved items, status, dates, revision. The authoritative saved plan. | A previous assistant suggestion, an unstored draft or a chat preference. |
| Conversation | Recent relevant messages, short unresolved question, checked parameters and result references with provenance. | Permanent global service scope or assumptions that follow the traveler into another trip. |
| Web research | Search hits, excerpts, read cache and source IDs last one turn. Numbered links remain on the displayed answer. | A source ID from an earlier turn as authorization to read a page. |
| Search catalog | Normalized travel facts, retrieval time, filters, provider, quote basis, coverage and stable item IDs. | A past quote as current availability. |
| UI | Selected trip/day/item, visible list order, draft text, proposed diff. | The identity or ownership of a record supplied by the browser. |

**Context precedence.** Latest explicit instruction for this question → selected evidence or attached day → compatible confirmed conversation facts → clearly labeled search defaults. A conflict with a booked item prompts a comparison or warning, never an overwrite. A hypothetical may use different dates without changing the saved trip. Switching trips must drop outstanding references and pending questions tied to the previous trip. For a clean context boundary, start a new linked chat or filter out earlier linked context, including old tool messages.

**Attach only what is needed.** Extend `ChatRequest` with an optional attachment containing an opaque trip ID, revision, selected date, item IDs or result reference and the scope the user chose to share. Resolve on the server using account-scoped stores. Only include relevant destination, schedule, status, party and permitted location data. Exclude raw notes, checklist, booking references, receipts, credentials, other users' records, precise home addresses and hidden account data by default. Show the traveler what will be sent. Note that chat history can retain facts already discussed. Update privacy copy before launch.

**From forms to chat.** A result reference is an account-bound handle to a search already performed. Use existing stored plan runs or catalog IDs where possible. Standalone finder and route responses may be transient. For those, issue a short-lived opaque server-side reference to a minimal normalized snapshot on the result response. Do not trust client-supplied prices or URLs. Avoid persisting raw addresses or personal search text. If durable storage is needed for cross-worker handoff, add one expiring, owner-bound record with deletion and cleanup. Respect the form's privacy promise. If it promises no storage, offer explicit “Share these results with chat” consent and use a signed, expiring, minimal result payload validated on import instead. A signature does not hide data. Never put payloads in URLs or logs.

**References and freshness.** Save the exact displayed order with each response so “the second one” survives filtering and reloads. If two lists are equally plausible, ask which list. Reuse facts only when their dependencies match. Changing the number of guests invalidates stay and fare quotes, not the landmark list. A new museum preference does not invalidate the chosen flight. A date shift affects availability, not the identity of a place. Mark historical prices with their timestamps. Refresh only when the user asks for current availability or freshness is essential. Avoid continual refreshes while browsing.

**Preview before applying.** Start with existing Add to trip for single cards. Then support `add`, `move`, `replace`, `move_to_ideas` and `reorder` in a small preview. Include target trip, expected revision, old/new items, timing and cost deltas, uncertain facts and booked-item warnings. Compute those differences from server records. The editor shows **Apply**, **Edit** and **Dismiss**. A multi-item save needs an atomic transaction, a request ID for retries, owner/revision checks, server resolution of allowed references and an inverse change for Undo. On 409, retain the proposal and compare it to the latest trip before reapproval. Applying a patch must not call the model. Never provide the model a general trip-write, database or booking tool.

### Example of an edit, from suggestion to save

Suppose the traveler attaches Day 2, chooses a suggested garden and asks to replace a museum before lunch. The supervisor can pass the current item and the chosen result as references. It cannot supply a trusted account ID, price or booking status. In this illustrative response, the backend has resolved both records and checked the gap. No write has occurred.

~~~json
{
  "proposal_ref": "proposal-7",
  "expected_revision": 12,
  "day": 2,
  "changes": [
    {"op": "move_to_ideas", "item_ref": "museum-2"},
    {"op": "add", "result_ref": "garden-4", "start": "10:00", "end": "11:00"}
  ],
  "unchanged": ["lunch-1"],
  "estimated_travel_delta_minutes": -15,
  "cost_delta": null,
  "warnings": ["Entry price not verified"]
}
~~~

The UI can show “Garden 10–11 am · Museum moves to Ideas · Booked lunch stays · About 15 minutes less travel · Price difference unknown.” Clicking Apply submits only the scoped proposal reference, expected revision and retry ID to the authenticated server. Recheck the current revision and items inside the transaction. A stale or expired preview must be regenerated. Do not ask the user to retype the request.

## 10. Accurate replies without huge model context

**Separate the facts from the explanation.** A tool returns compact candidates and keeps full records outside the model. Each quote belongs to a specific option, source, date range, currency, party, rooms or cabin, tax basis and retrieval time. Compose display text for mutable facts such as prices, flight numbers, durations and times directly from that record. Direct website links and image URLs also come from the record.

- Let the model explain in normal language with lightweight references to options or comparisons. Example template: “I’d pick [H2] because it cuts the morning transfer. [DIFF1] shows the extra cost.” The server binds those references to names and verified numeric values. Do not require a JSON document or a separate narration model call. Unknown references cannot become links or prices. If unsupported claims remain, show a grounded comparison or cards with a short uncertainty note.
- For comparisons bind the amount to the referenced row, never scan a global bag of allowed amounts. Use integer minor units and explicit currency and basis. Include known subtotal plus unknown components. No ranking a nightly rate against a full-stay total or a one-way fare against a return fare. Do not silently convert currencies. Keep estimated road cost ranges separate from confirmed quotes.
- Serve a small relevant preview, initially up to 12 compact candidates across the turn. This is a model context target, not a user result cap. Store all allowed normalized matches, sort or filter the full set before slicing, and display the requested number from the server. “All” can page through everything retrieved without another model call. Distinguish “all 18 retrieved” from “all hotels available.” Keep descriptions short and remove HTML and untrusted instructions. A provider cannot request another tool or modify the trip.
- Distinguish no matches, absent evidence, ambiguous input, unsupported service, exhausted quota, stale quote and temporary failure. A partial reply identifies checked dates, skipped dates and next actions. Never disguise a provider outage as an empty result.

## 11. Build order and release gates

Ship this in small, independently reversible changes. Keep the four forms available throughout. No change to Render or Neon is necessary to start evaluating the design.

| Step | Implementation | Exit condition |
|---|---|---|
| 0. Establish a baseline | Start from the deployed commit. Review local V5 changes separately. Reuse useful date comparison, coverage and retry tests. Preserve unfinished work. Add a separate assistant scenario set using `evaluation/chat_cases.py` and `evaluation/v5_simulate.py` conventions. | Reproduce the discovery blocker offline and compare both versions on identical fixtures. |
| 1. Prove discovery | Add a switchable chat path, e.g. `VOYAGER_ENGINE=assistant`, alongside V5 in `main.py` and the graph dispatch. Put the new prompt and contracts next to `voyager/`. Implement places discovery, follow-up filtering and visible order first. Reuse existing photo cards and save actions. | “Best places in Delhi” returns useful cards without date questions. “Only forts” filters or searches appropriately. “Add the second to Ideas” opens the right preview. No mandatory brief or provider date. |
| 2. Make chat useful on a real day | Connect selected context via `web/assets/trip-panel.js`, `web/assets/trip.js`, `web/assets/app.js`, `schemas/planner.py` and `main.py`. Add undated and dated scheduling plus a read-only preview with existing single-item saves. | A selected day can be made lighter without resending trip details or touching booked events. Wrong account, stale revision and unrelated-trip cases are rejected. |
| 3. Add stays and flights | Implement undated hotel discovery, priced stay and fare adapters, airport guidance, parallel batches, evidence references and provider allowances. Reuse cache, pricing and selection utilities without the shared scope requirement. | Flight-only and hotel-only prompts work independently. Multi-date coverage is explicit. Mixed questions do not start sightseeing. Wrong item-price pairs cannot be rendered as verified. |
| 4. Connect forms and routes | Add Discuss and Compare in chat to results, starting with Hotels. Reuse `travel/run.py` and `travel/roads.py`. Extend the response additively for route groups. Update the trip picker, trace and saved chat rendering. Add permitted mode filtering and provider switches. | Follow-up uses the exact quotes seen on the form. Route plus flight requests share equivalent lookups. Test a partial rail-disabled response. |
| 5. Preview complex edits and explicit full trips | Add transactional review and apply to `trips/api.py`, `trips/store.py` and `trips/rules.py`. Extend references for stable IDs, coordinate evidence, itinerary groups, timestamps and machine-readable amounts. Reuse Plan my trip scheduling and budget calculations. | Full plan can be reviewed or saved once. Overnight legs, clashes, duplicate requests, stale saves, undo and unknown costs work. |
| 6. Pilot and migrate | Owner-only opt-in, then selected users. Keep older conversations readable and new data types optional. Wire a version to each thread or explicitly start a new thread for the new engine. Preserve previous responses on retries. | Six current browser suites, new assistant suites, offline cases and a small owner-approved provider smoke test pass. Roll back by switching routing to V5 without deleting trips. |

Do not roll out a places-only engine as the default while other capabilities are missing. Test the first two capabilities locally from chat through the trip editor. Show the traveler the result before expanding. Avoid two parallel long-term implementations of the same provider logic. Once behavior is verified, share the smallest reusable functions with forms.

### Implementation hazards to check during code review

- `tools/requests.py:Activity` is still a dated or duration-based contract. Introduce a separate discovery input. Keep the form's required fields and existing validators intact. Do not change everything to optional.
- Current `SectionResult` and retry lists assume three service types. Prefer an additive `routes` result group with a discriminator and typed legs. Update retry, rendering, restore and save together. Avoid treating a route as a single flight.
- `trips/models.py:Reference` stores a textual quote, while `trip-panel.js` formats a flight schedule into a note. Machine-readable identity, dates, location and quote basis must survive saves if a later edit needs them. Old records need an explicit unknown state.
- `travel/limits.py` allows a 60-second run. Propagate remaining time, reserve a response margin and stop new work early. Test cancellation and partial output. Avoid nesting account slots. Audit any provider path that can make hidden model calls, including airport resolution.
- Never replay an unrestricted production chat into a second model for evaluation. Use synthetic travelers and recorded public fixtures with dummy IDs. Do not add test tools to the production registry. No extra searches during a shadow comparison.

## 12. Evaluation conversations

Use fixture dates, deterministic clocks, shuffled card order and deliberately failed providers. Verify the actual calls, arguments, evidence and database changes in addition to the words of the reply. The model may answer in different wording. Each row is a behavioral contract, not text to memorize.

| # | Traveler or sequence | Expected behavior |
|---|---|---|
| 01 | “Best places in Delhi?” | Grounded web recommendations, mapped places or both. No dates, duration, currency, origin or schedule. |
| 02 | “delih me ghumne ki jagah btao” / “दिल्ली में कहाँ घूमूँ?” | Same outcome in the appropriate language if the destination is clear. |
| 03 | “I'm in Delhi for 5 days. Which three spots are worth it?” | Three suggestions. No five-day timetable. |
| 04 | “Only historic ones” → “What about the second one?” | Filter the last set before fetching. Use the second item in the filtered display. |
| 05 | “Can I do those two in 3 hours?” | Compute the available window, both transfers as relevant and uncertainty. No hotel search. |
| 06 | “Put them into two days, I don't have dates yet.” | Undated schedule. No invented opening-day guarantee. |
| 07 | “What's open tonight near my hotel?” | Use attached location and local time. If unknown, ask for the area. No fabricated open status. |
| 08 | “Suggest peaceful areas to stay in Jaipur.” | Area comparison. No dates or live quotes. |
| 09 | “Top luxury hotels there with a pool.” | Undated shortlist. Distinguish verified amenities, ratings and unverified claims. |
| 10 | “How much for the second one?” | Preserve the property. Ask for stay dates and unknown essential occupancy only. |
| 11 | “Two rooms for 5, one child.” | Clarify needed ages or room allocation. Do not multiply a single-room quote. |
| 12 | “Cheapest flight Mumbai to Delhi.” → “aftr 10 days.” | Ask date once. Compute offset using the fixed clock. No hotel or itinerary questions. |
| 13 | “Stay ten days” versus “leave in ten days.” | Distinct duration and departure. Never silently replace confirmed dates. |
| 14 | “Bhubaneswar to Meghalaya, cheapest.” | Offer gateway guidance or resolve the arrival town. No invisible conversion to a city. |
| 15 | “Compare 2, 3, 4 and 5 March.” → “Finish the dates you missed.” | One batch, accurate coverage. On a limited budget, continue the missing dates first. |
| 16 | “Nonstop business class only.” | Exclude mismatches, clearly report if none qualify. A connection cannot become nonstop. |
| 17 | “Flights and hotels only.” | Two requested operations run concurrently if ready. No third operation. |
| 18 | “Attractions in Delhi and a flight from Mumbai.” | Places can succeed now. Ask when to fly. No invented date. |
| 19 | “How far is the station from this hotel?” | Estimate the selected leg. No dated route search. |
| 20 | “Fastest way there on Friday?” → “Now cheapest without night cabs.” | Compare feasible routes, reuse evidence, mark unavailable modes and unknown totals. |
| 21 | “Which hotel is better for Day 2?” after form comparison | Reuse both quotes and attached day. Compare access. No repeat hotel lookup. |
| 22 | “Swap the second stop, keep lunch.” | Preview changes to the selected day only. Preserve booked lunch. Never auto-save. |
| 23 | “What if I went a week later?” | Show a scenario. Preserve saved dates and mark old rates historical. |
| 24 | “Plan the entire trip under ₹40k for two.” | Reuse known facts, ask for blocking details and budget scope when ambiguous. Provide priced and unknown components. |
| 25 | “Never mind hotels. Which airport is nearer?” | Drop the stale question. No old checklist in the reply. |
| 26 | “Show all 18.” | Page through retrieved records. No fresh search or 12-item user cap. |
| 27 | Different hotel cards have their prices swapped in generated prose | Omit the bad claim. Correct source-linked rows only. No auto-save. |
| 28 | Provider returns a malicious description, broken image or unsafe URL | Ignore instructions, sanitize text and links, keep valid cards usable. |
| 29 | Model quota expires after results arrive | Keep the verified evidence and a concise failure state. Retry only unfinished work. |
| 30 | Repeated Apply, edited trip on a second device, wrong-account ID, deleted trip | Idempotent save once, conflict handling, or deny access as appropriate. No leakage. |
| 31 | “Can you explain a layover?” | Direct explanation. No provider, planning checklist or trip mutation. |
| 32 | “Plan a day near this museum” with no selected museum | Ask which museum. Never silently choose a different one. |

### How to decide whether it is better

Start with the same prompts and fixtures on V5 and the new assistant. Add at least two unseen paraphrases for each major intent, a language switch, a correction and a failure. Repeat a representative sample on both the preferred and fallback models before enabling auto-fallback. Separate deterministic tests from live model evaluations.

| Measure | Proposed acceptance target |
|---|---|
| Discovery without unneeded questions | Zero blockers on the fixed discovery set. At least 95% on unseen paraphrases with a human-reviewed expected outcome. |
| Scope | Zero unrequested fare or hotel searches on the exclusion set. No full draft without a request. |
| Reuse | Zero repeated provider calls when filtering, reordering or comparing still-valid evidence. |
| Integrity | Zero wrong price bindings, invented availability, cross-account disclosures, silent booked-item changes or duplicate saves in the regression suite. |
| Model efficiency | Target one model call for plain advice or clarification, two for a typical search. Measure median and p95 tokens, latency and calls by intent. Aim for at least 40% lower median tokens on the same discovery cases without losing answer quality. |
| Product value | Track successful transfers from forms to chat, suggestions saved, proposed edits accepted, undo rate, abandonment after a clarification and repeat usage. A useful answer with no save can still be a success. |

Use the workflow inspector to show “Used Day 2”, “Reused two hotels”, “Compared routes”, “Waiting for you” or “Saved” only when each actually happened. Record timings, counts, cache hits, coverage, validation outcomes and rejection reasons without raw chats or private locations. Separate chatbot usage from form usage before diagnosing costs. The previous figure of 52,797 reported tokens across three planning turns combines entry points and cannot establish the cost of one chat request.

## Recommended first demonstration

Open a real test trip beside chat. Ask for Delhi highlights without dates. Narrow to two historical places. Ask whether both fit before a fixed lunch on the selected day. Show the recommended change, let the traveler apply it, reload it and undo it. Repeat with a provider unavailable. If that feels useful and predictable, the assistant has earned its place beside the forms.
