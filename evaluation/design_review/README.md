# Voyager design review

Run `venv\Scripts\python.exe -B evaluation/design_review/serve.py` from the repository root and open [the review page](http://127.0.0.1:8026/). Stop the local server with Ctrl+C.

The left pane renders the current files from `web/`. The right pane layers the Figma variant onto that same markup, including the chat dock's shadow root. The desktop references guide the layout, using the existing Voyager photos and available fonts. The phone and dark layouts are adaptations. Both previews use local sample data. The gallery shows the library example, while the workspace opens at the start of planning. The server exposes no sign-in, search or write endpoints.

Choose A or B independently for each screen. Selecting a picked version again clears the choice. The browser saves picks locally under `voyager-review-picks-v1`. Copy picks in My picks transfers the list to the clipboard. No picks are sent to a service or applied to the app automatically.

Run `node evaluation/design_review/test.cjs` with the server running to check all six pairs, theme and size switching, cross-preview navigation, enlargement and choice persistence. Set `REVIEW_SHOTS` to a local directory for captures.

The review is a development-only tool. The production web application does not import it.
