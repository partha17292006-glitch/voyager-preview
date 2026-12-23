# Trip evidence retrieval

[The retrieval tool](retrieve.py) reads a server-scoped [SQLite journal](../../memory/repository.py) and the trip’s [dataset catalog](../results.py). The session key and trip scope never come from tool arguments. Starting a new trip excludes the prior scope. Old conversations have no automatic journal backfill.

| View | Evidence |
|---|---|
| `shown` | Previously recommended options across compatible searches, including different cabins and changed prices. |
| `saved` | Shown options and retained shortlist entries, including earlier searches. |
| `current` | The active selection of options plus the current flight shortlist remainder. |
| `unseen` | Additional flights from the active shortlist. These count as displayed only after presentation. |

The tool can inspect up to 25 recent journal records for compatible earlier quotes. Current datasets live inside the trip checkpoint. A read creates a query view and returns a bounded page to the supervisor. It does not change the visible results. Only `present_results` marks the chosen entries as displayed. The preview defaults to 12 rows, while the UI can show every matching entry. Historical views preserve the active selection.

Flight history matches route, dates, party and currency. Option identity, cabin, currency and price distinguish quotes. An identical quote appears once. A change in price keeps both entries. Saved quotes do not establish current availability.

The offline checks in [test_travel_tools.py](../../tests/test_travel_tools.py) cover session isolation, a new trip, two cabins, price revisions, filters, duplicate calls and additional pages.
