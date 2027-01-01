# Voyager private beta on Render

Voyager serves the web app and API together. Render runs the service, PostgreSQL stores accounts and trip data, and Groq runs the model. Your laptop can be off. This release is invite-only. The public setup screen is intentional until you connect storage and provision the owner.

## First sign-in

1. In [Neon](https://neon.com/pricing), create a dedicated **Free** PostgreSQL project named `voyager-preview`. Choose a region near your Render service. Use an empty database reserved for Voyager. Leave billing details unset. Stop if you are asked to purchase a plan.
2. In **Connect**, turn **Connection pooling** off. Copy the direct PostgreSQL connection string with its password and `sslmode=require` or stronger. Keep it out of chat, screenshots, logs and Git. Voyager already manages its own small connection pool. Use this project's private database role, with permission to create tables and indexes. Do not expose this schema through a public data API.
3. In the [Render dashboard](https://dashboard.render.com/), open **voyager-preview → Environment → Edit**. Add `DATABASE_URL` with that connection string. Add `VOYAGER_OWNER_CODE` and use **Generate** to create a random value of at least 32 characters. Save the value privately in a password manager. Do not reuse your database password or a provider key. Keep the instance on **Free**.
4. Save and deploy. Once live, open [the health check](https://voyager-preview.onrender.com/health). Expect `accounts` to say `ready`. If you see `setup_required`, check the variable names and code length. If startup fails, check the direct connection, TLS and schema permissions. Never post an unredacted database URL.
5. Open [Voyager](https://voyager-preview.onrender.com), select **Create an account** and fill in your email, username and password. On a new site it then asks for the **Owner code**: paste `VOYAGER_OWNER_CODE`. Store the recovery code in your password manager. There is no password reset email.
6. Remove `VOYAGER_OWNER_CODE` from Render after the first account exists. Only that first account has **Manage users**.
7. Add `GROQ_API_KEY` and `SERP_API_KEY` in Render Environment, then save and deploy. These are separate provider accounts. Use free quotas and leave paid upgrades disabled. Optional keys are `ORS_API_KEY` and `TAVILY_API_KEY`. The Route planner also needs `GEOAPIFY_API_KEY` (places and roads), and `RAILCORE_API_KEY` with `VOYAGER_RAIL_LIVE` (live train fares and seats); without them it says what could not be checked. A true `chat_enabled` verifies configuration only. Test a short chat and a single live search. Check **Manage users** for usage.
8. Anyone can sign up. Disable a person under **Manage users**. A running turn can finish. The owner sees usernames and total counts, not other people’s chats.
9. Optional, **Continue with Google**: in Google Cloud Console create an OAuth client of type *Web application* with the redirect address `https://voyager-preview.onrender.com/account/google/callback`. Add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in Render. The button appears once both are set. On another domain also set `VOYAGER_URL`.

## Render service settings

| Field | Value |
| --- | --- |
| Repository and branch | `partha17292006-glitch/voyager-preview` on `main` |
| Runtime and instance | Python 3, Free |
| Root directory | Blank |
| Build command | `pip install -r requirements.txt && python -m scripts.build_timetable` (not yet applied, see [Train timetable](#train-timetable)) |
| Start command | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Health check | `/health` |
| VOYAGER_ENGINE | `specialists`, or `v5` for the conversational Trip Plan engine ([guide](VOYAGER_5.md)) |
| VOYAGER_PROVIDER | `groq` |
| GROQ_MODEL | `openai/gpt-oss-120b` |
| GROQ_FALLBACK_MODEL | `openai/gpt-oss-20b` (optional; `off` disables). Answers while the main model is rate limited, since Groq limits each model separately. |
| NVIDIA_API_KEY | Optional secret. NVIDIA's model then answers instead of the 20B model while Groq is rate limited; `GROQ_FALLBACK_MODEL=off` disables this too. `NVIDIA_MODEL` replaces the default model name if it is retired. |
| PLANNER_TIMEZONE | `Asia/Kolkata` |
| VOYAGER_RAIL_LIVE | `1` to ask RailCore for fares and seats; only with permission to use that provider. Unset: trains are shown from the timetable without them. |

Use a supported Python 3.13 patch release. Keep the existing working version during this rollout. [Render configuration](https://render.com/docs/deploy-fastapi) and [free service limits](https://render.com/docs/free) cover cold starts and disposable files. The service deliberately blocks account creation on ephemeral SQLite when running on Render. The health check reports process status and configuration. It does not continuously probe the providers or database.

## Train timetable

**The new build command has not been applied to the live service yet.** It still runs `pip install -r requirements.txt`, so a deploy of this code would search no trains and say so. Copy the new files to the preview repository first (the command needs `scripts/build_timetable.py` and `scripts/build_rail_hubs.py`), then change the setting.

The build downloads the [RailGrid India](https://github.com/134shubhamyadav/railgrid-india) files at a pinned commit, checks their SHA-256 and writes `data/timetable.json`. It needs no key. The licence of this data is not confirmed: never commit the built file to either repository.

**If the download fails** (3 tries a file) or a digest does not match, the build fails and Render keeps running the last successful deploy. If RailGrid is gone for good, remove `&& python -m scripts.build_timetable`: the site then deploys without trains, even with `VOYAGER_RAIL_LIVE` set. A Render Secret File cannot replace the download: its 1 MB limit is below the file's 1.6 MB.

**To update the timetable**, edit `scripts/build_timetable.py`:

1. Put the new commit id in `SOURCE` and the timetable's date in `DATE`.
2. Download `trains.json.gz`, `routes.json.gz` and `stations.json` from `data/processed/` at that commit into one folder, and put their digests (`Get-FileHash -Algorithm SHA256 <file>`) in `SHA256`.
3. Run `python -m scripts.build_timetable <folder>`, then `python -m unittest discover -s tests -p "test_travel_*.py"`. Deploy when they pass.

## Usage controls

Usage limits are off by default, so only Groq and SerpApi quotas apply. Usage is still counted for **Manage users**. Set any variable below to turn that limit back on, for example before inviting more testers. Requests can use several model calls. On a shared free plan, two complex turns can exhaust the available quota. See your [Groq limits](https://console.groq.com/settings/limits) and provider dashboards. These settings do not enforce a spending cap at the provider.

| Environment variable | Default | Meaning |
| --- | ---: | --- |
| VOYAGER_ACTIVE_TURNS | 1 | Active customer turns across instances. Specialist tools can still run together. |
| VOYAGER_WAITING_TURNS | 5 | Additional waiting travelers |
| VOYAGER_QUEUE_SECONDS | 15 | Maximum wait before the user can retry |
| VOYAGER_USER_TURNS_RPM / VOYAGER_USER_TURNS_DAILY | Unlimited | New turns per person per minute and 24 hours |
| VOYAGER_MODEL_RPM / VOYAGER_MODEL_DAILY | Unlimited | Shared model call attempts |
| VOYAGER_USER_MODEL_DAILY | Unlimited | Model call attempts per person |
| VOYAGER_MODEL_TPM / VOYAGER_MODEL_TPD | Unlimited | Uncached tokens across users. Cached prompt tokens are not counted, matching Groq. |
| VOYAGER_USER_MODEL_TPD | Unlimited | Uncached tokens per person |
| VOYAGER_SEARCH_RPM / VOYAGER_SEARCH_DAILY | Unlimited | Attempts per travel provider |
| VOYAGER_USER_SEARCH_DAILY | Unlimited | Attempts per person per travel provider |
| VOYAGER_USER_SERPAPI_DAILY | 5 | Google searches per person per day, checked when a run starts; the owner has no limit |

Windows roll continuously. Requests and retries count before the external call. Token usage is checked against completed calls and recorded only when the provider reports it. Parallel or unusually large responses can exceed the token threshold before the next check. A provider can still return 429. The queue is for live requests, with a 180-second active lease to recover from crashes. It does not run offline jobs. Do not raise concurrency until you measure memory and check quotas.

## Operations and privacy

- Use a dedicated database and a separate staging database. Schema migrations run at startup. Back up before upgrading, restrict database access and test restores. Database storage, backup retention and free-tier uptime have limits. Monitor growth of checkpoints, saved versions and transcripts. No automatic backup or restore service is configured here.
- Chats use account-scoped identifiers. Completed turns, preferences, versions and planner checkpoints survive restarts. The sidebar shows 100 trips at a time. Use **Earlier trips** to go further back. Use **My account** or **Manage users** to delete the current trip. Remove saved versions separately in **Saved plans & preferences**. Old anonymous browser sessions are deliberately not imported into new accounts.
- Workflow traces stay in page memory. An exact flight or hotel query can reuse a public inventory response for up to 15 minutes. Recheck prices before booking. Cached rows are pruned on subsequent writes. Usage records retain rolling counters, account IDs and hashed login identifiers for up to a day of activity. Cleanup runs on new requests.
- Use test data for the beta. The server and database operators can access stored trip information. Providers receive the search or model inputs needed for a request. Decide on a privacy notice, deletion and backup retention policy, account support and incident response before inviting paying customers. Test live capacity and monitoring before a public launch.
- If you must stop provider traffic, remove provider keys and redeploy. If you suspect a credential was exposed, rotate it at its source. Do not roll back to an anonymous build with live keys enabled.
