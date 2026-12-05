"""The LangGraph version of the orchestrator core (agent/orchestrator/graph.py) runs the same steps
as pipeline.run_case and gives the same Run: same packet, same step record, same stops."""

import itertools
import json
import os
import pathlib
import re
from argparse import Namespace
from datetime import date

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("agent.criteria.engine")

from agent.drafting.plan import make_plan
from agent.llm.client import FakeProvider, LLMClient
from agent.orchestrator import pipeline
from agent.orchestrator.__main__ import make_runner
from agent.orchestrator.graph import NODES, mermaid, run_case_graph
from agent.orchestrator.pipeline import CaseRequest, Clients, from_bundle_files, run_case

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILT = pathlib.Path(os.environ.get("PA_BUILT_DIR") or ROOT / "data" / "synthea" / "built")
needs_built = pytest.mark.skipif(not (BUILT / "mri-0001.json").exists(),
                                 reason="built bundles are local only")


def _clients(holder):
    def drafter(system, prompt, schema):
        plan = make_plan(holder["engine"], holder["policy"], holder["facts"])
        out = []
        for point in plan.points():
            for fact in point.facts:
                if len(out) < 3 and fact.get("quote"):
                    q = fact["quote"].strip().rstrip(".").replace('"', "")
                    out.append({"text": f"The chart records: {q}.", "facts": [fact["fact_id"]]})
        return {"sentences": out}

    def verifier(system, prompt, schema):
        ns = [int(n) for n in re.findall(r"^Sentence (\d+):", prompt, re.MULTILINE)]
        return {"sentences": [{"n": n, "supported": True, "issue": ""} for n in ns]}

    return Clients(LLMClient("extractor", FakeProvider({"facts": []}), "fake"),
                   LLMClient("drafter", FakeProvider(drafter), "fake-drafter"),
                   LLMClient("verifier", FakeProvider(verifier), "fake-verifier"))


def _spy_engine(monkeypatch, holder):
    real = pipeline._evaluate

    def spy(policy, ext, chart, request):  # the fake drafter needs the engine's plan
        engine, detail = real(policy, ext, chart, request)
        holder.update(engine=engine, policy=policy, facts=ext["facts"])
        return engine, detail
    monkeypatch.setattr(pipeline, "_evaluate", spy)


def _request(order=None):
    bundle = json.loads((BUILT / "mri-0001.json").read_text(encoding="utf-8"))
    res = [e["resource"] for e in bundle["entry"]]
    pid = next(r["id"] for r in res if r["resourceType"] == "Patient")
    sr = next(r["id"] for r in res if r["resourceType"] == "ServiceRequest"
              and "mri-0001" in json.dumps(r.get("meta", {})))
    return CaseRequest("mri-0001", f"Patient/{pid}", order or f"ServiceRequest/{sr}",
                       date(2026, 3, 2))


def _steps(run):  # the record without timings
    return [(s["step"], s["ok"], s["detail"], s["model_calls"]) for s in run.steps]


def test_the_graph_is_the_fixed_order_and_every_step_can_only_go_on_or_stop():
    text = mermaid()
    names = [n for n, _, _ in NODES]
    assert names == ["chart", "extract", "policy_engine", "draft_verify", "packet"]
    assert "__start__ --> chart" in text and "packet --> __end__" in text
    for a, b in itertools.pairwise(names):
        assert f"{a} -. &nbsp;next&nbsp; .-> {b}" in text
        assert f"{a} -. &nbsp;stop&nbsp; .-> __end__" in text
    assert [s for _, s, _ in NODES] == ["chart", "extract", "policy engine", "draft + verify",
                                        "packet"]  # the step names run_case records


def test_a_chart_that_cannot_be_read_stops_the_graph_at_the_chart_like_run_case():
    request = CaseRequest("mri-0001", "Patient/x", "ServiceRequest/x", date(2026, 3, 2))

    def unreachable(r):
        raise ConnectionError("EHR down")
    plain, graph = (fn(request, unreachable, _clients({})) for fn in (run_case, run_case_graph))
    assert graph.packet is None and not graph.ok
    assert _steps(graph) == _steps(plain) and [s[0] for s in _steps(graph)] == ["chart"]
    assert "EHR down" in graph.steps[0]["detail"]


@needs_built
def test_the_graph_gives_the_same_packet_and_record_as_run_case(monkeypatch):
    holder = {}
    _spy_engine(monkeypatch, holder)
    seen = {"plain": [], "graph": []}
    plain = run_case(_request(), from_bundle_files(BUILT), _clients(holder),
                     on_step=lambda n, o: seen["plain"].append(n))
    graph = run_case_graph(_request(), from_bundle_files(BUILT), _clients(holder),
                           on_step=lambda n, o: seen["graph"].append(n))
    assert graph.ok, graph.steps
    assert json.dumps(graph.packet, sort_keys=True) == json.dumps(plain.packet, sort_keys=True)
    assert _steps(graph) == _steps(plain) and seen["graph"] == seen["plain"]
    assert graph.engine == plain.engine and graph.extraction == plain.extraction
    assert graph.record()["decision"] == plain.record()["decision"]


@needs_built
def test_the_graph_redrafts_a_returned_case_with_the_nurses_comment(monkeypatch):
    holder = {}
    _spy_engine(monkeypatch, holder)
    clients = _clients(holder)
    comment = "Please put the physical therapy course first."
    run = run_case_graph(_request(), from_bundle_files(BUILT), clients, feedback=comment)
    assert comment in " ".join(p for _, p in clients.drafter.provider.prompts)
    assert comment not in " ".join(p for _, p in clients.verifier.provider.prompts)
    draft = next(s for s in run.steps if s["step"] == "draft + verify")
    assert "redrafted with the nurse's comment" in draft["detail"] and run.ok


@needs_built
def test_an_order_not_in_the_chart_stops_the_graph_at_the_engine():
    request = _request(order="ServiceRequest/not-this-one")
    graph = run_case_graph(request, from_bundle_files(BUILT), _clients({}))
    plain = run_case(request, from_bundle_files(BUILT), _clients({}))
    assert graph.packet is None and _steps(graph) == _steps(plain)
    assert graph.steps[-1]["step"] == "policy engine" and "not-this-one" in graph.steps[-1]["detail"]


def test_graph_on_the_command_line_selects_the_langgraph_runner():
    assert make_runner(Namespace(graph=True)) is run_case_graph
    assert make_runner(Namespace(graph=False)) is None  # the worker's default: run_case


def test_langsmith_tracing_is_off_during_a_run_even_if_the_environment_turns_it_on(monkeypatch):
    ls = pytest.importorskip("langsmith")
    from langsmith.run_helpers import get_tracing_context
    from langsmith.utils import tracing_is_enabled
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    seen = []

    def chart_source(r):
        seen.append((get_tracing_context()["enabled"], tracing_is_enabled()))
        raise ConnectionError("EHR down")
    run_case_graph(CaseRequest("mri-0001", "Patient/x", "ServiceRequest/x"), chart_source,
                   _clients({}))
    assert tracing_is_enabled()  # the environment turns it on outside the run
    assert seen == [(False, False)], ls.__version__
