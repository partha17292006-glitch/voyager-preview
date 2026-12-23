"""Replay short conversations on the v5 engine with the configured model and simulated travel providers.

python -m evaluation.v5_chat [--case flight|stay|trip|vague] uses model quota only.
"""
import argparse
import json
import secrets
from time import perf_counter, sleep
from uuid import uuid4

from dotenv import load_dotenv

from config.models import make_model
from evaluation.benchmark import offline

CASES = {
    "flight": ["i need a flight from delhi to jaipur", "9 jan 2027, only me", "which is the cheapest nonstop?",
               "also add a hotel for 3 nights"],
    "stay": ["hotel chahiye goa mein 2 logon ke liye", "5 january 2027 se 3 raat"],
    "trip": ["plan a complete trip from Delhi to Jaipur, 9 to 12 January 2027, 2 adults, we love art, budget 60000 total",
             "looks good, but skip the market in the itinerary"],
    "vague": ["i want to go somewhere cool in january with my wife, 5 days", "jaipur sounds nice. from delhi on 9 jan"],
}


def run(client, provider, prompts, pause):
    headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
    thread = str(uuid4())
    for index, prompt in enumerate(prompts):
        if index:
            sleep(pause)
        provider.calls.clear()
        started = perf_counter()
        with client.stream("POST", "/chat/stream", headers=headers,
                           json=dict(thread_id=thread, turn_id=str(uuid4()), prompt=prompt)) as response:
            frames = [json.loads(line) for line in response.iter_lines() if line]
        steps = [f for f in frames if f["type"] == "step" and f["status"] != "running"]
        rounds = [f for f in steps if f["kind"] == "model"]
        tools = [(f["title"], f["status"], f["data"].get("reason")) for f in steps if f["kind"] == "tool"]
        print(f"\nTRAVELER: {prompt}")
        print(f"  {perf_counter() - started:.1f}s | model rounds {len(rounds)} | "
              f"tokens {sum(f['data'].get('tokens') or 0 for f in rounds)} | searches {[c[0] for c in provider.calls]}")
        print("  tools:", tools)
        final = frames[-1]
        if final["type"] != "result":
            print("  FAILED:", final.get("detail"))
            return
        data = final["response"]
        plan = data.get("trip_plan") or {}
        print("  cards:", [(s["section"], len(s["options"])) for s in data["sections"]], "comparison:", bool(data["comparison"]))
        print("  scope:", plan.get("scope"), "brief:", plan.get("brief"), "missing:", plan.get("missing"))
        print("VOYAGER:", data["reply"][:900])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--pause", type=float, default=35, help="Seconds between turns, for per-minute token limits.")
    args = parser.parse_args()
    load_dotenv()
    model = make_model(agent=True)
    if model is None:
        raise SystemExit("Configure a model key first.")
    with offline(model=model, engine="v5") as (client, provider):
        for name in [args.case] if args.case else CASES:
            print(f"\n===== {name} =====")
            run(client, provider, CASES[name], args.pause)
