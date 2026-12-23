# Voyager evaluation

## Native supervisor

The default app now runs `agent`. Use `python -m unittest discover -s tests -p test_alternatives.py` for free scripted tool-call tests or `python -m evaluation.travel_smoke --alternatives` for a live model sample with simulated fares. The sample checks the three departure dates, the displayed cards and the absence of a committed date. The model may choose different tools or numbers of rounds on different runs.

## Structured planner conversations

The following corpus uses `engine="planner"` for reproducibility. In particular, the single-date expectation in `story-window` is specific to that previous engine.

The [conversation guide](CHAT_SCENARIOS.md) contains 60 independent chats with 155 traveler messages. Start with `story-window` for the eight-turn date-range and Shillong conversation, `story-correction` for just the route change, or `story-delhi` for the missing-itinerary regression. Use the last column for human review. Test dates are fixed to 20 December 2026 in India unless indicated.

~~~powershell
# Free replay of the whole set or just one conversation
.\venv\Scripts\python.exe -B -m evaluation.chat_eval
.\venv\Scripts\python.exe -B -m evaluation.chat_eval --case story-window --output evaluation/latest-chat.json

# Optional. Uses the configured model and consumes tokens for each selected chat
.\venv\Scripts\python.exe -B -m evaluation.chat_eval --live --case story-correction --output evaluation/latest-chat-live.json
~~~

The runner sends each message through the streaming chat endpoint in a temporary in-memory database. Each case has independent credentials and thread history. Both modes simulate fares, hotels, activities and outages. External airport research is disabled. A simulated flight may compare multiple airport pairs. The provider column names the services allowed and required to make new requests during that turn.

- **Offline** uses scripted planning decisions and placeholder review text to exercise validation, stored state, execution, rendering data and recovery. This checks the workflow given a particular model output. It does not test language understanding or reply quality.
- **Live** passes the traveler and previous chat context to the configured model. The model never receives the expected assertions or scripted decisions. Repeat `--case` to select more conversations. The runner stops on a failed model step or stream to conserve quota. The [recorded four-turn sample](latest-chat-live.json) used Groq and simulated fares. This small sample gives no overall model accuracy score.
- **Review** the first failed turn before judging later turns. Compare the reply and saved trip with the guide, then check validation reasons, tools, model rounds and provider calls. A wrong saved fact may come from interpretation or validation. The report does not preserve raw drafts. Check qualitative descriptions, safety, negation, the quality of advice and whether questions make sense by hand, even on passing runs. Automated checks cover only the assertions declared for each turn.

Add new conversations in [chat_cases.py](chat_cases.py). Keep each expected outcome independent of the scripted model response. Run `python -m evaluation.chat_eval --guide` with the project environment to regenerate the guide. Unit test discovery replays the chats and checks that the guide is current.

## Earlier evaluation

The [3.0 framework guide](../docs/VOYAGER_3.md) includes an isolated native tool demo. The [44 follow-up cases](dialogues.md) extend the corpus to 103 prompts for the migration. Their evaluation is pending tool integration. The results below belong to the original planner.

## Results on 19 December 2026

| Check | Outcome | Evidence |
| --- | --- | --- |
| Offline planner | 59 of 59 scenarios passed across 71 API turns | [Per-case timings and provider calls](offline.json) |
| Automated suite | 64 tests passed, including the benchmark as one test with 59 subtests | Run unittest discovery below |
| Live intent routing before the schema change | 3 of 4 correct, 14,093 reported tokens | [Initial sample](live.json) |
| Live intent routing after the change | 4 of 4 correct, 12,970 reported tokens | [Repeated sample](recheck.json) |
| Full-corpus routing target of at least 95% | Unverified | Four prompts cannot establish performance across the corpus |
| Blinded comparison with another chatbot | Pending | Requires independent responses and reviewers |

The initial offline run passed 57 scenarios. The other two exposed airport and departure-date mismatches in provider responses. The live sample exposed an empty service list for a new full-trip request. The corrected version passed the same checks. These results apply to the tested examples.

## Run locally

From the repository root in PowerShell, run the following commands.

~~~powershell
.\venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\venv\Scripts\python.exe -B -m evaluation --output evaluation/latest-offline.json
~~~

The benchmark uses the real FastAPI endpoint, graph, normalizers, schedule and budget code. It starts an in-memory database and a new conversation per scenario. The calendar is fixed at 19 December 2026. The default run uses structured requests and short conversational follow-ups. It needs no keys, saves no real conversations and spends no model or travel-search quota. Simulated outage messages are expected. Any failed scenario makes the command exit unsuccessfully.

The [59 scenarios](scenarios.py) cover 15 flight, 14 hotel, 14 itinerary and 16 full-trip requests. The [synthetic provider responses](fixtures.py) include two cabin classes, connecting flights, a mandatory pool, uncertain taxes, a missing price, closed attractions, incorrect routes, late arrival and outages. Geography uses the app's real airport index and local distance estimates. The scenarios check standalone provider isolation, date corrections, filters, scheduling, totals, budget ceilings, locks, targeted retries, refreshed searches and duplicate turns. Historic checkpoint migration is tested separately in `tests/test_planner.py`.

The saved offline run recorded 69 simulated flight calls, 29 hotel calls and 33 attraction calls. Median local response time was 7.3 ms and the 95th percentile was 15.7 ms. Both exclude live network and model latency. Changing pace and then adding expenses reused the selected trip with zero additional discovery calls. A separate refresh exercised five simulated calls. External routing, live inventory, booking availability and provider billing are outside this test.

## Optional live intent check

This command sends only the bundled synthetic prompts and date context to the configured Groq model. It uses quota. The default sample covers one request per mode. Set `--limit 59` to measure the entire corpus when quota permits.

~~~powershell
.\venv\Scripts\python.exe -B -m evaluation.intents --limit 4 --output evaluation/latest.json
~~~

The score requires a search action and the exact expected set of services. It does not score every extracted trip field. The runner pauses 35 seconds between calls, stops on a provider error and records token usage when available. The acceptance result stays null until every scenario has a model response. The four-prompt recheck took 1.47–1.74 seconds per model call, excluding the pauses. Token counts measure usage. No monetary charge is inferred from them.

## Fair comparison protocol

Give both systems the same traveler prompt, calendar and travel evidence. For revisions, give them the same previous choices. Use synthetic quotes only and identify estimates. Remove system names, shuffle the answer order independently per case and keep the key separate. Reviewers should record unsupported claims, violated constraints, upper group cost, usable sightseeing minutes, preference matches and turns needed to revise. Record latency and provider calls separately. Report missing evidence and ties. The current results establish regression coverage only.
