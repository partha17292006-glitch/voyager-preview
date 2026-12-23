"""Isolated native-tool demonstration. Run offline by default or use --live for a synthetic model check."""
import argparse
import json
import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel
from typing import Literal

from core.registry import Registry, Tool
from main import create_app


class SignalInput(BaseModel):
    channel: Literal["north", "south"]


class SignalOutput(BaseModel):
    reading: int


def demo_registry():
    def read_signal(args, context):
        return SignalOutput(reading={"north": 31, "south": 16}[args.channel])

    return Registry([Tool("read_test_signal", "Read one synthetic test channel. Only for this isolated demo.",
                          SignalInput, SignalOutput, read_signal, ("channel", "reading"), parallel_safe=True)])


class ScriptedModel:
    """Protocol fixture. Only --live evaluates real model decisions."""
    def bind_tools(self, definitions):
        self.definitions = definitions
        return self

    def invoke(self, messages):
        if isinstance(messages[-1], ToolMessage):
            total = sum(json.loads(m.content)["reading"] for m in messages if isinstance(m, ToolMessage))
            return AIMessage(content=f"The two test readings total {total}.")
        return AIMessage(content="", tool_calls=[
            {"id": key, "name":"read_test_signal", "args":{"channel": key}} for key in ("north", "south")
        ])


def run(live=False):
    app = create_app(model=None if live else ScriptedModel(), engine="agent", registry=demo_registry(), database=":memory:")
    prompt = ("Test the tool interface. Call read_test_signal for north and south, then report the sum "
              "of the two readings as an integer. Never guess the readings.")
    with TestClient(app) as client:
        response = client.post("/chat/stream", headers={"Authorization":"Bearer "+secrets.token_urlsafe(32)},
                               json={"turn_id":str(uuid4()), "thread_id":str(uuid4()), "prompt":prompt})
        response.raise_for_status()
        events = [json.loads(line) for line in response.iter_lines()]
    for event in events[1:-1]:
        print(event["title"], event["status"], event["data"])
    if events[-1]["type"] != "result":
        raise SystemExit(events[-1]["detail"])
    reply = events[-1]["response"]["reply"]
    print(reply)
    readings = {e["data"]["result"]["reading"] for e in events if e.get("kind") == "tool" and e["status"] == "done"}
    if readings != {16, 31} or "47" not in reply:
        raise SystemExit("The demonstration did not complete both calls and the final answer.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use the configured model and quota")
    run(parser.parse_args().live)
