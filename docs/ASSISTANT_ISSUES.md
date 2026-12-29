# Voyager chat redesign · Issue log

**29 December 2026 · Local assistant pilot · [Main plan](../PLAN.md)**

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

The old activity planner required a duration before it could schedule visits. That blocked a simple request such as “Best places in Delhi?” The new [Places handler](../assistant/places.py) separates discovery from scheduling. An unambiguous area is enough to start discovery. A day plan is a separate action.

**Evidence.** The [Delhi comparison](../tests/test_assistant_evidence.py) gives both implementations the same destination. V5 asks for days. The new handler returns a place with no schedule. The model still has to choose discovery.

### 2. Skipping a fresh search · Partially fixed

The supervisor treated sightseeing suggestions as general advice. The [instructions](../assistant/prompt.py) now explain that recommendations need result cards from a lookup or relevant existing results. A general explanation can still be answered directly. This keeps tool choice with the supervisor across destinations and languages.

**Remaining gap.** The model skipped the lookup in an intermediate end-to-end test even after it generated a valid call in isolation. The revised instructions passed the next live example. We have no measured success rate across phrasings yet.

### 3. Groq rejected a single lookup · Fixed in reproduction

A live reproduction put `tool`, `action` and `area` at the root. The function expected a list under `calls`. This diagnosis comes from the reproduction. The screenshot alone did not reveal the original arguments.

The [function definition](../assistant/prompt.py) now uses the same shape for one or several jobs.

~~~json
{"calls":[{"tool":"places","action":"discover","area":"Odisha"}]}
~~~

The supervisor receives field names and choices from the registered handlers. [Dispatch](../assistant/dispatch.py) validates each job separately in Python, preserving valid jobs in a mixed batch. The [retry](../core/supervisor.py) gives one correction with a local example and keeps raw provider diagnostics out of the conversation. A second rejection can still end the turn.

**Evidence.** [Chat tests](../tests/test_assistant.py) cover a rejected follow-up, one successful lookup after correction, private error data, invalid fields and parallel jobs. [Retry tests](../tests/test_travel_tools.py) cover stopping after a failed correction.

### 4. Wrong endpoint and 15 km search radius · Fixed for resolved regions

The lookup used the geocoding API version for place searches. It also discarded state, county and country boundaries. Without a boundary, Odisha became a point with a 15 km circle.

[Discovery](../assistant/discovery.py) now calls Geoapify Places v2 and sends the provider's administrative boundary ID. It applies the same rule to other resolved states, counties and countries. Broad regions skip the city-centered Wikipedia lookup. [Places](../assistant/places.py) asks for a town if a recognized region lacks a boundary or the traveler needs local ratings or opening hours.

**Limits.** A local search near a selected stop still uses 2.5 km. A nonregional location without a usable boundary can still use the 15 km fallback. The regional filter controls where a result may come from. The provider query requests at most 20 listings, so it cannot guarantee even coverage across the region.

**Evidence.** [Geography tests](../tests/test_assistant_places.py) check distant results, state, county and country boundaries, missing boundary handling, city searches and category mismatches.

### 5. Generated prose could disagree with the cards · Partially fixed

After a successful lookup the model could write its own list. For a successful standalone place search, [the chat engine](../assistant/engine.py) and [catalog](../assistant/catalog.py) now keep the cards and replace prose that lacks a current result reference with a short introduction. Price references must match the item they describe.

**Remaining gap.** One valid reference cannot verify every sentence. Mixed requests and replies that bypass the tool entirely do not receive this place-only check. A [scripted regression](../tests/test_assistant.py) covers an invented list with no references.

### 6. Workflow overstated failures · Fixed in the UI

[Live workflow](../web/assets/workflow.js) now excludes failed parent steps when their child requests already account for the failure. It also reads the assistant's partial and needs-input outcomes. The [browser test](../tests/assistant_browser.cjs) verifies that four nested failed steps represent two failed attempts and checks the partial status.

### 7. Local testing required sign-in · Local workaround

The [local launcher](../scripts/run_local.py) supports `--guest` with a temporary non-admin account. [Guest tests](../tests/test_local_guest.py) check local access, account checks and reset on restart. All browsers using the same guest process share that workspace. Use separate signed-in accounts for isolation tests. Hosted sign-in stays enabled.

### 8. A failed Places lookup produced an unverified list · Fixed for standalone failures

The later Odisha follow-up ran on the older guest server on port 8037. The Timeline showed one rejected model request, a successful correction, a completed Geoapify request, then a failed `places.discover` with zero options. The third model call wrote an attraction list anyway. The two failures in this trace were distinct.

The configured SerpApi account had no monthly searches left when checked. Its quota check can stop a detailed search before an API request appears in the workflow. This fits the trace, but the older trace did not record which detail was requested or the exact exception. One successful geocoding request alone does not establish that any attractions were found.

The [provider](../providers/provider.py) now reports a skipped search and the quota reason in the Timeline. [Places](../assistant/places.py) explains the limit, distinguishes previous results from new checks and preserves explicit requirements for ratings and hours. The [chat engine](../assistant/engine.py) replaces unsupported lists with the actual search message when standalone place results are all empty or failed. A successful second lookup still supplies cards. Mixed requests and direct replies without a tool still need evaluation.

**Verification.** A fresh live request used `places.discover` without rating evidence and returned 20 cards and no scheduled days while SerpApi was exhausted. Offline tests cover the quota event, unavailable ratings and hours, stale results, empty responses and successful recovery. This test verified retrieval, not the quality of the ranking.

### 9. Important sights missing from the map sample · Partially fixed

The earlier Odisha map sample included local parks and markets while missing well-known landmarks. The supervisor now selects recommendations from public sources. [Automatic enrichment](../assistant/enrichment.py) checks each name against its source and asks Geoapify for the name and area together. The traveler can save matched cards without asking for a schedule.

**Observed in the earlier map pilot.** A direct Odisha lookup returned 23 places, including Konark Sun Temple, Hirakud Dam and Chilika Lake. A separate chat request showed three places, with three sites mentioning Konark Sun Temple. The other two results had map evidence only. The account and the results can change between runs.

**Limitations.** The old capitalization rule is retired. Plain citations stay text. Alternate spellings, unsupported names, ambiguous matches and provider outages can still prevent cards. Map verification adds latency and provider requests. Search ranking cannot prove popularity or preference fit.

**Offline coverage.** [Web tests](../tests/test_assistant_web.py) exercise ambiguous matches, deduplication, personal interests, link filtering, quota limits, provider failure and result reuse. The [browser test](../tests/assistant_browser.cjs) checks card-level attribution.

### 10. Fixed sightseeing query limited public research · Changed locally

The old Places handler inserted a location and topic into a fixed query. That made it difficult to research surrounding areas or refine results. The supervisor now controls [web search](ASSISTANT_WORKFLOWS.md#14-web-research) directly. A map request by itself spends no Tavily credits. Search excerpts and read IDs last one turn. Source links remain on the response.

**Observed locally.** The question “Can you suggest some places near Puri?” led to three different queries, five linked sources and two model calls. The assistant made no schedule. The subsequent budget prompt tells the model how many requests are available up front. Automated fixtures test refinement, page reading, rate limits, unverified IDs and URL handling. Source selection and factual interpretation still depend on the model. A valid link cannot establish that a claim is correct. Map verification is optional and only applies to cards. Keep private details out of public search queries. The input checks catch several common sensitive formats but cannot recognize all personal information.

### 11. Blank flight follow-up marked complete · Recovery added locally

The screenshot for “is there any glight to bhubaneshwar 4 days later” showed one supervisor call, zero provider attempts and one failure. The old code treated every non-string content value as empty. It also treated the empty-response fallback as a successful answer. The original model payload was unavailable, so we cannot distinguish a blank response from an unrecognized text block. A separate replay attempted web research for an incomplete flight request.

**Changes.** Read visible text blocks, keep other content private, and retry an empty decision once per assistant turn with the same conversation and completed tool reports. Skip this retry on explicit refusals or content filters. Preserve cards or source links when summarization fails, and use an available tool clarification when possible. A failed model response with no usable result is marked Failed. The prompt directs availability questions to the relevant travel handler and asks for missing essentials first.

**Verification.** The configured model asked for a departure city or airport in a fresh chat and after a synthetic sightseeing discussion. Neither replay requested a travel provider after the change. Offline tests forced blank responses, confirmed no repeated place lookup and checked that model attempts and token totals include the retry. The browser test checked the Failed label. A later valid reply can still include unnecessary context. The retry adds one model request only when a blank response qualifies and cannot guarantee the provider will return an answer.

### 12. Discovery and itinerary handoff · Changed locally

**What failed.** A Delhi test produced citations without cards. The model used bold and bare selections. A search constrained to a city boundary also missed landmarks. In another run the model asked for hours and ratings together, supplied a discovery category on a schedule and later described an omitted stop as scheduled.

**Changes.** The app accepts common formatting variations of the same name, area and source fields. It verifies names in the cited evidence, requires a unique matching name and location, and rejects unsupported geographic qualifiers. Prior cards need no new search. A combined request for hours and rating maps to listing details. Scheduling no longer discards selected points because their map records lack a category. When a standalone timetable drops candidates, its summary comes from the actual visits.

**Local verification.** A live recommendation test returned three cited names, two mapped cards with photos and no schedule. A two-day request returned one verified visit and one free day, matching its cards. Geoapify sometimes returned both the attraction and an identically named neighborhood for Red Fort. The matcher now accepts one tourist attraction when all other exact matches are neighborhood labels within 100 metres. Two matching attractions still count as ambiguous.

A replay with fixed web selections and live map and photo requests returned all three cards. Scheduling two of them put Red Fort and Qutub Minar on separate days. This isolates the matching fix from model variability. Offline tests cover reference reuse, fresh scheduling, duplicates, uncertain locations, unsupported sources, opening hours, ordering and optional photo failure. The browser fixture checks the photo, credit, guide, Add to trip and edit review.

**Open risks.** The model can still return ordinary citations, spend the available rounds on research or choose weak sources. Map records often lack weekly hours. Mixed requests still rely on the model to explain results correctly. Include these cases in the reliability audit.

## What still needs work

| Priority | Open issue | How to decide it is resolved |
|---|---|---|
| 1 | Fresh recommendations can skip search. Prior results can also make zero API calls legitimate. | Run the [32 evaluation scenarios](../evaluation/assistant_cases.py) and two alternate phrasings each on both configured models. Review tool steps, reused evidence and answers together. Target zero blockers on known discovery cases and at least 95% success on unseen phrasings. |
| 2 | A statewide sample can favor local parks and markets over major sights. Ratings, hours and photos may be missing. | Compare several regions against human-reviewed shortlists. Measure coverage, relevance to interests and geographic variety. Require evidence before claiming popularity, opening hours or matching a photo to a property. |
| 3 | Prose can introduce unsupported facts even when one reference is valid. | Test mixed places, stays, flights and routes with deliberately mismatched names, dates and prices. Compare each claim with its actual result. |
| 4 | Groq connectivity, quota limits and provider failures can still interrupt a turn. | Measure calls, tokens, latency, failures and partial results by intent. Verify that a retry does not repeat completed searches. The format fix does not increase provider quotas. |
| 5 | Live rail is disabled by default. Multi-room and some infant quotes require direct confirmation. A draft subtotal can omit unpriced costs. | Verify provider permissions and pricing coverage before showing availability or a complete trip total. Keep unknown costs visible. |
| 6 | Older V5 conversations do not automatically transfer planning context. Concurrent edits can invalidate a preview. | Start a new chat when changing engines. Request a fresh preview after a conflicting edit. Automatic migration, conflict merging and general cost differences for edits remain unimplemented. |
| 7 | Production readiness has not been established. | Test PostgreSQL migration, simultaneous accounts, deletion, edit rollback and switching back to V5 in disposable staging. Review provider and photo usage permissions before widening access. |

## Verification record

The latest focused local run passed **206 Python tests** across the assistant, agent, chat, model provider, prompts, guest access, travel tools, planner and search quotas. The browser test checked partial results, failed status and links using fixtures. The live model replays were separate. The full evaluation set has no live pass rate yet.

For future entries, record the user-visible symptom, the trace evidence, the reproduced cause, what changed, the test that proves it and any remaining limitation. Use synthetic examples and omit credentials, private chats and account identifiers.
