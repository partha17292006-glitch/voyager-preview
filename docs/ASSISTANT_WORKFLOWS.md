# Voyager · Chat workflows

**Local assistant pilot · 29 December 2026**

[Main plan](../PLAN.md) · [Issue log](ASSISTANT_ISSUES.md) · [Evaluation conversations](../evaluation/assistant_cases.py)

**One supervisor makes the decisions.** Its native tools are `assist` for four travel handlers and [web_search](#14-web-research) for public research when configured. The model can answer directly, use either tool, or combine them.

These diagrams follow the implemented `VOYAGER_ENGINE=assistant` path. Open this file in a Mermaid-enabled Markdown preview or on GitHub. The diagrams describe Voyager's Python code and can be read like n8n workflows. They are not importable n8n automations.

| Follow a question | Open the workflow |
|---|---|
| Who decides what to run? | [01 Overview](#01-overview) · [02 Supervisor](#02-supervisor) · [03 Parallel execution](#03-parallel-execution) |
| “Where should I go?” | [14 Web research](#14-web-research) · [04 Place enrichment](#04-place-enrichment) · [05 Itinerary](#05-itinerary) |
| “Which tools call Tavily?” | [15 Tavily connections](#15-tavily-connections) |
| “Where should I stay?” | [06 Stays](#06-stays) |
| “Which day is cheapest?” | [07 Flights](#07-flights) |
| “How do I get there?” | [08 Routes](#08-routes) |
| “Make the whole trip fit my budget.” | [09 Full draft](#09-full-draft) |
| “Use these results and change my trip.” | [10 Shared context](#10-shared-context) · [11 Apply and undo](#11-apply-and-undo) |
| “Why did my search fail?” | [12 Failures and retries](#12-failures-and-retries) · [13 Odisha trace](#13-odisha-trace) |

**Reading the diagrams.** Rounded nodes mark inputs or outputs. Diamonds select a path. Purple nodes use the model, blue nodes access providers, and cylinders hold data. Follow the labels on the arrows. Multiple branches run together only where a diagram explicitly says **parallel**.

## 01 Overview

> “Find me flights and hotels for Delhi. I’ll choose the sightseeing myself.”

Only the requested branches run. An attached trip or a previous search can provide missing context. No chat tool books or purchases anything.

```mermaid
flowchart TD
    User(["Traveler sends a message"]):::io --> In["Chat API · check account and turn"]
    In --> Context["Load dialogue and permitted context"]
    Context --> AI["Supervisor · interpret this turn"]:::ai
    AI --> Choice{"What is needed?"}
    Choice -->|Advice or question| Reply["Prepare reply"]
    Choice -->|Public research| Search[["web_search · parallel queries or page reads"]]
    Search -->|Web only| Back
    Search -->|Same round also has travel jobs| Batch
    Choice -->|Work| Batch["assist · validate the batch"]
    Batch --> Run["Parallel · selected jobs only"]
    Run --> P[["Itinerary"]]
    Run --> H[["Stays"]]
    Run --> F[["Flights"]]
    Run --> R[["Routes"]]
    P & H & F & R --> Merge["Merge requested results in order"]
    Merge --> Store[("Conversation results")]:::db
    Store --> Back["Same supervisor · read tool results"]:::ai
    Back -->|Another lookup allowed| Choice
    Back -->|Selected names| Enrich["Verify and enrich places"]
    Enrich --> Reply
    Back -->|Answer| Reply
    Batch -->|Edits only| Preview["Collect proposed changes"]
    Preview --> Back
    Reply --> UI(["Chat · cards · optional edit preview"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef ai fill:#EEE7FE,stroke:#7552B7,color:#392067
    classDef db fill:#E9EDF3,stroke:#526681,color:#24334B
```

The arrows into **Merge** represent possible sources. A flights-and-hotels request waits for those two jobs only. Changes to a saved trip happen later in [Apply and undo](#11-apply-and-undo).

**Code** · [App and engine selection](../main.py) · [Turn loop](../assistant/engine.py) · [Tool registry](../assistant/dispatch.py)

## 02 Supervisor

> “Which of those hotels is closest to the station?”

The model gets the latest message, local date and time zone, recent dialogue, and available result references. It can answer from existing evidence, ask which station, or request a route estimate using the selected hotel. An earlier assistant sentence alone is weak evidence for a price or distance.

```mermaid
flowchart TD
    Start(["New turn"]):::io --> Load["Build messages and attach context"]
    Load --> Think["Supervisor · tools enabled"]:::ai
    Think --> Decision{"Model output?"}
    Decision -->|Text| Text["Direct answer or clarification"]
    Decision -->|Tool calls| Web{"Any web_search calls?"}
    Web -->|Yes| Research["Process web calls and share search hits for this turn"]
    Research --> Travel{"Any assist calls?"}
    Web -->|No| Travel
    Travel -->|Yes| Run[["Validate and run assist batches"]]
    Travel -->|No| Results
    Run --> Results["Append ToolMessage for each call ID"]
    Results --> More{"Two tool rounds used?"}
    More -->|No| Think
    More -->|Yes| Final["Supervisor · tools disabled"]:::ai
    Final --> Text
    Text --> Check["Resolve references and check prices"]
    Check --> Render["Attach sections, routes and edit preview"]
    Render --> Memory[("Save compact chat context")]:::db
    Memory --> Done(["Return response and completion status"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef ai fill:#EEE7FE,stroke:#7552B7,color:#392067
    classDef db fill:#E9EDF3,stroke:#526681,color:#24334B
```

| Boundary | What passes through |
|---|---|
| App → model | Instructions derived from the registered jobs, at most six saved dialogue messages, today's date, latest user text and optional context. Ordinarily the last three result sets are previewed. A form handoff supplies its own set. |
| Model → Python | `web_search` takes `queries` or `read` arrays. The separate `assist` tool accepts a `calls` array with optional `draft`, `currency`, `budget` and `edits`. |
| Python → model | A compact tool report with status, references, available facts, options, days and caveats. Large reports lose detail before entering the prompt. |
| Python → UI | Full displayed result sections, route alternatives, notes, links, draft subtotal and any reviewable proposal. |
| Next turn | Up to eight result sets remain in the conversation catalog. The app retains short dialogue excerpts and can remember an unapplied preview for the same revision. |

**Call count.** A plain answer often takes one model call. A search followed by an explanation usually takes two. A dependent second lookup can take three. A rejected request or rate-limit retry can add attempts within one round.

**Code** · [Prompt and function schema](../assistant/prompt.py) · [Supervisor loop](../assistant/engine.py) · [Result catalog](../assistant/catalog.py) · [Model invocation](../core/supervisor.py)

## 03 Parallel execution

> “Compare Mumbai to Delhi flights on 12 and 13 January 2027, and show hotels for 13–16 January. Two adults.”

A possible model request follows. The hotel dates are explicit in this example. Changing the flight date does not silently change the hotel dates.

```json
{
  "calls": [
    {
      "tool": "flights", "action": "quote",
      "origin": "Mumbai", "destination": "Delhi",
      "outbound": ["2027-01-12", "2027-01-13"], "adults": 2
    },
    {
      "tool": "stays", "action": "quote",
      "destination": "Delhi", "check_in": "2027-01-13",
      "check_out": "2027-01-16", "adults": 2
    }
  ]
}
```

```mermaid
flowchart TD
    Input(["One assist call"]):::io --> Outer{"Valid batch?"}
    Outer -->|No| Reject(["Report invalid batch"]):::warn
    Outer -->|Yes| Each["For each job · validate fields and references"]
    Each --> Valid{"Job valid?"}
    Valid -->|No| Issue["Keep error for this job"]:::warn
    Valid -->|Yes| Key["Match job, source, day and attachment"]
    Key --> Hit{"Can reuse?"}
    Hit -->|Yes| Reuse[("Read result or share pending work")]:::db
    Hit -->|No| Parallel["Parallel · submit independent jobs"]
    Parallel --> A[["Flights · compare both dates"]]
    Parallel --> B[["Stays · price three nights"]]
    A & B --> Normalize["Collect successes and failures"]
    Normalize --> Catalog[("Order options and assign result IDs")]:::db
    Reuse & Catalog & Issue --> Join["Restore original request order"]
    Join --> Draft{"Draft requested?"}
    Draft -->|Yes| Compose[["Check compatibility and subtotal"]]
    Draft -->|No| Report["Build compact report"]
    Compose --> Report
    Report --> Out(["ToolMessage to supervisor"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef db fill:#E9EDF3,stroke:#526681,color:#24334B
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

| Execution rule | Implemented behavior |
|---|---|
| Web research | Queries and reads in one `web_search` call can run concurrently on up to three workers. Separate calls run in order. Research finishes before travel jobs in the same round. |
| Travel batch | At most six jobs and up to four worker threads. Separate `assist` calls from the same model response are processed in sequence. |
| Per turn | Two tool-enabled rounds shared by both functions. The travel dispatcher accepts up to eight jobs and shares 12 option previews. Web research has its own allowance of three requests by default. |
| Reuse | Identical jobs share work. A matching successful result under 15 minutes old can be reused unless a refresh was requested. Explicit `reuse` can refer to older data. Reused sections aged 15 minutes or more are marked historical. |
| Dependencies | A job cannot depend on a result ID that another job in its batch has yet to produce. Get the first report, then use its ID in the next round. |
| Isolation | A malformed outer batch is rejected. Inside a valid batch, one invalid job does not cancel valid siblings. Each worker receives its own copy of the input context. |

**Code** · [Batch validation and workers](../assistant/dispatch.py) · [Shared inputs and results](../assistant/contracts.py) · [Provider request sharing](../providers/provider.py)

## 04 Place enrichment

> “What historical places should I visit in Odisha?”

General discovery belongs to the supervisor. No separate model or discovery job runs after its reply.

```mermaid
flowchart TD
    Ask(["Traveler question"]) --> Web["Supervisor · web_search"]
    Web --> Choose["Supervisor selects places and cites sources"]
    Choose --> Text["Reply with numbered guide links"]
    Choose --> Picks{"Selected places?"}
    Picks -->|No| Text
    Picks -->|Yes| Check["Check names against current source evidence"]
    Check --> Area["Geocode each name with its area · up to three in parallel"]
    Area --> Verify{"Unique geographic match?"}
    Verify -->|No or provider unavailable| Text
    Verify -->|Yes| Media["Optional matched photo and credit"]
    Media --> Store["Store activity references in conversation"]
    Store --> Cards(["Interactive place cards"])
    Cards --> Add{"Traveler chooses Add to trip"}
    Add --> Ideas["Save to Ideas"]
    Add --> Day["Choose itinerary day"]
    Store --> Later["Follow-up scheduling or route request"]
```

A selected recommendation uses `[Name | Area | w1]` inside ordinary prose. The app renders the name and citation. A plain `[w1]` is only a citation. A source ID must belong to the current turn, and the cited text must contain the selected name. The area is the actual location of that stop, which can differ from the traveler's starting city. The app keeps unsupported suggestions as text and never invents coordinates.

The lookup budget covers up to 12 selected places per turn. Repeated identities share work. Verification can use Geoapify. Photo matching uses a title and geographic check against Wikimedia. A missing photo does not remove an otherwise verified card.

**Code** · [Enrichment](../assistant/enrichment.py) · [Map lookups](../assistant/discovery.py) · [Conversation catalog](../assistant/catalog.py) · [Trip panel](../web/assets/trip-panel.js)



## 05 Itinerary

> “Fit the second museum in before my booked lunch. Keep the afternoon free.”

Choose `itinerary` for scheduling. A result reference identifies a verified stop. An attached item such as `s2` identifies the lunch. For a new plan, pass selected places from web evidence in the second round, for example `"places":["Konark Sun Temple | Odisha | w1"]`. The same enrichment step runs before scheduling.

For example, if the morning window starts at 09:00 and lunch is `s2`, this job asks the scheduler to try the second result before noon.

```json
{"calls":[{"tool":"itinerary","action":"schedule","refs":["r1.2"],"before_ref":"s2","start_time":"09:00","end_time":"12:00"}]}
```

```mermaid
flowchart TD
    Start(["schedule or revise"]):::io --> Action{"Replacing a stop?"}
    Action -->|Yes| Target{"Valid replacement?"}
    Target -->|No| Ask(["Ask which stop or candidate"]):::warn
    Target -->|Yes| Dates
    Action -->|No| Dates["Resolve dates and attached anchors"]
    Dates --> Gaps["Find free windows around existing items"]
    Gaps --> Source{"Candidate source?"}
    Source -->|Earlier results| Reuse["Select referenced places"]
    Source -->|Fresh selections| Find[["Verify selected locations"]]
    Source -->|Missing| Ask
    Reuse & Find --> Matrix["Measure transfers or estimate missing legs"]:::api
    Matrix --> Fit["Choose nearby visits that fit the available gaps"]
    Fit --> Fits{"Everything fits?"}
    Fits -->|No| Left["Keep unscheduled candidate"]
    Fits -->|Yes| Visit["Record visit and provisional flags"]
    Left & Visit --> Days["Assemble days and unused options"]
    Days --> Check{"Any omitted stops in a standalone schedule?"}
    Check -->|Yes| Actual["Summarize only actual visits and free days"]
    Check -->|No| Out(["Return schedule or replacement preview"]):::io
    Actual --> Out
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef api fill:#E0EFFF,stroke:#3977AF,color:#133F68
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

**Scheduling rules.** A schedule covers 1–14 days. Dates may be omitted for a draft. A replacement stays on its shared day. The scheduler considers 12 candidates, defaults to a 90-minute visit and 15-minute buffer, and caps relaxed, balanced and packed days at one, two and four visits. It prioritizes stops that cannot fit later, favors shorter feasible transfers and spreads visits across days. This heuristic cannot guarantee a global optimum.

The first search report tells the supervisor when only one tool round remains. For a fresh itinerary, it should spend that round on scheduling. Each visit in the model preview carries its option reference when visible. If a standalone schedule omits a candidate, the app builds the summary from scheduled stops. Verified stops that do not fit remain under **Unscheduled stops**. Unverified names never become saved stops.

**Travel time.** The itinerary matrix uses openrouteservice when configured, with rough estimates for missing legs. Missing hours or uncertain travel makes a visit provisional. Saving a change requires the [review workflow](#11-apply-and-undo).

**Code** · [Schedule dates, gaps and visits](../assistant/places.py) · [Itinerary road matrix](../agents/routes.py) · [Edit proposals](../assistant/edits.py)

## 06 Stays

> “Which neighborhood should I stay in?” → “Show hotels there.” → “What will three nights cost?”

These are three levels of evidence. Neighborhood guidance needs a location. Pricing needs dates and a valid guest count. Only the last step requires a hotel quote.

```mermaid
flowchart TD
    Start(["Stays job"]):::io --> Action{"Action?"}
    Action -->|reuse| Existing["Check saved quote"]
    Existing -->|Compatible| Filter["Filter only supported matches"]
    Existing -->|Changed| Ask(["Ask for details or a fresh search"]):::warn
    Action -->|areas| Areas["Geoapify stays"]:::api
    Areas --> Compare["Compare areas"]
    Compare --> Guidance(["Up to three area suggestions"]):::io
    Action -->|discover| Specific{"More detail?"}
    Specific -->|No| Local["Geoapify · accommodation listings"]:::api
    Specific -->|Yes| Maps["SerpApi · Google Maps"]:::api
    Local & Maps --> Unpriced["Mark price and availability unchecked"]
    Unpriced --> Filter
    Action -->|quote| Ready{"Ready to quote?"}
    Ready -->|No| Ask
    Ready -->|Yes| Rooms{"One room?"}
    Rooms -->|No| Direct(["Verify combined rate directly"]):::warn
    Rooms -->|Yes| Prices["SerpApi · Google Hotels"]:::api
    Prices -->|Offers| Filter
    Prices -->|Failure| Fallback{"Unpriced OK?"}
    Fallback -->|Yes| Local
    Fallback -->|No| Error(["Explain unavailable rate"]):::warn
    Filter --> Out(["Hotel cards and quote basis"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef api fill:#E0EFFF,stroke:#3977AF,color:#133F68
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

- **`areas`** groups retrieved accommodation by neighborhood. If shared stops have coordinates, comparisons use straight-line distances to the nearest retrieved stay. The tool cannot infer quietness from that distance.
- **`discover`** can use a named property, style, resort type, rating, class or facilities to request richer listings. Undated listings omit photos and prices. A five-star hotel and a five-point review are different fields.
- **`quote`** needs `check_in` and either `check_out` or `nights`. A price cap needs `price_basis` of `nightly` or `total`. The comparison uses tax-inclusive whole-stay totals. A nightly cap checks the average over the stay. Multi-room totals and unsupported infant rates require direct checks.
- **Failure** can return unpriced listings only if price, class, facility and minimum-rating constraints allow it. Missing evidence cannot satisfy a hard filter.

**Code** · [Stays](../assistant/stays.py) · [Shared date and party checks](../assistant/quote_basis.py) · [Hotel provider](../providers/serp_hotel.py) · [Quote tests](../tests/test_assistant_quotes.py)

## 07 Flights

> “Compare nonstop economy fares from Mumbai to Delhi for the next four days.”

One possible job uses `"outbound":[1,2,3,4]`. Each number is an offset from the traveler's local today. The same job can instead provide a list of ISO dates.

```mermaid
flowchart TD
    Start(["Flights job"]):::io --> Action{"Action?"}
    Action -->|airports| Advice["Local airport data and candidate distances"]
    Advice --> AOut(["Airport guidance without a fare search"]):::io
    Action -->|reuse| Past["Check earlier route, dates and party"]
    Past -->|Compatible| Filter
    Past -->|Changed| Ask(["Clarify or request a new quote"]):::warn
    Action -->|quote| Airports{"Distinct airports?"}
    Airports -->|No| Ask
    Airports -->|Yes| Valid{"Dates and party OK?"}
    Valid -->|No| Ask
    Valid -->|Yes| Split["Sort and deduplicate departure dates"]
    Split --> Parallel["Parallel · up to four dates at once"]
    Parallel --> Search["SerpApi · Google Flights per date"]:::api
    Search -->|Return requested| ReturnLeg["Check available return combinations"]:::api
    Search -->|One way| Covers["Collect per-date coverage"]
    ReturnLeg --> Covers
    Search -->|Lookup failed| Miss["Record unavailable date"]:::warn
    Miss --> Covers
    Covers --> Filter["Check cabin, stops, local times and party fare"]
    Filter --> Done(["Matching flights and dates actually checked"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef api fill:#E0EFFF,stroke:#3977AF,color:#133F68
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

| Detail | What the flight tool does |
|---|---|
| Missing airport | Uses local airport data and asks when a choice is ambiguous. Advice can offer candidates without choosing one. |
| Missing date | Requests outbound dates. Explicit round trips also require `return_on`. The return cannot precede any requested departure. |
| Passenger assumptions | Uses explicit or shared occupancy. With no party given, a quote can assume one adult. Children need ages. Fares for travelers under two require an airline check. |
| Search size | Up to six outbound entries per job. Return combinations can consume extra provider attempts. A six-date input does not guarantee six completed searches. |
| Price claim | A date with zero eligible matches differs from a date the provider could not check. Compare prices across verified matches and disclose gaps. |

**Tavily boundary.** The assistant uses local airport guidance and SerpApi fares. The [older worker's airport fallback](#15-tavily-connections) is a separate path.

**Code** · [Flights](../assistant/flights.py) · [Fare provider](../providers/serp_flight.py) · [Quote tests](../tests/test_assistant_quotes.py)

## 08 Routes

> “How far is this hotel from the station?” → “Can I get there by train tomorrow with no night cabs?”

The first question can use an estimate. The second needs a dated journey and permitted transport sources. The current chat route planner is scoped to India.

For example, once a hotel search has returned `r1.2`, the next round can ask for a cab estimate from that hotel to a named station. The resolver uses the coordinates from the hotel card when available.

```json
{"calls":[{"tool":"routes","action":"estimate","refs":["r1.2"],"destination":"New Delhi Railway Station","modes":["cab"]}]}
```

```mermaid
flowchart TD
    Start(["Routes job"]):::io --> Action{"Action?"}
    Action -->|reuse| Saved["Check earlier journey or estimate"]
    Saved --> Refilter["Filter supported constraints without a new search"]
    Action -->|estimate| Mode["Select cab or walk"]
    Mode --> End1["Resolve ordered stops"]
    End1 --> Distance{"Distance type?"}
    Distance -->|Cab| Road["Geoapify road matrix or rough estimate"]:::api
    Distance -->|Walk| Line["Straight-line distance only"]
    Road & Line --> Estimate(["Estimated legs with uncertainty"]):::io
    Action -->|journey| Ready{"Journey inputs OK?"}
    Ready -->|No| Ask(["Clarify missing input or endpoint"]):::warn
    Ready -->|Yes| Rail{"Rail only and off?"}
    Rail -->|Yes| IRCTC(["Report unchecked rail and link to IRCTC"]):::warn
    Rail -->|No| End2["Resolve two endpoints in India"]
    End1 & End2 -->|Ambiguous| Ask
    End2 -->|Resolved| Search["Route planner · permitted roads, air and rail"]:::api
    Search --> Join["Combine main legs with transfers"]
    Join --> Check["Apply time, cost and mode constraints"]
    Check --> Out(["Door-to-door options and missing coverage"]):::io
    Refilter --> Prior(["Earlier matching routes or estimates"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef api fill:#E0EFFF,stroke:#3977AF,color:#133F68
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

**Endpoints.** Use names, recognized airport or station codes, shared stops or referenced hotel and activity options. An estimate accepts two to five ordered references. A journey takes a start and end. A whole state may need a town before routing.

**Evidence.** Cab estimates can include minutes. Straight-line walking distance gives no walking ETA. A shared day can supply the journey date. Exclusions apply to access legs too. When live rail is disabled, mixed searches can retain other modes and identify the missing train coverage.

**Code** · [Routes](../assistant/routes.py) · [Door-to-door search](../travel/run.py) · [Road estimates](../travel/roads.py) · [Route tests](../tests/test_assistant_routes.py)

## 09 Full draft

> “Plan the complete trip for two and check it against ₹60,000.”

The supervisor must request the relevant jobs and set `draft: true`. The flag asks Python to combine available results. It does not automatically trigger any missing searches. The model can include `budget: 60000` and `currency: "INR"` on the batch.

```mermaid
flowchart TD
    Start(["Explicit draft request"]):::io --> Collect[("Read displayed results from this turn")]:::db
    Collect --> Candidates["Collect priced fares, stays and schedules"]
    Candidates --> Schedules{"Multiple schedules?"}
    Schedules -->|Yes| Incomplete(["Keep individual results and explain gap"]):::warn
    Schedules -->|No| Pairs["Pair eligible return flights and stays"]
    Pairs --> Match{"Quotes compatible?"}
    Match -->|No| Skip["Discard this pair"]
    Match -->|Yes| Time{"Visits fit flights?"}
    Time -->|No| Skip
    Time -->|Yes| Total["Compute fare plus stay in minor units"]
    Skip & Total --> Any{"Any valid pair?"}
    Any -->|No| Incomplete
    Any -->|Yes| Pick["Choose pair and compare same-currency budget"]
    Pick --> Cost(["Quoted subtotal and unpriced extras"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef db fill:#E9EDF3,stroke:#526681,color:#24334B
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

**What the subtotal means.** The fare must cover the party and include a return. The hotel rate must cover the whole stay. Arrival and return departure must match check-in and checkout. A schedule, if present, must have dates and fit the flight buffers. A compatible flight and hotel can produce a subtotal without a sightseeing schedule.

Without a budget the current code takes the first compatible pair. With a budget it prefers a cheaper compatible pair in the same currency. Meals, admissions, local transport and any excluded hotel taxes remain unpriced. The dedicated planning form has a richer optimizer.

**Code** · [Draft assembly](../assistant/draft.py) · [Budget arithmetic](../agents/budget.py) · [Compatibility tests](../tests/test_assistant_evidence.py)

## 10 Shared context

> “I found these hotels in the form. Compare the second one with my first stop on Day 2.”

The form result and the selected day have separate access checks. The supervisor can use both when they are attached. Merely opening My Trips does not send an entire trip to the model.

```mermaid
flowchart TD
    Form(["Discuss form results"]):::io --> Token["Signed handoff · 15 minutes"]
    Token --> Validate{"Valid handoff?"}
    Validate -->|No| Reopen(["Reopen results and share again"]):::warn
    Validate -->|Yes| Import["Normalize shared results or read saved plan"]
    Import --> Catalog[("Conversation catalog · r1, r2 ...")]:::db
    Trip(["Share a day in My Trips"]):::io --> Owner{"Day access valid?"}
    Owner -->|No| Refresh(["Refresh the trip or reselect the day"]):::warn
    Owner -->|Yes| Visible["Exclude notes and unrelated days"]
    Visible --> Stops["Map visible stops to s1, s2 ..."]
    Catalog --> Join["Include only supplied context"]
    Stops --> Join
    Plain(["Ordinary chat"]):::io --> Join
    Join --> Supervisor["Supervisor · resolve the follow-up"]:::ai
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef ai fill:#EEE7FE,stroke:#7552B7,color:#392067
    classDef db fill:#E9EDF3,stroke:#526681,color:#24334B
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

| Example reference | Meaning |
|---|---|
| `r1` | A saved result set within this conversation. The first result set in a different chat can have the same label. |
| `r1.2` | Second item in the displayed order of that set. Use this for “the second one.” |
| `[r1.2.price]` | Price placeholder in model prose. The app checks that it belongs to the named option. |
| `s1` | First visible stop in the shared day. The server keeps the mapping to its actual trip item. |

An attached day can include up to 30 visible items with times, status and available coordinates. It also carries destination, dates and party details. Private notes and checklists stay out of that day view. Changing away from a previously linked trip clears its assistant context, and so does a manual edit to it. After Apply or Undo in chat the day stays shared, so the next question sees the updated plan.

**Code** · [Form handoff](../assistant/handoff.py) · [Shared day](../assistant/context.py) · [Reference lookup](../assistant/catalog.py) · [Handoff tests](../tests/test_assistant_handoff.py)

## 11 Apply and undo

> “Save the second attraction to Ideas.”

With a day shared and the second attraction identified as `r1.2`, the supervisor can use the following edit-only call. No new travel search is needed.

```json
{
  "calls": [],
  "edits": [{"op": "add_to_ideas", "option": "r1.2"}]
}
```

```mermaid
flowchart TD
    Input(["Explicit edit, revision or full draft"]):::io --> Shared{"Trip day shared?"}
    Shared -->|No| NoWrite(["Show results or ask to share a day"]):::warn
    Shared -->|Yes| Build["Resolve stops and option references"]
    Build --> Trial["Simulate changes on a copy"]
    Trial --> Valid{"Safe to apply?"}
    Valid -->|No| Fix(["Explain the conflict · no trip change"]):::warn
    Valid -->|Yes| Preview["Show changes · 15 minute preview"]
    Preview --> Choice{"Traveler action?"}
    Choice -->|Dismiss| NoWrite
    Choice -->|Apply| Verify["Reload account, proposal and current revision"]
    Verify -->|Stale or expired| Fix
    Verify -->|Valid| Save[("Transaction · save items and undo receipt")]:::db
    Save --> Done(["Updated My Trips"]):::io
    Done -->|Undo requested| Undo{"Undo still valid?"}
    Undo -->|No| Block(["Keep current trip"]):::warn
    Undo -->|Yes| Restore[("Restore previous items atomically")]:::db
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef db fill:#E9EDF3,stroke:#526681,color:#24334B
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

Supported operations are `add`, `add_to_ideas`, `move`, `replace`, `move_to_ideas` and `reorder`. Ideas accepts undated places and hotels. Existing booked or multi-day stops require manual edits. Applying a proposal creates a separate 15-minute undo window. Repeating a request with an existing receipt does not add the same stop twice. A new revision can invalidate an old preview or undo.

**Code** · [Edit and transaction logic](../assistant/edits.py) · [Chat controls](../web/assets/assistant.js) · [Apply, undo and account tests](../tests/test_assistant.py)

## 12 Failures and retries

Use **Live workflow → Timeline** for the order of events. Open **Inspector** on a step to see the available sanitized fields. The graph groups lower-level attempts under their parent.

```mermaid
flowchart TD
    Request(["Supervisor round"]):::io --> Model["Request model response"]:::ai
    Model -->|No visible text or call| Blank{"Eligible for one empty retry?"}
    Blank -->|No| Fail
    Blank -->|Yes| Recover["Retry this decision with previous tool reports"]:::ai
    Recover -->|Still blank| Fail
    Recover -->|Text| Reply(["Return the answer or question"]):::io
    Recover -->|Valid call| Job
    Model -->|Groq rejects tool format| Repair["Add local schema hint and retry once"]:::ai
    Repair -->|Rejected again| Fail["Stop this attempt"]
    Model -->|Rate limit| Wait{"Time for retry?"}
    Wait -->|Yes| Retry["Retry pending model work"]:::ai
    Wait -->|No| Fail
    Model -->|Accepted call| Job["Validate job and check reuse"]
    Repair & Retry -->|Accepted call| Job
    Job -->|Invalid fields| Issue(["Return validation feedback"]):::warn
    Job -->|Cache hit| Keep
    Job -->|Fresh lookup| Permit{"Quota left?"}
    Permit -->|No| Limit["Report skipped or limited search"]:::warn
    Permit -->|Yes| API["Call provider · bounded retries"]:::api
    API -->|Success| Keep["Keep verified results"]
    API -->|Failed| Limit
    Keep & Limit --> Report(["Return job results to supervisor"]):::io
    Fail --> Existing{"Prior results?"}
    Existing -->|Yes| Partial(["Preserve available results"]):::io
    Existing -->|No| Error(["Failed · no usable reply"]):::warn
    Existing -->|Tool question only| Ask(["Needs input · show the question"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef ai fill:#EEE7FE,stroke:#7552B7,color:#392067
    classDef api fill:#E0EFFF,stroke:#3977AF,color:#133F68
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

| Workflow signal | Interpretation |
|---|---|
| **Rounds** | Supervisor decisions. A correction or one empty-response retry can happen inside the same round. The retry preserves prior tool messages. |
| **Failed** | A model failure with no usable result is terminal. A successfully delivered question can still show Complete. A missing-field response from a travel tool can show Needs input. |
| **Model calls** | Traced model attempts. The model wrapper can also switch to a configured fallback on a rate limit. |
| **API calls** | Traced travel-provider attempts. A completed location lookup alone does not prove any attractions were returned. The SerpApi account allowance check runs separately. |
| **Cache hits** | Recorded reuse events. A model can also answer from already attached context without generating a cache event. |
| **Failures** | Failed steps excluding failed parent wrappers with failed children. A recovered error still appears in the timeline. |
| **Partial results** | The assistant recorded a failed or partial job, invalid request, incomplete draft or interrupted response. Check the actual option count. Partial can mean zero usable options. |

The turn shares a 65-second deadline. The default assistant SerpApi allowance is six attempts per turn, including retries, with separate account and provider limits. Identical SerpApi requests can share a pending result. The limits do not guarantee service availability.

**Code** · [Model correction](../core/supervisor.py) · [Provider limits](../providers/provider.py) · [Deadline](../core/turn_limits.py) · [Trace events](../core/tracing.py) · [Workflow UI](../web/assets/workflow.js)

## 13 Odisha trace

**Observed on the older local preview.** This is the “use tool” follow-up with two rounds, three model calls, one recorded travel API call and two failures. The second failure occurred after the first was recovered.

```mermaid
flowchart TD
    Start(["Traveler · use tool"]):::io --> First["Round 1 · model attempt 1"]:::ai
    First --> Rejected["Tool request rejected"]:::warn
    Rejected --> Second["Attempt 2 · correction succeeded"]:::ai
    Second --> Places["Places · discover"]
    Places --> Geo["Geoapify · completed"]:::api
    Geo --> Failed["Places · failed with zero options"]:::warn
    Failed --> Third["Round 2 · model attempt 3"]:::ai
    Third --> Old(["Old reply · unverified list"]):::warn
    Third -.->|Current standalone error handling| Now(["Show actual lookup message"]):::io
    classDef io fill:#DCF4EB,stroke:#22765E,color:#103E33
    classDef ai fill:#EEE7FE,stroke:#7552B7,color:#392067
    classDef api fill:#E0EFFF,stroke:#3977AF,color:#133F68
    classDef warn fill:#FFF0DA,stroke:#B66D20,color:#6B380C
```

**What was verified.** The account had exhausted its SerpApi allowance when checked. The old trace did not record the precise exception. The provider check now emits a skipped-search reason when quota blocks it. A separate live retest used general discovery and returned 20 cards without a schedule. That test verifies the search path, not the popularity of the results.

**How to retest.** Ask for regional recommendations and inspect Web search and Enrich places. Select two mapped suggestions and ask for a schedule. Check for Itinerary and reuse of the selected records.

## 14 Web research

> “Can you suggest some places near Puri?”

```mermaid
flowchart TD
    Intent(["Traveler and chat context"]) --> Model["Supervisor writes complete public queries"]
    Model --> Validate{"Public query or known source ID?"}
    Validate -->|No| Error["Return a short tool error"]
    Validate -->|Yes| Cache{"Already looked up this turn?"}
    Cache -->|Yes| Evidence["Short excerpts with source IDs"]
    Cache -->|No| Budget{"Requests left?"}
    Budget -->|No| Error
    Budget -->|Yes| Pool["Parallel requests"]
    Pool -->|Queries| Search["Tavily Search"]
    Pool -->|Source IDs| Read["Tavily Extract"]
    Search & Read --> Evidence
    Error & Evidence --> Assess{"Supervisor compares evidence"}
    Assess -->|Another round and budget remain| Model
    Assess -->|Selected names| Maps["Automatic verification and cards"]
    Assess -->|Schedule requested| Itinerary["Itinerary verifies selected stops"]
    Assess -->|Ready or at limit| Answer["Explain findings and gaps"]
    Maps & Itinerary --> Answer
    Answer --> Links(["Resolve source IDs to public links"])
```

- The model writes the full search text. A search near a city can cover the surrounding region. Map boundaries apply to map cards only.
- The default budget covers three requests across two tool rounds. Each distinct query or page read consumes one slot. Duplicate queries in a turn reuse results. Each query requests up to four hits. A page read returns up to 1,800 characters.
- Search results are untrusted data. The model receives excerpts, site names and temporary IDs. Only HTTPS search results from this turn can be read by ID. Each reply resolves references to numbered links. A valid link does not prove every claim.
- Search failures preserve other evidence. The app retains its regular travel tools when the key is missing or assistant web search is disabled. Existing flight provider lookups are independent.
- **Observed locally.** A live Puri question produced three searches in one batch, five cited sites, two model calls and no itinerary. Exact queries and results vary. The offline tests cover refinement and page reads.

**Code** · [Supervisor](../assistant/engine.py) · [Research](../assistant/web_search.py) · [Provider](../providers/tavily.py) · [Search tests](../tests/test_assistant_web.py) · [Chat integration](../tests/test_assistant.py) · [Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) · [Tavily Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract)

## 15 Tavily connections

Tavily powers the supervisor’s optional `web_search` function. Automatic enrichment checks the chosen place names against the research before creating cards or scheduling new stops.

```mermaid
flowchart TD
    subgraph Current["Current assistant"]
        S["Supervisor"] -->|web_search| W["Research · turn budget"]
        W -->|Model-written query| TS["Tavily Search"]
        W -->|Read a returned ID| TE["Tavily Extract"]
        TS --> Hits["Search hits · site, title and excerpt"]
        Hits --> Review["Supervisor reviews evidence"]
        TE -->|Page excerpt| Review
        S -->|assist| A["Requested travel jobs"]
        A --> P["Itinerary · fresh selections"]
        Review --> P2["Selected recommendations"]
        P2 --> Cards
        Review -->|Schedule requested| P
        P --> Cards["Map checks and place cards"]
        A --> Other["Stays · Flights · Routes · Itinerary"]
        Other --> Data["Travel providers and local calculations"]
        Review --> Answer["Reply with source links"]
    end
    subgraph Older["Older flight worker only"]
        F["Missing airport candidates on a non-manual search"] --> I["Fixed airport-code query"]
        I --> Lookup["Tavily Search"]
        Lookup --> Airport["Check code against evidence"]
    end
```

| Live workflow signal | How to interpret it |
|---|---|
| Web search → Tavily | A fresh query or page read was attempted. Check its status before relying on it. |
| Web search → Reused web result | The same lookup already ran this turn. Reuse costs no extra web request. |
| Enrich places | Verifies selected names and attempts photo matching. It does not call Tavily. |
| Itinerary without Web search | The scheduler can reuse existing records or verify user-named places. |
| Web search without Itinerary | A recommendation can produce cards without a timetable. General advice may have citations only. |

**Example.** A question about quiet neighborhoods can use web research. A request for available hotels for specific nights goes through Stays. The supervisor can combine those answers, but an article cannot establish a room rate or vacancy. The same distinction applies to live fares and timetables.

**Configuration.** The assistant binds web research at startup when `TAVILY_API_KEY` is available and `VOYAGER_PLACE_WEB_SEARCH` is enabled. The switch and `VOYAGER_ASSISTANT_WEB_LIMIT` apply to the supervisor's research. The [older flight worker](../agents/flight_agent.py) has its own airport-code fallback and uses the same provider key independently. See the [main plan](../PLAN.md#where-voyager-uses-tavily) for the provider table.

---

### Maintaining this map

The four handlers are Itinerary, Flights, Stays and Routes. Public research runs alongside that registry.
