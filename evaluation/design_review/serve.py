"""Local, read-only Voyager design comparison. Run with python evaluation/design_review/serve.py."""
from datetime import date, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

HERE = Path(__file__).resolve().parent
WEB = HERE.parents[1] / "web"
TRIP_ID = "00000000-0000-4000-8000-000000000015"
PAGES = {"home": "index", "discover": "index", "trips": "trips", "plan": "plan",
         "workspace": "index", "login": "login"}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/assets", StaticFiles(directory=WEB / "assets"))


@app.middleware("http")
async def local_only(request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "form-action 'none'; frame-ancestors 'self'; object-src 'none'; base-uri 'none'"
    )
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def comparison():
    return FileResponse(HERE / "compare.html")


@app.get("/review/{name}")
def review_asset(name: str):
    if name not in {"compare.js", "compare.css", "figma.css", "preview.js", "dock.css"}:
        raise HTTPException(404)
    return FileResponse(HERE / name)


@app.get("/view/{design}/{screen}")
def preview(design: str, screen: str):
    if screen not in PAGES or design not in {"current", "figma"}:
        raise HTTPException(404)
    text = (WEB / (PAGES[screen] + ".html")).read_text(encoding="utf-8")
    account = "" if screen == "login" else ' data-account="sample"'
    text = text.replace('<html lang="en">', f'<html lang="en" data-design="{design}" data-screen="{screen}"{account}>')
    style = '<link rel="stylesheet" href="/review/figma.css">' if design == "figma" else ""
    return HTMLResponse(text.replace("</head>", style + '<script defer src="/review/preview.js"></script></head>'))


@app.get("/account/options")
def login_options():
    return {"google": True}


@app.get("/plan/saved")
def saved():
    return []


@app.get("/account/workspace")
def traveler():
    return {"username": "Partha", "owner": False, "revision": 1, "library": {}, "trips": [], "before": None}


def sample():
    start = date.today() + timedelta(days=18)
    return {"id": TRIP_ID, "title": "A weekend in Jaipur", "adults": 2, "child_ages": [],
            "start": start.isoformat(), "end": (start + timedelta(days=2)).isoformat(),
            "destinations": [{"name": "Jaipur, India", "photo": {
                "url": "/assets/places/jaipur.webp", "credit": "/assets/places/credits.html"}}],
            "notes": "", "checklist": []}


@app.get("/api/trips")
def trips():
    return [{**sample(), "items": 8}]


@app.get("/api/trips/" + TRIP_ID)
def trip():
    # The workspace represents the beginning of planning for this destination.
    return {"revision": 1, "trip": sample(), "items": []}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8026, log_level="warning")
