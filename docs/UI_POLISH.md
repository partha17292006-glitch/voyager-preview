# Voyager interface polish

## December 28 · Figma and local design

The latest pass combines the six desktop references with Voyager's existing interactions. The notes below this section describe the earlier passes.

- The final selection keeps the current layouts on all six screens with the Figma preview's typography. The wordmark, headings and destination names use Times New Roman, falling back to Georgia and the system serif. Controls and body text use DM Sans. Small screens keep tighter size limits where the current layout has less room. Home and sign-in keep the panoramic coast photography and the terracotta compass.
- Discover fills the viewport. It reuses the existing workspace dialog so Escape, focus containment, Saved and destination actions continue to work. The gallery restores the filter, scroll position and focused card when a traveler returns from a destination. Photos and credits come from the existing local collection.
- My trips features the first trip in each current or upcoming group. Other trips use compact cards. On phones the photo stacks above the facts. The countdown, itinerary count, dates and destinations come from the existing account API. The entire card opens the trip.
- From My trips, `/#discover`, `/#saved` and `/#new-chat` open the existing home controls. The app consumes these shortcuts on load. Saved waits for the account library. No new server routes or storage are required.
- Plan my trip puts the form first and shows guidance alongside it at 960 CSS pixels and above. Smaller screens keep the preferences note. The check and start actions stay separate.
- Route planner, Hotels and Itinerary share the Plan my trip layout and typography. Each page keeps its own fields, privacy notice, validation and search action. A short tip replaces the numbered guide below 960 pixels. The sticky summary reflects the current inputs and shows a single date for a one-day itinerary. Long summaries wrap to two lines with full text available on hover. No extra provider calls are needed.
- Check these forms with `node tests/travel_browser.cjs`, `node tests/finder_browser.cjs` and `node tests/plan_browser.cjs`. Review dates, traveler counts, pace, optional controls, guide alignment and the search button in both themes.
- The chat dock uses a split cover, editable details, accent-coloured tabs and a card per day. The divider and mobile pane switch retain their existing behaviour. The standalone editor keeps its wider photo.

The shared page navigation and gallery styles live in `web/assets/atlas.css`. The embedded editor loads `web/assets/trip-dock.css` inside its shadow root. Include both files when packaging the frontend.

Verified locally with demo data. The chat, trips, plan, accounts, finder and travel browser suites passed, as did the Python dark-theme and travel-name checks. New regression checks cover full-screen Discover, theme switching, return to a repeated destination, trip actions and the desktop form guide. The Figma references were desktop only. Mobile layouts were adapted locally.

Published the 35 frontend files to Voyager preview in commit `7c78303` on December 28. Render served the expected content for seven signed-out page requests and twelve assets. The health check reported accounts ready and chat enabled. Signed-in workflows were tested locally. No live provider searches, backend changes or database migrations were part of this release.

## Previous passes

### Scope

The page structure, control order, routes, scripts, photos and provider integrations stay the same. The local preview uses sample data. These edits do not change accounts, storage or the planning workflow.

### Design decisions

- Use the existing Fraunces face on page and section titles. Use DM Sans for destination captions, controls, inputs, chat text, tables and supporting text.
- The second pass pairs a deep pine navigation panel with a warm neutral workspace. Destination names and durations sit below their photos inside the same button. The save action stays in the top right of each photograph.
- Use the dark green surface for outgoing chat messages. The calendar date has a separate month strip so days are easier to scan in both the full editor and the chat panel.
- Share corner sizes, input borders, focus styles and elevation through the tokens in `web/assets/voyager.css`. The trip panel inherits them through its shadow host. Run `python scripts/build_dark_theme.py` after editing the source stylesheets listed in that script.
- Use dividers between results inside one group. Keep prices, times, names and actions together. Keep links to providers and photo credits available.
- Use plain language for planner introductions and mark required and optional sections in text. Keep the four home shortcuts and the chat button in place.
- On shorter desktops show the chat hint on hover or focus, and on phones on focus, to avoid covering place labels. The chat button always keeps its accessible name.
- Let the pace selector use both available columns. Tighten trip header spacing on narrow screens so the theme control stays on the same row.

### Checks for the previous passes

Run the six Node browser suites in `tests` for chat, accounts, trips, plan, finder and travel. Check the Python dark theme and travel name tests. The trip and finder suites check header alignment around 480 pixels and visible pace labels around 760 pixels. Compare all ten HTML documents with the release for identical tag and control order. Check both themes at desktop and phone sizes, including the embedded trip editor.

All six browser suites passed, including a second chat run after restoring the animated headline underline. The local comparison contains 11 desktop and 10 phone views from each pass. Discover was captured on desktop only. The screenshots use sample data.

During local review, the external Jaipur photos in the Add to trip sample did not load. The existing fallback showed a list with place icons, sources, credits and Add actions. The homepage destination photos and test fixture images loaded. Check third-party photos again on the target network before release.
