"""Run the offline acceptance suite with python -m evaluation."""
import argparse
import json
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import median

from evaluation.benchmark import exercise, offline
from evaluation.scenarios import FULL, TODAY, scenarios


def run():
    rows = []
    with offline() as (client, provider):
        for case in scenarios():
            mode = "full" if case.sections == FULL else case.sections[0]
            row = dict(case=case.name, mode=mode, ms=[])
            try:
                exercise(client, provider, case, row)
            except Exception as exc:
                row["failure"] = f"{type(exc).__name__} {exc}"
                print(case.name, row["failure"])
            row["simulated_calls"] = dict(Counter(k for k, _ in provider.calls))
            rows.append(row)
    latencies = sorted(ms for row in rows for ms in row["ms"])
    summary = dict(date_context=str(TODAY), cases=len(rows), passed=sum("failure" not in row for row in rows),
                   modes=dict(Counter(row["mode"] for row in rows)), turns=len(latencies),
                   median_ms=round(median(latencies), 1), p95_ms=latencies[ceil(len(latencies)*.95)-1],
                   simulated_calls={k: sum(row["simulated_calls"].get(k, 0) for row in rows) for k in FULL},
                   live_calls=0, intent_accuracy=None)
    print(json.dumps(summary, indent=2))
    return dict(summary=summary, results=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional JSON report")
    args = parser.parse_args()
    result = run()
    if args.output:
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(int(result["summary"]["passed"] != result["summary"]["cases"]))
