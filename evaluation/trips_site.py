"""Try My trips on this computer without logging in: python evaluation/trips_site.py, then open http://127.0.0.1:8021/trips

Every visit is one practice account in a temporary database. Chat and web searches are off; place suggestions are real.
"""
import os, sys, secrets, tempfile
sys.path.insert(0, '.')
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
code = secrets.token_urlsafe(40)
os.environ.update(VOYAGER_OWNER_CODE=code, RENDER="", RENDER_EXTERNAL_URL="", VOYAGER_HTTPS="", LANGSMITH_TRACING="false")
from dotenv import dotenv_values
os.environ['GEOAPIFY_API_KEY'] = dotenv_values('.env').get('GEOAPIFY_API_KEY') or ''  # place suggestions only
import threading, time, requests, uvicorn
from main import create_app
db = os.path.join(tempfile.mkdtemp(), "practice.db")
session = {}
def owner():
    for _ in range(60):
        try:
            r = requests.post("http://127.0.0.1:8021/account/access/signup", headers={"X-Voyager": "1"}, json=dict(
                username="practice_owner", email="owner@example.com", password=secrets.token_urlsafe(20), code=code), timeout=5)
            session["cookie"] = "; ".join(f"{k}={v}" for k, v in r.cookies.items()); print("owner", r.status_code, flush=True); return
        except requests.ConnectionError: time.sleep(1)
threading.Thread(target=owner, daemon=True).start()
app = create_app(database=db, accounts=True, engine="legacy")
async def signed_in(scope, receive, send):
    """Practice only, on this computer: every visit is the practice account, so there is no login page."""
    if scope["type"] == "http" and session.get("cookie"):
        scope["headers"] = [h for h in scope["headers"] if h[0] != b"cookie"] + [(b"cookie", session["cookie"].encode())]
    await app(scope, receive, send)
uvicorn.run(signed_in, host="127.0.0.1", port=8021, log_level="warning")
