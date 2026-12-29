"""Run Voyager locally. --guest uses one temporary, non-admin workspace for testing."""
import argparse
import os
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn


def guest_app(engine, *, model=None):
    from fastapi.responses import Response
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    from core import accounts
    from main import create_app
    from memory.storage import transaction

    if os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_URL"):
        raise RuntimeError("Guest mode is local only.")
    app = create_app(database=":memory:", accounts=True, engine=engine, model=model)
    startup = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        async with startup(app):
            with transaction(app.state.db) as q:
                uid = accounts.create_user(q, "test_traveler", accounts.dummy, secrets.token_urlsafe(32))
                app.state.guest_session = accounts.start_session(q, uid)
            app.state.ready = True
            yield

    app.router.lifespan_context = lifespan

    @app.middleware("http")
    async def local_guest(request, call_next):
        if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
            return Response(status_code=403)
        if request.url.path.startswith(("/account/access/", "/account/google")):
            return Response(status_code=404)
        if request.url.path == "/account/logout":
            return Response(status_code=204)
        # Keep the test session server-side. Other localhost apps can share browser cookies.
        headers = [(key, value) for key, value in request.scope["headers"] if key != b"cookie"]
        headers.append((b"cookie", f"{accounts.cookie(request)}={app.state.guest_session}".encode()))
        request.scope["headers"] = headers
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    return app


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from main import create_app

    if os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_URL"):
        raise SystemExit("This launcher is for local development only.")
    os.environ.update(RENDER="", RENDER_EXTERNAL_URL="", VOYAGER_HTTPS="0", LANGSMITH_TRACING="false")
    parser = argparse.ArgumentParser()
    parser.add_argument("--guest", action="store_true", help="Skip sign-in with a temporary local test account")
    parser.add_argument("--engine", choices=("v5", "assistant"), default="v5")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.guest:
        app = guest_app(args.engine)
    else:
        app = create_app(database=str(root / "voyager-v5-local.db"), accounts=True, engine=args.engine)
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)
