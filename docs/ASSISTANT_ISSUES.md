# Voyager chat redesign · Issue log

**30 December 2026 · Local assistant pilot · [Main plan](../PLAN.md)**

The Odisha test exposed three separate failure points. The supervisor can skip the search, Groq can reject the request before it runs, and a successful search can still return poor recommendations. **The request format and geographic scope are fixed in the local pilot. Consistent tool use and recommendation quality remain open.**

This log covers the current assistant redesign. It does not describe the deployed V5 service. The pilot has not been deployed to Render or tested against the live Neon database.

## What happened in the Odisha chat

| Turn | What the workflow showed | What that means |
|---|---|---|
| “hello i am going to odisha. suggest best tourist places” | One model call, zero travel API calls, zero cache hits and no Places step | The supervisor wrote the list from its own knowledge. No search backed those recommendations. |
| “use tool and answer” | One round, two model calls, zero travel API calls and four failed steps | Groq rejected the initial tool request and the correction. The workflow counted the failed attempts and their enclosing steps. No place search reached Geoapify. |
| Local retest after changes | A live follow-up probe produced a valid `places.discover` job. A separate end-to-end first-turn test returned 20 place options and zero scheduled days. | The search can run without travel dates. This sample does not prove reliable routing or identify the 20 most popular attractions. |

The endpoint and radius bugs below were discovered while testing the search itself. Neither caused the original Groq rejection, which occurred earlier.

## Problems fixed or reduced

### 1. Asking for dates before suggesting places · Fixed in the handler

The old activity planner required a duration before it could schedule visits. That blocked a simple request such as “Best places in Delhi?” The [itinerary handler](../assistant/places.py) separates discovery from scheduling. An unambiguous area is enough to start discovery. A day plan is a separate action.

**Evidence.** The [Delhi comparison](../tests/test_assistant_evidence.py) gives both implementations the same destination. V5 asks for days. The new handler returns a place with no schedule. The model still has to choose discovery.

### 2. Skipping a fresh search · Partially fixed

The supervisor treated sightseeing suggestions as general advice. The [instructions](../assistant/prompt.py) now describe the assistant and what each tool is good for, without step-by-step scripts. Tool choice stays with the model across destinations and languages.

**Remaining gap.** The model skipped the lookup in an intermediate end-to-end test even after it generated a valid call in isolation. We have no measured success rate across phrasings yet.

### 3. Groq rejected a single lookup · Fixed in reproduction

A live reproduction put `tool`, `action` and `area` at the root. The function expected a list under `calls`. This diagnosis comes from the reproduction. The screenshot alone did not reveal the original arguments.

The [function definition](../assistant/prompt.py) now uses the same shape for one or several jobs.

~~~json
{"calls":[{"tool":"places","action":"discover","area":"Odisha"}]}
~~~

The supervisor receives field names and choices from the registered handlers. [Dispatch](../assistant/dispatch.py) validates each job separately in Python, preserving valid jobs in a mixed batch. Errors now name the field and the reason, and null or single values are accepted for list fields. The [retry](../core/supervisor.py) gives one correction with a local hint and keeps raw provider diagnostics out of the conversation. A second rejection can still end the turn, without an error page.

**Evidence.** [Chat tests](../tests/test_assistant.py) cover a rejected follow-up, one successful lookup after correction, private error data, invalid fields and parallel jobs. [Retry tests](../tests/test_travel_tools.py) cover stopping after a failed correction.

### 4. Wrong endpoint and 15 km search radius · Fixed for resolved regions; names now searched in full

The lookup used the geocoding API version for place searches. It also discarded state, county and country boundaries. Without a boundary, Odisha became a point with a 15 km circle.

[Discovery](../assistant/discovery.py) now calls Geoapify Places v2 and sends the provider's administrative boundary ID. It applies the same rule to other resolved states, counties and countries. Broad regions skip the city-centered Wikipedia lookup. [Places](../assistant/places.py) asks for a town if a region lacks a boundary or the traveler needs local ratings or opening hours. Since 29 December a place name is searched in full worldwide, using Geoapify's own scores, so Bali is not a town in Turkey. An ambiguous name asks.

**Limits.** A local search near a selected stop still uses 2.5 km. A nonregional location without a usable boundary can still use the 15 km fallback. The regional filter controls where a result may come from. The provider query requests at most 20 listings, so it cannot guarantee even coverage across the region.

**Evidence.** [Geography tests](../tests/test_assistant_places.py) check distant results, state, county and country boundaries, missing boundary handling, city searches and category mismatches.

### 5. Generated prose could disagree with the cards · Partially fixed; replies are no longer replaced

After a successful lookup the model could write its own list. The first fix replaced such prose with a short fixed introduction, which also destroyed good answers. Now the [catalog](../assistant/catalog.py) keeps the model's words. A price reference comes only from its own row. A typed amount that nothing supports is hidden beside a priced card, or kept with a note.

**Remaining gap.** The check covers amounts and references, not every sentence. A name or fact with no support can appear. [Evidence tests](../tests/test_assistant_evidence.py) cover the price cases.

### 6. Workflow overstated failures · Fixed in the UI

[Live workflow](../web/assets/workflow.js) now excludes failed parent steps when their child requests already account for the failure. It also reads the assistant's partial and needs-input outcomes. The [browser test](../tests/assistant_browser.cjs) verifies that four nested failed steps represent two failed attempts and checks the partial status.

### 7. Local testing required sign-in · Local workaround

The [local launcher](../scripts/run_local.py) supports `--guest` with a temporary non-admin account. [Guest tests](../tests/test_local_guest.py) check local access, account checks and reset on restart. All browsers using the same guest process share that workspace. Use separate signed-in accounts for isolation tests. Hosted sign-in stays enabled.

### 8. A failed Places lookup produced an unverified list · Changed: noted, not replaced

The later Odisha follow-up ran on the older guest server on port 8037. The Timeline showed one rejected model request, a successful correction, a completed Geoapify request, then a failed `places.discover` with zero options. The third model call wrote an attraction list anyway. The two failures in this trace were distinct.

The configured SerpApi account had no monthly searches left when checked. Its quota check can stop a detailed search before an API request appears in the workflow. This fits the trace, but the older trace did not record which detail was requested or the exact exception. One successful geocoding request alone does not establish that any attractions were found.

The [provider](../providers/provider.py) now reports a skipped search and the quota reason in the Timeline. [Places](../assistant/places.py) explains the limit, distinguishes previous results from new checks and preserves explicit requirements for ratings and hours. The [chat engine](../assistant/engine.py) once replaced the list with the search message. Now it keeps the reply and, when every lookup failed or was empty, adds that the reply is not checked against a source. A successful second lookup still supplies cards. Direct replies without a tool still need evaluation.

**Verification.** A fresh live request used `places.discover` without rating evidence and returned 20 cards and no scheduled days while SerpApi was exhausted. Offline tests cover the quota event, unavailable ratings and hours, stale results, empty responses and successful recovery. This test verified retrieval, not the quality of the ranking.

### 9. Important sights missing from the map sample · Partially fixed; more famous places get cards

The earlier Odisha map sample included local parks and markets while missing well-known landmarks. The supervisor now selects recommendations from public sources. [Automatic enrichment](../assistant/enrichment.py) checks each name against its source and asks Geoapify for the name and area together. When several entries share the name it takes the best-known or only sight. If the map has none, a Wikipedia article of exactly that name whose opening names the area also counts. The name may come from another source of the same turn than the one cited. The traveler can save matched cards without asking for a schedule.

**Observed in the earlier map pilot.** A direct Odisha lookup returned 23 places, including Konark Sun Temple, Hirakud Dam and Chilika Lake. A separate chat request showed three places, with three sites mentioning Konark Sun Temple. The other two results had map evidence only. The account and the results can change between runs.

**Limitations.** The old capitalization rule is retired. Plain citations stay text. Alternate spellings, unsupported names, ambiguous matches and provider outages can still prevent cards, for example Agonda Beach with the area South Goa. Map verification adds latency and provider requests. Search ranking cannot prove popularity or preference fit.

**Offline coverage.** [Web tests](../tests/test_assistant_web.py) exercise ambiguous matches, deduplication, personal interests, link filtering, quota limits, provider failure and result reuse. The [browser test](../tests/assistant_browser.cjs) checks card-level attribution.

### 10. Fixed sightseeing query limited public research · Changed locally

The old Places handler inserted a location and topic into a fixed query. That made it difficult to research surrounding areas or refine results. The supervisor now controls [web search](ASSISTANT_WORKFLOWS.md#14-web-research) directly. A map request by itself spends no Tavily credits. Search excerpts and read IDs last one turn. Source links remain on the response.

**Observed locally.** The question “Can you suggest some places near Puri?” led to three different queries, five linked sources and two model calls. The assistant made no schedule. The subsequent budget prompt tells the model how many requests are available up front. Automated fixtures test refinement, page reading, rate limits, unverified IDs and URL handling. Source selection and factual interpretation still depend on the model. A valid link cannot establish that a claim is correct. Map verification is optional and only applies to cards. Keep private details out of public search queries. The input checks catch several common sensitive formats but cannot recognize all personal information.

### 11. Blank flight follow-up marked complete · Recovery added locally

The screenshot for “is there any glight to bhubaneshwar 4 days later” showed one supervisor call, zero provider attempts and one failure. The old code treated every non-string content value as empty. It also treated the empty-response fallback as a successful answer. The original model payload was unavailable, so we cannot distinguish a blank response from an unrecognized text block. A separate replay attempted web research for an incomplete flight request.

**Changes.** Read visible text blocks, keep other content private, and retry an empty decision once per assistant turn with the same conversation and completed tool reports. Skip this retry on explicit refusals or content filters. Preserve cards or source links when summarization fails, and use an available tool clarification when possible. A failed model response with no usable result is marked Failed. The prompt directs availability questions to the relevant travel handler and asks for missing essentials first.

**Verification.** The configured model asked for a departure city or airport in a fresh chat and after a synthetic sightseeing discussion. Neither replay requested a travel provider after the change. Offline tests forced blank responses, confirmed no repeated place lookup and checked that model attempts and token totals include the retry. The browser test checked the Failed label. A later valid reply can still include unnecessary context. The retry adds one model request only when a blank response qualifies and cannot guarantee the provider will return an answer.

### 12. Discovery and itinerary handoff · Changed again locally

**What failed.** A Delhi test produced citations without cards. The model used bold and bare selections. A search constrained to a city boundary also missed landmarks. In another run the model asked for hours and ratings together, supplied a discovery category on a schedule and later described an omitted stop as scheduled.

**Changes.** The app accepts common formatting variations of the same name, area and source fields. It verifies names in the turn's sources, requires a matching name and location, and rejects unsupported geographic qualifiers. Prior cards need no new search. A combined request for hours and rating maps to listing details. Scheduling no longer discards selected points because their map records lack a category. When a timetable drops candidates, a note names them and the model's reply stays. The old fixed cap of visits per pace is gone: the schedule fits every chosen stop there is time for.

**Local verification.** A live recommendation test returned three cited names, two mapped cards with photos and no schedule. A two-day request returned one verified visit and one free day, matching its cards. Geoapify sometimes returned both the attraction and an identically named neighborhood for Red Fort. The first fix handled only that case. The matcher now uses the best-known or only sight among namesakes, as in issue 9.

A replay with fixed web selections and live map and photo requests returned all three cards. Scheduling two of them put Red Fort and Qutub Minar on separate days. This isolates the matching fix from model variability. Offline tests cover reference reuse, fresh scheduling, duplicates, uncertain locations, unsupported sources, opening hours, ordering and optional photo failure. The browser fixture checks the photo, credit, guide, Add to trip and edit review.

**Open risks.** The model can still return ordinary citations, spend its time or web requests on research, or choose weak sources. Map records often lack weekly hours. Mixed requests still rely on the model to explain results correctly. Include these cases in the reliability audit.

## What still needs work

| Priority | Open issue | How to decide it is resolved |
|---|---|---|
| 1 | Fresh recommendations can skip search. Prior results can also make zero API calls legitimate. The current prompt was tested live mainly on NVIDIA. On the main Groq model only two chats ran before its daily limit, and their fixes were rechecked on NVIDIA only. | Run the [32 evaluation scenarios](../evaluation/assistant_cases.py) and two alternate phrasings each on both configured models. Review tool steps, reused evidence and answers together. Target zero blockers on known discovery cases and at least 95% success on unseen phrasings. |
| 2 | A statewide sample can favor local parks and markets over major sights. Some places get no card when neither the map nor Wikipedia has that exact name. Ratings, hours and photos may be missing. | Compare several regions against human-reviewed shortlists. Measure coverage, relevance to interests and geographic variety. Require evidence before claiming popularity, opening hours or matching a photo to a property. |
| 3 | Prose can introduce unsupported facts even when one reference is valid. | Test mixed places, stays, flights and routes with deliberately mismatched names, dates and prices. Compare each claim with its actual result. |
| 4 | Groq's free tier allows about 100 requests a day, roughly 50 messages for all users together. SerpApi has no searches left until 3 January 2027, so live flights and hotel prices were not tested. Provider failures can still interrupt a turn. | Measure calls, tokens, latency, failures and partial results by intent. Test flights and hotel prices live once searches return. |
| 5 | NVIDIA's terms for real users need checking, and Render needs `NVIDIA_API_KEY`. Traces still name Groq when NVIDIA answered. | Check the terms before a public launch, set the key and record the model that answered. |
| 6 | Ideas, notes and checklists are not visible to the chat, by privacy design. It cannot use a saved idea unless it came from this chat. Manual trip edits end the shared day. | Keep unless the developer changes the privacy rule. Share the day again after a manual edit. |
| 7 | Live rail is disabled by default. Multi-room and some infant quotes require direct confirmation. A draft subtotal can omit unpriced costs. | Verify provider permissions and pricing coverage before showing availability or a complete trip total. Keep unknown costs visible. |
| 8 | Older V5 conversations do not automatically transfer planning context. Concurrent edits can invalidate a preview. | Start a new chat when changing engines. Request a fresh preview after a conflicting edit. Automatic migration, conflict merging and general cost differences for edits remain unimplemented. |
| 9 | Production readiness has not been established. | Test PostgreSQL migration, simultaneous accounts, deletion, edit rollback and switching back to V5 in disposable staging. Review provider and photo usage permissions before widening access. |

## Verification record

A focused local run on 29 December passed **206 Python tests** across the assistant, agent, chat, model provider, prompts, guest access, travel tools, planner and search quotas. The browser test checked partial results, failed status and links using fixtures. The full evaluation set has no live pass rate yet.

Live runs of one [runner](../evaluation/assistant_run.py) on Groq, with simulated travel data:

| Run | Result |
|---|---|
| 29 December, original code | 22 messages, 96,933 tokens, 7 rejected tool requests, 5 replies that failed the traveler, 9 partial and 1 error status. Saved in `output/assistant_baseline_20261229.jsonl`. |
| 30 December, after the loop, reply, status, error and place fixes | 27 messages in 25 finished conversations, 126,499 tokens, 54 requests, 0 rejected requests, 0 model failures, 25 complete and 2 partial. It stopped at Groq's limit of 100 requests a day. Saved in `output/assistant_after_20261230.jsonl`. |

| 30 December, after the prompt and `edit_trip` change, real web and map search | Two chats finished: 6 messages, 17 requests, all 6 replies complete. The visa message was partial and 4 flight and Hinglish messages failed, all from the daily limit with the backup models turned off. |

That last run showed five faults, now fixed with general changes and rechecked on NVIDIA:

- An earlier result written as `Name | Area | r1.2` was refused, which cost extra searches. It now works in edits, schedules and replies, also mixed with web results.
- A second name in brackets, such as "Hawa Mahal (Palace of Winds)", hid the card.
- Raw text such as `Jantar Mantar | Jaipur` could appear in a reply.
- Swapping a stop in a drafted plan could end by asking for dates.
- A place named in an earlier reply needed a new search before it could be added.

Still seen: the Groq model once wrote "Added to your Ideas list" before Apply was pressed, and marked activities such as "Lunch at a rooftop café" as places. The prompt now asks it to keep such words outside the marker, which has not been rechecked on Groq.

**Plan changes, 30 December.** A drafted plan is now changed stop by stop (`plan`, `replace_ref`, `remove`, `day`), and the code keeps the rest. Earlier the model saw only the first four stops of a plan in the next message and rebuilt it from memory. `for_trip` turns a schedule into a change the traveler can apply. Results are in Step 12 of [PLAN.md](../PLAN.md). Still open: names spelled differently from the map ("Bagore ki Haveli", "Saheliyon Ki Bari") get no match, and a turn that runs out of time loses a trip change that was already prepared.

NVIDIA live chats had 5 timeouts in 116 requests while several chats ran in parallel.

For future entries, record the user-visible symptom, the trace evidence, the reproduced cause, what changed, the test that proves it and any remaining limitation. Use synthetic examples and omit credentials, private chats and account identifiers.
