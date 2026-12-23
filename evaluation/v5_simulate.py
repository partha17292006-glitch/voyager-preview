"""Simulated travelers with hidden goals chat with the v5 engine. Finds failures nobody thought to script.

A second model plays the traveler: it knows a goal, reveals it naturally, makes the scripted correction and
says DONE when satisfied. Travel providers are simulated, so only model quota is used. The clock is fixed at
Saturday 19 December 2026, so goals use January 2027 dates.

    python -m evaluation.v5_simulate [--only NAME ...] [--turns 6] [--pause 20]
"""
import argparse
import secrets
from dataclasses import dataclass, field
from time import sleep
from uuid import uuid4

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from config.models import make_model
from evaluation.benchmark import offline


@dataclass
class Scenario:
    name: str
    goal: str  # what the traveler wants, in plain words
    expect: dict  # trip plan values that must hold at the end
    style: str = "Plain, casual English."
    twist: str = ""  # a correction or change of mind to make during the chat
    notes_about: str = ""  # a word that must survive in notes or preferences


SCENARIOS = [
    Scenario("flight_only", "A one-way flight from Delhi to Mumbai on 9 January 2027 for yourself only. "
             "You do not want hotels or sightseeing.",
             dict(scope=["flight"], origin="delhi", destination="mumbai", departure_date="2027-01-09", adults=1,
                  journey="one way")),
    Scenario("hinglish_hotel", "A hotel in Goa for 2 adults, checking in 5 January 2027 for 3 nights.",
             dict(scope=["hotel"], destination="goa", check_in="2027-01-05", check_out="2027-01-08", adults=2),
             style="Hinglish (Hindi words in Latin script mixed with English), short messages."),
    Scenario("typos", "A flight from Bangalore to Kolkata on 12 January 2027 for 2 adults, one way.",
             dict(scope=["flight"], departure_date="2027-01-12", adults=2),
             style="Hurried, with spelling mistakes in city names, like 'banglore' and 'kolkatta'."),
    Scenario("wrong_destination", "A complete trip (flights, hotel and things to do) from Delhi, 9 to 12 January "
             "2027, 2 adults, budget 60000 rupees total, you love history.",
             dict(scope=["flight", "hotel", "activity"], destination="udaipur", departure_date="2027-01-09",
                  check_out="2027-01-12", adults=2, budget=60000),
             twist="Say Jaipur at first. After the assistant searches or shows a plan, say sorry, the destination "
                   "should be Udaipur and everything else stays the same."),
    Scenario("date_change", "A flight from Mumbai to Goa for 1 adult, one way.",
             dict(scope=["flight"], departure_date="2027-01-16", adults=1),
             twist="First ask for 15 January 2027. Once flights are shown, change the date to 16 January."),
    Scenario("relative_date", "A hotel in Shimla for 2 adults for 2 nights, checking in next Friday.",
             dict(scope=["hotel"], destination="shimla", check_in="2026-12-25", check_out="2026-12-27", adults=2),
             twist="Say 'next Friday', never the calendar date. If asked which Friday, say the coming one."),
    Scenario("undecided", "A beach holiday in India in January for 2 adults and 2 children aged 8 and 5. You only "
             "want a hotel, checking in 10 January 2027 for 3 nights. You have not picked a place.",
             dict(scope=["hotel"], destination="goa", check_in="2027-01-10", adults=2, child_ages=[8, 5]),
             twist="Start without a destination. If Goa is suggested choose it, otherwise say Goa."),
    Scenario("international", "A one-way flight from Mumbai to Bali on 20 January 2027 for 2 adults.",
             dict(scope=["flight"], destination_airport="DPS", departure_date="2027-01-20", adults=2,
                  journey="one way")),
    Scenario("london_airport", "A one-way flight from Delhi to London on 3 February 2027 for 1 adult.",
             dict(scope=["flight"], destination_airport="LHR", departure_date="2027-02-03", adults=1),
             twist="If asked which London airport, say Heathrow."),
    Scenario("scope_grows", "Flights from Delhi to Goa on 9 January 2027 for 2 adults.",
             dict(scope=["flight", "hotel"], departure_date="2027-01-09", check_out="2027-01-12", adults=2),
             twist="Ask only for flights first. After flights are shown, also ask for a hotel for 3 nights."),
    Scenario("train_back", "A flight from Delhi to Goa on 9 January 2027 and a hotel for 3 nights, 2 adults. "
             "You will take the train back, so you need no return flight.",
             dict(scope=["flight", "hotel"], journey="one way", check_out="2027-01-12", adults=2)),
    Scenario("preference", "A one-way flight from Delhi to Chennai on 14 January 2027 for 1 adult.",
             dict(scope=["flight"], departure_date="2027-01-14", adults=1),
             twist="In your first message mention that you hate early morning flights.", notes_about="early"),
    Scenario("per_person_budget", "A complete trip from Delhi to Udaipur, 9 to 12 January 2027, 2 adults, "
             "budget 30k per person.",
             dict(scope=["flight", "hotel", "activity"], budget=30000, budget_basis="person", adults=2)),
]

TRAVELER = """You are role-playing a traveler chatting with a trip-planning assistant.
Your goal: {goal}
Style: {style}
{twist}
Rules: write only your next message, under 40 words. Reveal details naturally, mostly when asked.
Never invent new requirements. When the assistant has shown what you asked for and nothing is left to correct,
reply with exactly DONE."""


def traveler_turn(model, scenario, transcript):
    messages = [SystemMessage(content=TRAVELER.format(goal=scenario.goal, style=scenario.style,
                                                      twist=("Plan: " + scenario.twist) if scenario.twist else ""))]
    # Roles are swapped: the assistant's replies are what the traveler model reads.
    messages.append(HumanMessage(content="Assistant: Hi! How can I help with your travel plans?"))
    for speaker, text in transcript:
        cls = AIMessage if speaker == "traveler" else HumanMessage
        messages.append(cls(content=text if speaker == "traveler" else "Assistant: " + text))
    for attempt in range(3):
        try:
            return model.invoke(messages).content.strip()
        except Exception as exc:  # Free tiers return 429 for per-minute limits. Wait once the window resets.
            if "429" not in str(exc) or attempt == 2:
                raise
            sleep(65)


def compare(expect, plan, notes_about):
    brief = (plan or {}).get("brief", {})
    found = {"scope": (plan or {}).get("scope", []), **brief}
    misses = []
    for key, want in expect.items():
        got = found.get(key)
        if key == "scope":
            ok = sorted(got or []) == sorted(want)
        elif isinstance(want, str) and key in ("origin", "destination"):
            ok = isinstance(got, str) and want in got.casefold()
        else:
            ok = got == want
        if not ok:
            misses.append(f"{key}: wanted {want!r}, got {got!r}")
    if notes_about:
        kept = " ".join(str(brief.get(k) or "") for k in ("notes", "flight_preferences", "departure_window"))
        if notes_about not in kept.casefold():
            misses.append(f"preference about '{notes_about}' was not saved")
    return misses


def simulate(client, traveler, scenario, turns, pause):
    headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}
    thread, transcript, plan, cautions = str(uuid4()), [], None, 0
    for _ in range(turns):
        message = traveler_turn(traveler, scenario, transcript)
        if message.upper().startswith("DONE"):
            break
        transcript.append(("traveler", message))
        sleep(pause)
        response = client.post("/chat", headers=headers,
                               json=dict(thread_id=thread, turn_id=str(uuid4()), prompt=message))
        if response.status_code != 200:
            transcript.append(("assistant", f"[HTTP {response.status_code}]"))
            break
        data = response.json()
        plan = data.get("trip_plan") or plan
        cautions += "I couldn't match" in data["reply"]
        transcript.append(("assistant", data["reply"]))
        sleep(pause)
    misses = compare(scenario.expect, plan, scenario.notes_about)
    if cautions:
        misses.append(f"{cautions} replies stated unverified amounts")
    return misses, transcript


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", choices=[s.name for s in SCENARIOS])
    parser.add_argument("--turns", type=int, default=6)
    parser.add_argument("--pause", type=float, default=20, help="Seconds between model calls, for per-minute limits.")
    parser.add_argument("--show", action="store_true", help="Print every transcript, not only failures.")
    args = parser.parse_args()
    load_dotenv()
    agent, traveler = make_model(agent=True), make_model()
    if agent is None or traveler is None:
        raise SystemExit("Configure a model key first.")
    chosen = [s for s in SCENARIOS if not args.only or s.name in args.only]
    passed = 0
    with offline(model=agent, engine="v5") as (client, _):
        for scenario in chosen:
            try:
                misses, transcript = simulate(client, traveler, scenario, args.turns, args.pause)
            except Exception as exc:  # A rate limit or outage should not hide the other results.
                detail = str(exc).split("organization")[-1][-400:]  # skip the account ID
                misses, transcript = [f"stopped: {type(exc).__name__}: {detail}"], []
            passed += not misses
            print(f"\n{'PASS' if not misses else 'FAIL'}  {scenario.name}")
            for miss in misses:
                print("   -", miss)
            if misses or args.show:
                for speaker, text in transcript:
                    print(f"   {speaker:>9}: {text[:300]}")
    print(f"\n{passed} of {len(chosen)} scenarios passed.")
