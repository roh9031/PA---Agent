"""The orchestrator's core as a LangGraph state machine: the same steps as pipeline.run_case.

    START -> chart -> extract -> policy_engine -> draft_verify -> packet -> END
                 \\________\\______________\\______________\\-> END   (a step failed)

Each node runs one of run_case's own step functions through pipeline.record_step, so the run
record, the audit trail, the packet and every check are identical; only the control flow is a
LangGraph StateGraph. The edges are fixed: after each node a conditional edge goes to the next
node, or to END when that step failed. No LLM chooses an edge (docs/architecture.md: fixed
workflow, LLM only inside steps). The worker uses it with `--graph`:

    python -m agent.orchestrator serve --graph ...      # or run --graph

`python -m agent.orchestrator graph` prints the graph as Mermaid.
"""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Callable
from functools import partial
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from agent.orchestrator import pipeline
from agent.orchestrator.pipeline import CaseRequest, ChartSource, Clients, Run, StepFailed

# node name, the step name in the run record (as run_case writes it), the state key it fills
NODES = (("chart", "chart", "chart"),
         ("extract", "extract", "extraction"),
         ("policy_engine", "policy engine", "engine"),
         ("draft_verify", "draft + verify", "draft"),
         ("packet", "packet", "packet"))


class CaseState(TypedDict, total=False):
    chart: Any          # agent.extraction.chart.Chart
    extraction: dict
    engine: dict
    draft: Any          # agent.drafting.drafter.Draft
    packet: dict
    failed: str         # the step that stopped the run


def build_graph(request: CaseRequest, charts: ChartSource, clients: Clients, policy: dict,
                run: Run, on_step: Callable[[str, object], None] | None = None,
                feedback: str | None = None):
    """The compiled graph for one case. Nodes record their step on `run`."""
    step = partial(pipeline.record_step, run, clients, on_step)
    work = {
        "chart": lambda s: pipeline._chart(request, charts),
        "extract": lambda s: pipeline._extract(s["chart"], clients),
        "policy_engine": lambda s: pipeline._evaluate(policy, s["extraction"], s["chart"],
                                                      request),
        "draft_verify": lambda s: pipeline._draft(s["chart"], s["extraction"], s["engine"],
                                                  policy, clients, feedback),
        "packet": lambda s: pipeline._packet(request, s["chart"], s["extraction"], s["engine"],
                                             s["draft"], policy, clients),
    }

    def node(name: str, step_name: str, key: str):
        def run_node(state: CaseState) -> dict:
            try:
                return {key: step(step_name, lambda: work[name](state))}
            except StepFailed:
                return {"failed": step_name}
        return run_node

    def route(state: CaseState) -> str:
        return "stop" if state.get("failed") else "next"

    g = StateGraph(CaseState)
    for name, step_name, key in NODES:
        g.add_node(name, node(name, step_name, key))
    g.add_edge(START, NODES[0][0])
    for (a, _, _), (b, _, _) in itertools.pairwise(NODES):
        g.add_conditional_edges(a, route, {"next": b, "stop": END})
    g.add_edge(NODES[-1][0], END)
    return g.compile()


def run_case_graph(request: CaseRequest, charts: ChartSource, clients: Clients,
                   policy: dict | None = None,
                   on_step: Callable[[str, object], None] | None = None,
                   feedback: str | None = None) -> Run:
    """pipeline.run_case, run as a LangGraph graph: same arguments, same Run."""
    from mcp_servers.payer_policy.integrity import load_policy
    policy = policy or load_policy(pipeline.POLICY_PATH)
    run = Run(request)
    graph = build_graph(request, charts, clients, policy, run, on_step, feedback)
    with _no_tracing():
        final = graph.invoke({})
    run.extraction, run.engine = final.get("extraction"), final.get("engine")
    run.packet = final.get("packet")
    return run


def _no_tracing():
    """LangSmith tracing off for the run, whatever the environment says (LANGSMITH_TRACING,
    LANGCHAIN_TRACING_V2): the graph state holds the chart, notes and quotes, which are not
    de-identified (the de-ID gateway covers model calls only), so it must never leave the machine."""
    try:
        from langsmith import tracing_context
    except ImportError:  # langsmith not installed: nothing can trace
        return contextlib.nullcontext()
    return tracing_context(enabled=False)


def mermaid() -> str:
    """The graph's shape as Mermaid (no case needed: the nodes are never run)."""
    blank = CaseRequest("mri-0000", "Patient/x", "ServiceRequest/x")
    return build_graph(blank, None, None, {}, Run(blank)).get_graph().draw_mermaid()
