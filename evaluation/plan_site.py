"""Run the real app with simulated flights, hotels and places, to try Plan My Trip without spending searches.

python -m evaluation.plan_site [--script] [--port N]
--script uses the fake AI and needs no key. Without it the model in .env is used. --port 0 picks a free port.
Accounts are off and the database is in memory, so chatbot.db is never opened.
"""
import argparse
import os
import socket
import sys

import uvicorn
from dotenv import load_dotenv
from fastapi import Request, Response

from config.models import make_model
from evaluation.finder_fixtures import simulated_finder
from evaluation.plan_fixtures import HOTELS, PLACES, Script, simulated
from evaluation.travel_fixtures import TRY, simulated_travel

HOST = "127.0.0.1"
CITIES = [city for city in PLACES if city in HOTELS]
WORKS = (f"Cities that work: from Delhi to {', '.join(CITIES[:-1])} or {CITIES[-1]}, on any dates the form accepts."
         "\nDubai has two airports, so enter DXB as its airport code.")
INTRO = "Flights, hotels, places and prices here are SIMULATED. Nothing is searched.\n" + WORKS
BANNER = ('<p class="notice warning">This is a practice page. Its flights and hotels are simulated, '
          "so do not book from it. " + WORKS.replace("\n", " ") + "</p>")

TRAVEL_BANNER = ('<p class="notice warning">This is a practice page. Its places, trains, flights and roads are '
                 "invented, so do not book from it. " + TRY + "</p>")


def listen(port):
    sock = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows would otherwise share a port another program holds
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind((HOST, port))
        sock.listen()  # so a browser can connect as soon as the address is printed
    except OSError:
        sys.exit(f"Port {port} is already in use. Choose another with --port, or --port 0 for any free one.")
    return sock


def model(scripted):
    if scripted:
        # The fake AI needs no key, so .env is not read at all.
        os.environ.update(PYTHON_DOTENV_DISABLED="1", VOYAGER_PROVIDER="openai")
        return Script()
    load_dotenv()
    if not (chat_model := make_model(agent=True)):
        sys.exit("No model key is set. Use --script to run without a key.")
    return chat_model


def add_banner(app):
    """Only this practice site says so on the page. The real page is served unchanged."""
    @app.middleware("http")
    async def banner(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/plan" or response.status_code != 200:
            return response
        page = b"".join([part async for part in response.body_iterator])
        headers = {name: value for name, value in response.headers.items() if name != "content-length"}
        heading = b"<h1>Plan my trip</h1>"
        return Response(page.replace(heading, heading + BANNER.encode(), 1), headers=headers)


def add_travel_banner(app):
    @app.middleware("http")
    async def banner(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/travel" or response.status_code != 200:
            return response
        page = b"".join([part async for part in response.body_iterator])
        headers = {name: value for name, value in response.headers.items() if name != "content-length"}
        return Response(page.replace(b"</h1>", b"</h1>" + TRAVEL_BANNER.encode(), 1), headers=headers)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--script", action="store_true", help="use the fake AI")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    sock = listen(args.port)
    chat_model = model(args.script)
    for name in ("RENDER", "RENDER_EXTERNAL_URL", "VOYAGER_HTTPS"):  # hosting would force accounts on
        os.environ[name] = ""
    with simulated(), simulated_travel(), simulated_finder():
        from main import create_app
        app = create_app(model=chat_model, database=":memory:", accounts=False, engine="legacy")
        add_banner(app)
        add_travel_banner(app)
        print(f"{INTRO}\nOpen http://{HOST}:{sock.getsockname()[1]}/plan  (Ctrl+C to stop)", flush=True)
        print(f"Route planner, all invented: http://{HOST}:{sock.getsockname()[1]}/travel\n{TRY}", flush=True)
        print(f"Hotels, all invented: http://{HOST}:{sock.getsockname()[1]}/hotels", flush=True)
        print(f"Itinerary, all invented: http://{HOST}:{sock.getsockname()[1]}/itinerary", flush=True)
        uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])


if __name__ == "__main__":
    main()
