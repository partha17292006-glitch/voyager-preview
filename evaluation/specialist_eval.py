"""Compare the two chat engines on the same four-date trip with simulated travel APIs.

Default model calls are scripted. --live-model uses the configured model and consumes
quota. Only the built-in synthetic requests and fixture results are sent to it.
"""
import argparse
from datetime import datetime
import json
import secrets
from unittest.mock import patch
from uuid import uuid4

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, ToolMessage

from config.models import make_model
from evaluation.benchmark import offline

DATES = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"]
CASES = {
    "original": "i wanna go from bhubneshwar to delhi with my friend. we can travel anywhere between 7 to 10 days "
                "from now. find the cheapest economy flights across all these dates. prefer nonstop but if connecting "
                "flights save more than 2000 per person i can consider them.",
    "explicit": "Compare BBI to DEL economy for two adults, 29 December 2026 through 1 January 2027 inclusive. "
                "Only consider a connection if it saves more than INR 2000 each.",
    "mixed": "BBI se DEL do adults economy ke liye 7 se 10 din baad ka sabse sasta flight batao. Direct pasand "
             "hai, connecting tabhi jab har person ka 2000 rupees se zyada bache.",
}


class Scripted:
    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        if isinstance(messages[-1], ToolMessage):
            return AIMessage(content="Compare the four verified fares. Connections miss the savings threshold.")
        flight = dict(origin="BBI", destination="DEL", departure_dates=DATES, adults=2, cabin="economy", lowest_fare=True)
        if "flight specialist" in messages[0].content.splitlines()[0]:
            name, args = "search_flights", dict(flight, savings_per_person=2000)
        elif "travel_tool" in messages[0].content:
            name, args = "travel_tool", {"flight_task": CASES["explicit"]}
        else:
            name, args = "search_travel", {"requests": [dict(flight, service="flight")]}
        return AIMessage(content="", tool_calls=[dict(id=str(uuid4()), name=name, args=args)])


def evaluate(engine, case, live=False):
    model = make_model(agent=True) if live else Scripted()
    if model is None:
        raise ValueError("The configured provider has no model key.")
    with offline(model=model, engine=engine) as (client, provider), patch("main.datetime") as clock:
        clock.now.return_value = datetime(2026, 12, 22, 12)
        response = client.post("/chat/stream", headers={"Authorization": "Bearer " + secrets.token_urlsafe(32)},
                               json=dict(thread_id=str(uuid4()), turn_id=str(uuid4()), prompt=CASES[case]))
        response.raise_for_status()
        events = [json.loads(line) for line in response.iter_lines()]
    quotes = [p for kind, p in provider.calls if kind == "flight"]
    rounds = [e for e in events if e.get("kind") == "model" and e["status"] != "running"]
    attempts = sum(e.get("kind") == "model_attempt" and e["status"] == "running" for e in events)
    final = events[-1].get("response", {})
    complete = final.get("completion", {}).get("status") == "complete"
    passed = (complete and len(provider.calls) == 4 and sorted(p["outbound_date"] for p in quotes) == DATES
              and all(p["departure_id"] == "BBI" and p["arrival_id"] == "DEL" and p["adults"] == 2
                      and p.get("travel_class") == 1 and not p.get("stops") for p in quotes))
    return dict(engine=engine, case=case, model="live" if live else "scripted", search_passed=passed,
                model_rounds=len(rounds), attempts=attempts or None, provider_calls=len(provider.calls),
                tokens=sum(e["data"].get("tokens") or 0 for e in rounds) or None,
                elapsed_ms=events[-1]["elapsed_ms"], reply=final.get("reply"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-model", action="store_true")
    parser.add_argument("--case", choices=CASES, default="original")
    parser.add_argument("--engine", choices=("agent", "specialists", "both"), default="both")
    args = parser.parse_args()
    load_dotenv()
    for engine in (("agent", "specialists") if args.engine == "both" else (args.engine,)):
        print(json.dumps(evaluate(engine, args.case, args.live_model)))
