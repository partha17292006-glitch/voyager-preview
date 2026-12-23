"""Replay a chat through the default Voyager engine with isolated storage and simulated travel providers."""
import argparse
import json
import secrets
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from dotenv import load_dotenv
from langchain_core.messages import AIMessage

from config.models import make_model
from core.execution import Executor
from evaluation.benchmark import offline
from evaluation.chat_cases import CHATS, GROUPS, SERVICES
from tools.session import TravelSession


def services(keys):
    return {SERVICES[key] for key in keys}


def assess(turn, data, calls, reports, seen):
    errors = []
    trip = data.get("trip") or {}
    cards = [s for s in data.get("sections", []) if s.get("options") or any(d["visits"] for d in s.get("days", []))]
    plans = (data.get("comparison") or {}).get("plans", [])
    visible = {s["section"] for s in cards}
    if plans:
        visible.update(SERVICES.values())
    options = [o for s in cards for o in s["options"]]
    ids = [o["id"] for o in options]
    completion = data.get("completion") or {}

    def check(condition, reason):
        if not condition:
            errors.append(reason)

    expected = services(turn.calls)
    actual = {name for name, _ in calls}
    check(expected == actual, f"providers {sorted(actual)}, expected {sorted(expected)}")
    requests = [json.dumps([name, args], sort_keys=True, default=str) for name, args in calls]
    check(len(requests) == len(set(requests)), "duplicate provider request")
    check(set(turn.gateways) <= {args.get("arrival_id") for _, args in calls}, "missing expected gateway")
    for name, args in calls:
        if name == "flight":
            for field, param in [("departure_date", "outbound_date"), ("departure_airport", "departure_id"),
                                 ("arrival_airport", "arrival_id"), ("return_date", "return_date")]:
                if trip.get(field):
                    check(trip[field] == args.get(param), f"wrong provider {param}")
    if turn.status:
        check(completion.get("status") == turn.status, f"expected {turn.status}, got {completion.get('status')}")
    if turn.show is not None:
        check(visible == services(turn.show), f"visible {sorted(visible)}, expected {sorted(services(turn.show))}")
    for key, value in turn.facts.items():
        got = trip.get(key)
        if value == "*":
            ok = bool(got)
        elif isinstance(value, str) and isinstance(got, str):
            ok = value.casefold() == got.casefold()
        else:
            ok = value == got
        check(ok, f"{key} expected {value!r}, got {got!r}")
    if turn.count is not None:
        check(len(options) == turn.count, f"expected {turn.count} rows, got {len(options)}")
    check(len(set(ids)) == len(ids), "duplicate displayed item")
    if turn.unseen:
        check(not seen.intersection(ids), "repeated a previously shown option")
    seen.update(ids)
    for key, value in turn.option.items():
        check(options and all(o.get(key) == value for o in options), f"expected {key}={value} on every option")
    if turn.format:
        check(cards and all(s["display_format"] == turn.format for s in cards), f"expected {turn.format}")
    if turn.cheapest:
        prices = [o["price"] for o in options]
        check(prices and None not in prices and prices == sorted(prices), "fares not ordered by price")
    if turn.comparison:
        check(plans, "no combined plans")
    for item in plans:
        if trip.get("budget") and trip.get("budget_mode") == "strict":
            people = trip["adults"] + len(trip["child_ages"]) if trip.get("budget_basis") == "person" else 1
            check(item["high_minor"] <= trip["budget"] * people * 100, "strict budget exceeded")
    if turn.days:
        schedules = [p["days"] for p in plans] or [s["days"] for s in cards if s["section"] == "activity"]
        check(schedules, "missing daily schedule")
        for days in schedules:
            check(len(days) == turn.days, f"expected {turn.days} days")
            visits = [v for day in days for v in day["visits"]]
            check(visits and len({v["activity_id"] for v in visits}) == len(visits), "empty or repeated visits")
            if trip.get("pace") == "relaxed":
                check(all(len(day["visits"]) <= 2 for day in days), "relaxed pace exceeded")
            if turn.fault == "no-hours":
                check(all(v["provisional"] for v in visits), "missing hours presented as confirmed")
            if turn.fault == "late":
                check(days and not days[0]["visits"], "visits after late flight")
    if turn.tool:
        matches = [r.get("data", {}) for name, r in reports if name == turn.tool and r.get("status") == "ok"]
        check(any(all(row.get(k) == v for k, v in turn.result.items()) for row in matches),
              f"missing successful {turn.tool} result {turn.result}")
    reply = data.get("reply", "")
    check(reply.strip() and not reply.startswith(("I couldn't validate", "Only trip fields can be cleared.",
          "I reached the planning limit", "The assistant returned an empty reply")), "unusable reply")
    return list(dict.fromkeys(errors))


def run(chats, *, live=False):
    if live:
        load_dotenv()
    model = make_model(agent=True) if live else Mock()
    if model is None:
        raise SystemExit("Configure a model key before running a live chat.")
    if not live:
        model.bind.return_value = model
        model.bind_tools.return_value = model
    report = dict(mode="live model" if live else "scripted decisions", simulated_travel=True, chats=[])
    original_call, original_finish = Executor.call, TravelSession.finish
    reports, selection = [], {}

    def record(executor, task):
        result = original_call(executor, task)
        reports.append((task.tool, result))
        return result

    def finish(session, answer):
        selection.update(flight=bool(session.flight), hotel=bool(session.hotel))
        return original_finish(session, answer)

    with offline(model=model, engine="planner") as (client, provider), patch("main.datetime") as clock, \
            patch("agents.flight_agent.airport_evidence", return_value=[]), patch.object(Executor, "call", record), \
            patch.object(TravelSession, "finish", finish):
        for case in chats:
            thread = str(uuid4())
            users = ["Bearer " + secrets.token_urlsafe(32) for _ in range(2)]
            seen = [set(), set()]
            rows = []
            report["chats"].append(dict(name=case.name, turns=rows))
            for i, turn in enumerate(case.turns, 1):
                if not live:
                    def respond(messages):
                        review = messages[-1].name == "verified_results"
                        payload = {"answer": "Offline review.", "recommended_plan": 1} if review else turn.decision
                        return AIMessage(content=json.dumps(payload))
                    model.invoke.side_effect = respond
                provider.calls.clear()
                provider.fault = turn.fault
                reports.clear()
                selection.clear()
                clock.now.return_value = datetime.fromisoformat(turn.today)
                response = client.post("/chat/stream", headers={"Authorization": users[turn.separate]},
                    json=dict(thread_id=thread, turn_id=str(uuid4()), prompt=turn.text))
                response.raise_for_status()
                events = [json.loads(line) for line in response.iter_lines()]
                final = events[-1]
                data = final.get("response") or {}
                models = [e for e in events if e.get("kind") == "model" and e.get("status") != "running"]
                errors = assess(turn, data, provider.calls, reports, seen[turn.separate])
                if not turn.locked.items() <= selection.items():
                    errors.append(f"wrong selection state {selection}")
                if final["type"] != "result" or any(e["status"] == "failed" for e in models):
                    errors.append("model or stream failure")
                if not live and any(e["title"] == "Correct plan" for e in models):
                    errors.append("scripted plan rejected")
                rows.append(dict(turn=i, text=turn.text, review=turn.check, reply=data.get("reply"),
                    errors=errors, trip=data.get("trip"), completion=data.get("completion"), selected=selection.copy(),
                    providers=[s for s, _ in provider.calls], tools=[name for name, _ in reports],
                    model_steps=len(models), tokens=sum(e["data"].get("tokens") or 0 for e in models),
                    elapsed_ms=final.get("elapsed_ms"), reasons=[e["data"]["reason"] for e in events
                        if e.get("data", {}).get("reason")]))
                if errors:
                    print(case.name, i, ascii(errors), ascii(rows[-1]["reasons"]), ascii(data.get("reply"))[:160])
                if live and "model or stream failure" in errors:
                    report["stopped"] = "Stopped after a model or stream failure to conserve quota."
                    return report
    return report

def guide():
    lines = ["# Voyager conversation tests", "",
        f"{len(CHATS)} chats · {sum(len(c.turns) for c in CHATS)} traveler messages · {len(GROUPS)} groups", "",
        "Start each numbered chat in a fresh thread. Send messages in order and wait for each reply. "
        "The simulated date is 20 December 2026 unless marked. Provider expectations cover new lookups only. "
        "A dash means no new travel search. Results, prices and outages come from the test fixtures.", "",
        "Use the [runner instructions](README.md) for reproducible checks. Review each reply against the last column, "
        "especially language, advice, unsupported claims and trade-offs. Offline replay tests execution with scripted decisions. "
        "It cannot measure model understanding. This guide is generated from [chat_cases.py](chat_cases.py).", ""]
    for prefix, title in GROUPS.items():
        lines.append(f"- [{title}](#{prefix})")
    num = 0
    for prefix, title in GROUPS.items():
        lines += ["", f'<a id="{prefix}"></a>', "", "## " + title]
        for chat in CHATS:
            if not chat.name.startswith(prefix + "-"):
                continue
            num += 1
            lines += ["", f"### {num}. {chat.title}", "", f"`{chat.name}`", "",
                      "| Turn | Traveler message | New lookups | Expected behavior |", "|---|---|---|---|"]
            for i, turn in enumerate(chat.turns, 1):
                label = [turn.today if turn.today != "2026-12-20" else "",
                         "second account" if turn.separate else "", "fixture " + turn.fault if turn.fault else ""]
                setup = ", ".join(filter(None, label))
                note = f" *({setup})*" if setup else ""
                calls = ", ".join(SERVICES[x] for x in turn.calls) or "—"
                lines.append(f"| {i}{note} | {turn.text} | {calls} | {turn.check} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[c.name for c in CHATS], action="append")
    parser.add_argument("--live", action="store_true", help="Use configured model quota for named chats only.")
    parser.add_argument("--guide", action="store_true", help="Regenerate the manual review guide without running chats.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.guide:
        Path(__file__).with_name("CHAT_SCENARIOS.md").write_text(guide(), encoding="utf-8")
        return
    if args.live and not args.case:
        parser.error("Select at least one --case for live evaluation. This consumes model quota.")
    selected = [c for c in CHATS if not args.case or c.name in args.case]
    report = run(selected, live=args.live)
    rows = [t for c in report["chats"] for t in c["turns"]]
    failed = sum(bool(t["errors"]) for t in rows)
    print(report["mode"], len(report["chats"]), "chats,", len(rows), "turns,", failed,
          "failed automated checks,", sum(t["tokens"] for t in rows), "reported tokens")
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if failed or report.get("stopped"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
