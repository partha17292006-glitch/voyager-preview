"""Sign in with Google: the server-side code flow. Google checks the password and tells us only who it was."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import urlencode

import requests

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"


class GoogleError(Exception):
    pass


def keys():
    """(client id, client secret), or None until both are set."""
    pair = os.getenv("GOOGLE_CLIENT_ID", "").strip(), os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    return pair if all(pair) else None


def callback_url(request):
    site = os.getenv("VOYAGER_URL") or os.getenv("RENDER_EXTERNAL_URL") or str(request.base_url)
    return site.rstrip("/") + "/account/google/callback"


def begin(callback):
    """(address to send the browser to, what to remember in its cookie)."""
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = dict(client_id=keys()[0], redirect_uri=callback, response_type="code", scope="openid", state=state,
                 nonce=nonce, code_challenge=challenge, code_challenge_method="S256", prompt="select_account")
    return AUTHORIZE + "?" + urlencode(query), ".".join((state, nonce, verifier))


def finish(callback, remembered, state, code):
    """Google's ID number for this person. The token comes straight from Google over HTTPS, so TLS vouches for it."""
    parts = remembered.split(".")
    if len(parts) != 3 or not code or not hmac.compare_digest(parts[0].encode(), state.encode()):
        raise GoogleError
    client, secret = keys()
    try:
        reply = requests.post(TOKEN, timeout=10, allow_redirects=False, data=dict(
            grant_type="authorization_code", code=code, client_id=client, client_secret=secret,
            redirect_uri=callback, code_verifier=parts[2]))
        if reply.status_code != 200:
            raise GoogleError
        body = reply.json()["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        valid = (claims["iss"] in ("https://accounts.google.com", "accounts.google.com") and claims["aud"] == client
                 and claims["exp"] > time.time() and hmac.compare_digest(str(claims["nonce"]), parts[1]))
        person = str(claims["sub"])
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        raise GoogleError from None
    if not valid or not person:
        raise GoogleError
    return person
