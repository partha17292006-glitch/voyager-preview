"""A bounded LangGraph loop, invoked once per natural-language turn."""
from langgraph.graph import END, START, StateGraph

from core.registry import Registry
from core.state import Run
from core.supervisor import decide


def build_supervisor(model, registry: Registry):
    # The supervisor can issue a search and a dependent display in a single batch.
    definitions = registry.definitions
    bound = model.bind_tools(definitions) if definitions else model
    closing = model.bind_tools(definitions, tool_choice="none") if definitions and registry.always_answers else None

    def supervise(run: Run):
        return decide(bound, run, closing=closing)

    def execute(run: Run):
        messages = run["messages"]
        results, cache = registry.execute(messages[-1].tool_calls, run["context"], run.get("cache", {}), run["rounds"])
        return {"messages": [*messages, *results], "cache": cache}

    graph = StateGraph(Run)
    graph.add_node("supervisor", supervise)
    graph.add_node("execute_tools", execute)
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", lambda run: END if run.get("answer") else "execute_tools")
    graph.add_edge("execute_tools", "supervisor")
    return graph.compile(checkpointer=False)
