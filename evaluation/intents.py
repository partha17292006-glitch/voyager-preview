"""Opt-in model routing check. Only bundled synthetic prompts leave this process."""
import argparse
import json
import time
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage

from agents.router import interpret
from evaluation.scenarios import TODAY, scenarios
from config.models import make_model


class Usage(BaseCallbackHandler):
    def __init__(self):
        self.tokens = 0

    def on_llm_end(self, response, **kwargs):
        for group in response.generations:
            for generation in group:
                usage = getattr(generation.message, "usage_metadata", None) or {}
                self.tokens += usage.get("total_tokens", 0)


def main():
    cases = list(scenarios())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=4)
    parser.add_argument("--interval", type=float, default=35, help="Seconds between model calls")
    parser.add_argument("--output", type=Path, default=Path("evaluation/latest.json"))
    args = parser.parse_args()
    if not 1 <= args.limit <= len(cases) or args.interval < 0:
        parser.error(f"Choose 1 to {len(cases)} cases and a nonnegative interval")
    load_dotenv()
    model = make_model()
    if model is None:
        parser.error("Configure a model API key first.")
    usage = Usage()
    model.callbacks = [usage]
    rows = []
    for case in cases[:args.limit]:
        if rows:
            time.sleep(args.interval)
        started = time.perf_counter()
        before = usage.tokens
        row = dict(case=case.name, expected=case.sections, correct=False)
        try:
            update = interpret({"today": str(TODAY), "messages": [HumanMessage(content=case.prompt)]}, model)
            row.update(action=update.action, actual=update.sections,
                       correct=update.action == "search" and set(update.sections) == set(case.sections))
        except Exception as exc:
            # Never log raw exceptions which may contain request data or credentials.
            row["error"] = type(exc).__name__
        row.update(ms=round((time.perf_counter()-started)*1000), tokens=usage.tokens-before)
        rows.append(row)
        print(json.dumps(row), flush=True)
        if "error" in row:
            break
    correct = sum(r["correct"] for r in rows)
    complete = len(rows) == len(cases) and not any("error" in r for r in rows)
    result = dict(model=model.model_name, date_context=str(TODAY), corpus=len(cases), requested=args.limit,
                  attempted=len(rows), correct=correct, reported_tokens=usage.tokens,
                  acceptance=(correct/len(cases) >= .95) if complete else None, results=rows)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return int(any("error" in r for r in rows) or result["acceptance"] is False)


if __name__ == "__main__":
    raise SystemExit(main())
