# Plan alongside chat

## What matters in the references

The traveler keeps the conversation in view while organizing days. The right side shows the actual trip, a place for undecided ideas and dated stops. Adding a place starts with visual choices. Search, filters and the current destination narrow those choices. A clear action on each result avoids copying names between screens.

## Scope

Extend Voyager's existing chat and My Trips editor. Keep the compass, travel photography, pine actions, date markers, typography and both themes. Preserve the standalone editor. No model writes to a saved trip. The traveler decides what to add. The reference's sharing, receipts, map, comments and booking integrations are separate features.

## User flow and acceptance checks

1. From a trip, open Chat alongside it. From chat, open My trip or use Add to trip on an activity, hotel or flight. Choose a saved trip or create one without leaving the conversation. Keep the active chat and draft in place. Show the chosen trip name before saving.
2. Desktop has two independent scrolling panes, with a reachable composer, itinerary and close control. On phones switch between chat and trip without reloading. Closing preserves work. Avoid showing the workflow panel and editor over one another.
3. Add a plan opens a centered picker. Search the current chat and destination, filter by kind, move an existing idea to the chosen day, browse saved destinations or create a custom item. Show the actual result image where available, name, available price or rating and a clear add action. Use a neutral fallback if no photo exists. A place search failure must leave every local option usable.
4. Select Ideas or a specific date. Show a matching existing item instead of silently duplicating it. Never mark a recommendation booked. Show confirmation only after the account's trip API accepts the change. Reveal the saved entry. Editing, moving, removing and undoing still work after reload. Notes and checklist remain accessible.
5. Keep chat and trip identifiers separate. Reuse account checks, server revision checks and existing item storage. Ignore old search responses. Only accept safe photo and source links. No extra model calls, no automatic paid travel lookups, no invented prices.
6. Test full and narrow layouts, dark and light, custom entries, chat picks, duplicate attempts, saved photos, retry and keyboard navigation. Use simulated travel data for testing. Local preview only.

## Implementation order

1. Reuse the trip editor and its dialogs inside an isolated panel.
2. Connect real chat result objects and trip selection. Reuse the item API for persistent snapshots.
3. Build the destination picker, feedback and mobile switching. Verify the workflows above with a real browser and local API tests.

## Implementation notes

- Above 900px, drag the divider between chat and the itinerary in either direction. Left and right arrow keys adjust the split by 16px. Double-click restores the default. The selected width survives refreshes in the same tab and is bounded to keep both panes usable.
- On an account, open **My trips → a trip → Plan with chat**, or expand a chat and choose **My trip**. The sidebar for chats remains on wide screens. At 900px and below the editor takes the screen and **Back to chat** returns to the composer.
- The same editor mounts on the trip page and in a shadow root next to chat. A trip link opens the editor. The selected trip for a particular chat is remembered in session storage. Trip data stays in the existing account database. There is no new database or model call.
- **From chat** reads structured results in the loaded messages. Free text alone produces no card. Starter buttons can copy the destination, dates and party size to an empty draft. The traveler sends it. Private notes and edits are never automatically sent to the model.
- **Search** sends the selected destination name and search words to Wikipedia through an authenticated endpoint with the existing suggestion quota. Results are geotagged pages, with Commons photos and credits when available. Known Indian cities use a 40 km proximity check. Elsewhere relevance depends on search ranking. This is discovery, with no live availability or opening-hours guarantee. **Saved** is for destinations saved in Discover.
- Recommendations save a snapshot in the existing item JSON. A price is a quote and may expire. Provider image links may also expire. Duplicates are checked by kind and normalized title, plus the schedule for flights. To intentionally repeat an activity, use **Custom**. Moving an idea retains its notes.
- Browser coverage lives in `tests/trips_browser.cjs`, `tests/browser.cjs` and `tests/accounts_browser.cjs`. The account, persistence, media and destination tests are in `tests/test_my_trips.py` and `tests/test_trip_places.py`. The local practice preview uses an isolated account, sample chat and a captured Jaipur search.

## Run locally with live search

From the project directory in PowerShell, run `.\venv\Scripts\python.exe -B scripts\run_local.py`. Open http://127.0.0.1:8000/ and use a local account. The first signup needs the local `VOYAGER_OWNER_CODE`. If the app reports setup pending on a new installation, use `scripts/setup_local.py` with the project Python environment, then restart.

Open **New AI chat → My trip** in the small or expanded chat. Choose or create a trip, then use **Add a plan → Search** on a day. On narrow screens the map icon opens My trip. The local launcher uses the regular app with the v5 engine and `voyager-v5-local.db`. It binds to loopback. Model and travel requests use the configured providers. Local trips and accounts stay separate from Render.

Verified in an isolated local database with the real search endpoint. Delhi returned six suggestions during the check. Searching for Qutb Minar, saving it to Day 2 and reloading restored both the entry and its Wikimedia photo. Results can change.
