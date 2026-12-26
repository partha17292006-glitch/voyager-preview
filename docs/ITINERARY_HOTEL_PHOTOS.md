# Itinerary and hotel photos

Released to [Voyager on Render](https://voyager-preview.onrender.com/) in [4f11ba1](https://github.com/partha17292006-glitch/voyager-preview/commit/4f11ba17308e1df5d21a8cc188a94322b68e4a88). The release checks passed 192 Python tests, skipped 18, and passed the finder, chat and trip plan browser suites. The live health endpoint reported accounts ready and chat enabled. All seven updated JavaScript and CSS files matched the tested release. Live provider searches were not part of deployment verification.

Implemented locally for the hotel and itinerary finders, chat result cards and comparisons, Plan my trip, and saved plan views. A traveler can open the photo, navigate the available images, and follow the listing, website or map. Images are only shown for provider-backed results. The feature does not attach pictures to arbitrary names in a model's free text.

## How the photo reaches a traveler

1. The existing [Maps results](https://serpapi.com/maps-local-results) and [Google Hotels results](https://serpapi.com/google-hotels-api) supply media. `providers/place_media.py` normalizes these fields from the same row as the option. No title-based image lookup, additional model prompt or search request is involved.
2. `schemas/planner.py` defines optional `PlaceMedia` on places and hotels. A result keeps its existing `source_url`. The media object separates a supplied website from a general listing link and a Google Maps search using name, locality and place ID when provided. A listing is not verified as an official website.
3. The itinerary finder copies media from the scheduled activity. The detailed day builder copies media only for named stops. The budget ledger keys the short itinerary's media by activity ID, alongside the existing dictionary of names. Existing saved plans without media continue to work and are not backfilled.
4. `web/assets/place-media.js` and `place-media.css` render the same controls on all four pages. Thumbnail loading is lazy. Opening a gallery requests the selected larger image when available. Escape closes the dialog. Left and right arrow keys and the on-screen controls navigate photos.
5. The browser strips display-only media before requesting the existing text PDF. Chat tool previews still use compact rows. No changes to model selection, route planning, accounts, or database tables.

## Boundaries

- For hotels, only `properties[].images[].thumbnail` and `original_image` from that exact SerpAPI property can enter its gallery. Ignore top-level pictures, logos, generic image fields and unrelated photos. No stock fallback or separate image search. The feed does not identify which photo shows a particular room or bed.
- The local hotel demo uses a [published SerpAPI response](https://serpapi.com/samples/documentation/google_hotels_api_9781514720.json) for Bali. Prices are historical USD totals. Images load directly from the URLs in the response and require an internet connection. The separate itinerary example uses its own illustrative photos.
- Up to five distinct images per result. Allowed HTTPS photo domains are googleusercontent.com, gstatic.com, bstatic.com and their subdomains. Update the Python and JavaScript allowlists together. Links to websites and listings require HTTPS. Image requests omit the referrer, but a user's browser connects directly to the external image host.
- If a thumbnail fails, the next one is tried. If none load, the card remains text and links. If the enlarged photo fails, the viewer tries the thumbnail and then displays an unavailable message. URLs may expire after saving. No image binaries are stored by Voyager.
- No generic city image is used to represent a specific hotel or sight. The offline browser tests intercept synthetic URLs and serve local sample pictures for layout checks only.
- Before a commercial release, confirm provider permission for the intended display and retention of photo URLs. No external photo library or credentials were added.

## Verification

Run these from the project root with the project virtual environment active and provider keys disabled.

```powershell
python -B -m unittest discover -s tests -q
node tests/finder_browser.cjs
node tests/browser.cjs
node tests/plan_browser.cjs
node tests/accounts_browser.cjs
```

Regression coverage includes duplicate hotel names, unsafe and missing URLs, multilingual titles, maximum gallery size, correct day and stop association, named meals, inherited saved plans, text PDF payload, chat tables, dialog navigation, focus return, responsive layout and expired photos. The tests use simulated responses. No live availability, external image uptime or provider billing is asserted.
