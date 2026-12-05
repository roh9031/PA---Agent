import ast
import json
import os
import pathlib
import re
from datetime import date

import pytest

pytest.importorskip("agent.criteria.engine")  # the policy engine (#23) is not on main yet

from agent.drafting.plan import make_plan
from agent.llm.client import FakeProvider, LLMClient
from agent.orchestrator import pipeline
from agent.orchestrator.pipeline import (
    CaseRequest,
    Clients,
    StepFailed,
    build_packet,
    from_bundle_files,
    payer_name,
    run_case,
)
from agent.orchestrator.replay import CallBudgetExceeded, ReplayProvider

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILT = pathlib.Path(os.environ.get("PA_BUILT_DIR") or ROOT / "data" / "synthea" / "built")


# --- never the answer key ---------------------------------------------------------------------

def test_the_orchestrator_never_reads_specs_notes_or_the_answer_key():
    for py in (ROOT / "agent" / "orchestrator").glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        strings = [n.value for n in ast.walk(tree)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        imports = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        imports += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        assert not [m for m in imports if m.split(".")[0] in ("data", "eval")], py.name
        for s in strings:
            assert not re.search(r"scenarios|data/notes|expected_decision|ground_truth", s), (
                py.name, s)


# --- replay ------------------------------------------------------------------------------------

def test_replay_saves_a_reply_and_answers_the_same_request_from_disk(tmp_path):
    inner = FakeProvider({"facts": []})
    replay = ReplayProvider(inner, tmp_path, max_calls=1)
    client = LLMClient("extractor", replay, "m", temperature=0)
    assert client.generate_json("sys", "prompt", {"type": "object"}).data == {"facts": []}
    assert client.generate_json("sys", "prompt", {"type": "object"}).data == {"facts": []}
    assert (replay.real_calls, replay.replayed, len(inner.prompts)) == (1, 1, 1)
    with pytest.raises(CallBudgetExceeded):  # a new request, no calls left
        replay.complete("m", "sys", "another prompt", {}, temperature=0, max_tokens=None)


def test_replay_never_saves_a_reply_that_is_not_a_json_object(tmp_path):
    replay = ReplayProvider(FakeProvider(["not json", {"ok": 1}]), tmp_path)
    replay.complete("m", "s", "p", {}, temperature=None, max_tokens=None)
    assert not list(tmp_path.iterdir())
    replay.complete("m", "s", "p", {}, temperature=None, max_tokens=None)
    assert len(list(tmp_path.iterdir())) == 1


def test_the_replay_key_matches_the_extractor_evaluation_cache():
    """A directory written by eval/extraction/run.py's CachingProvider is readable here."""
    import hashlib
    replay = ReplayProvider(FakeProvider(), pathlib.Path("."))
    expected = hashlib.sha256(json.dumps(["fake", "m", "s", "p", {}, 0, 8192]).encode()).hexdigest()
    assert replay.key("m", "s", "p", {}, 0, 8192) == expected


# --- clients ----------------------------------------------------------------------------------

def test_clients_use_the_p5_p6_models_unless_env_overrides_them(tmp_path):
    clients = Clients.from_env({"NVIDIA_API_KEY": "x", "DRAFTER_MODEL": "other/model"},
                               replay={"extractor": tmp_path / "ext"}, max_calls=0)
    assert clients.extractor.model == pipeline.DEFAULTS["extractor"][1]
    assert clients.drafter.model == "other/model"
    assert clients.verifier.model == pipeline.DEFAULTS["verifier"][1]
    assert clients.verifier.model.split("/")[0] != clients.drafter.model.split("/")[0]
    assert clients.extractor.temperature == 0 and clients.verifier.temperature == 0
    assert [r.directory for r in clients.replay] == [tmp_path / "ext"]


# --- the packet -------------------------------------------------------------------------------

def _chart(entries):
    from agent.extraction.chart import load_chart
    return load_chart({"resourceType": "Bundle", "type": "collection", "entry": [
        {"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in entries]})


PATIENT = {"resourceType": "Patient", "id": "p1", "birthDate": "1980-01-01", "gender": "female"}
ORG = {"resourceType": "Organization", "id": "org1", "name": "Capital Health Plan"}
COVERAGE = {"resourceType": "Coverage", "id": "cov1", "subscriberId": "CHP1",
            "payor": [{"reference": "urn:uuid:org1"}]}


def test_the_payer_name_comes_from_the_referenced_organization():
    chart = _chart([PATIENT, ORG, COVERAGE])
    assert payer_name(chart, COVERAGE["payor"][0]) == "Capital Health Plan"
    assert payer_name(chart, {"display": "Named"}) == "Named"
    assert payer_name(chart, {"reference": "Organization/missing"}) is None


def test_a_packet_with_missing_pieces_is_refused_not_filled_with_placeholders():
    chart = _chart([PATIENT])  # no Coverage, no order
    request = CaseRequest("mri-0001", "Patient/p1", "ServiceRequest/sr1")
    with pytest.raises(StepFailed, match="Coverage.*order fact for ServiceRequest/sr1"):
        build_packet(request, chart, {"facts": [], "documents": [], "coverage": []},
                     {"decision": "NEEDS_INFO"}, None, {"gates": [], "criteria": []}, "test")


def test_an_order_fact_for_another_order_does_not_count():
    assert pipeline._same_ref("ServiceRequest/abc", "urn:uuid:abc")
    assert not pipeline._same_ref("ServiceRequest/abc", "ServiceRequest/abd")
    assert not pipeline._same_ref(None, "ServiceRequest/abc")


# --- a whole run (local data only: built bundles are gitignored) ------------------------------

def _fake_clients(engine_holder):
    def drafter(system, prompt, schema):
        plan = make_plan(engine_holder["engine"], engine_holder["policy"], engine_holder["facts"])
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


@pytest.mark.skipif(not (BUILT / "mri-0001.json").exists(), reason="built bundles are local only")
def test_a_case_runs_from_chart_to_a_schema_valid_packet(monkeypatch):
    bundle = json.loads((BUILT / "mri-0001.json").read_text(encoding="utf-8"))
    sr = next(e["resource"]["id"] for e in bundle["entry"]
              if e["resource"]["resourceType"] == "ServiceRequest"
              and "mri-0001" in json.dumps(e["resource"].get("meta", {})))
    pid = next(e["resource"]["id"] for e in bundle["entry"]
               if e["resource"]["resourceType"] == "Patient")
    holder = {}
    real_evaluate = pipeline._evaluate

    def spy(policy, ext, chart, request):  # the fake drafter needs the engine's plan
        engine, detail = real_evaluate(policy, ext, chart, request)
        holder.update(engine=engine, policy=policy, facts=ext["facts"])
        return engine, detail
    monkeypatch.setattr(pipeline, "_evaluate", spy)
    request = CaseRequest("mri-0001", f"Patient/{pid}", f"ServiceRequest/{sr}", date(2026, 3, 2))
    run = run_case(request, from_bundle_files(BUILT), _fake_clients(holder))
    assert [s["step"] for s in run.steps] == ["chart", "extract", "policy engine",
                                             "draft + verify", "packet"]
    assert run.ok, run.steps
    packet = run.packet
    assert packet["coverage"]["payer_name"] == "Capital Health Plan"
    assert packet["order"]["service_request_id"].endswith(sr)
    assert packet["recommendation"]["rationale"][0].startswith("Decision ")
    record = json.dumps(run.record())
    assert "quote" not in record and packet["letter"]["text"][:30] not in record


@pytest.mark.skipif(not (BUILT / "mri-0001.json").exists(), reason="built bundles are local only")
def test_a_case_whose_order_is_not_in_the_chart_stops_at_the_engine():
    request = CaseRequest("mri-0001", "Patient/x", "ServiceRequest/not-this-one", date(2026, 3, 2))
    run = run_case(request, from_bundle_files(BUILT), _fake_clients({}))
    assert run.packet is None and not run.ok
    assert run.steps[-1]["step"] == "policy engine" and not run.steps[-1]["ok"]
    assert "not-this-one" in run.steps[-1]["detail"]


@pytest.mark.skipif(not (BUILT / "mri-0001.json").exists(), reason="built bundles are local only")
def test_a_letter_the_verifier_rejects_goes_out_flagged_instead_of_stopping(monkeypatch):
    bundle = json.loads((BUILT / "mri-0001.json").read_text(encoding="utf-8"))
    sr = next(e["resource"]["id"] for e in bundle["entry"]
              if e["resource"]["resourceType"] == "ServiceRequest"
              and "mri-0001" in json.dumps(e["resource"].get("meta", {})))
    pid = next(e["resource"]["id"] for e in bundle["entry"]
               if e["resource"]["resourceType"] == "Patient")
    holder = {}
    real_evaluate = pipeline._evaluate

    def spy(policy, ext, chart, request):
        engine, detail = real_evaluate(policy, ext, chart, request)
        holder.update(engine=engine, policy=policy, facts=ext["facts"])
        return engine, detail
    monkeypatch.setattr(pipeline, "_evaluate", spy)
    clients = _fake_clients(holder)

    def rejecting(system, prompt, schema):
        ns = [int(n) for n in re.findall(r"^Sentence (\d+):", prompt, re.MULTILINE)]
        return {"sentences": [{"n": n, "supported": False, "issue": "overstated"} for n in ns]}
    clients.verifier = LLMClient("verifier", FakeProvider(rejecting), "fake-verifier")
    request = CaseRequest("mri-0001", f"Patient/{pid}", f"ServiceRequest/{sr}", date(2026, 3, 2))
    run = run_case(request, from_bundle_files(BUILT), clients)
    draft_step = next(s for s in run.steps if s["step"] == "draft + verify")
    assert not draft_step["ok"] and "delivered flagged" in draft_step["detail"]
    assert run.deliverable and not run.ok
    assert pipeline.LETTER_NOT_VERIFIED in run.packet["recommendation"]["flags"]
    assert run.packet["verification"]["llm"]["passed"] is False
    assert run.steps[-1]["step"] == "packet" and run.steps[-1]["ok"]


def test_the_drafter_and_verifier_use_the_settings_they_were_measured_with():
    assert pipeline.STEP_SETTINGS["drafter"] == {"temperature": 0}
    assert pipeline.STEP_SETTINGS["verifier"] == {"temperature": 0, "max_tokens": 16000}


@pytest.mark.skipif(not (BUILT / "mri-0001.json").exists(), reason="built bundles are local only")
def test_on_step_reports_each_step_with_its_output():
    bundle = json.loads((BUILT / "mri-0001.json").read_text(encoding="utf-8"))
    pid = next(e["resource"]["id"] for e in bundle["entry"]
               if e["resource"]["resourceType"] == "Patient")
    seen = []
    run_case(CaseRequest("mri-0001", f"Patient/{pid}", "ServiceRequest/not-this-one"),
             from_bundle_files(BUILT), _fake_clients({}), on_step=lambda n, o: seen.append(n))
    assert seen == ["chart", "extract"]  # the engine step failed, so it reported nothing


@pytest.mark.skipif(not (BUILT / "mri-0001.json").exists(), reason="built bundles are local only")
def test_a_returned_case_is_redrafted_with_the_nurses_comment(monkeypatch):
    bundle = json.loads((BUILT / "mri-0001.json").read_text(encoding="utf-8"))
    sr = next(e["resource"]["id"] for e in bundle["entry"]
              if e["resource"]["resourceType"] == "ServiceRequest"
              and "mri-0001" in json.dumps(e["resource"].get("meta", {})))
    pid = next(e["resource"]["id"] for e in bundle["entry"]
               if e["resource"]["resourceType"] == "Patient")
    holder = {}
    real_evaluate = pipeline._evaluate

    def spy(policy, ext, chart, request):
        engine, detail = real_evaluate(policy, ext, chart, request)
        holder.update(engine=engine, policy=policy, facts=ext["facts"])
        return engine, detail
    monkeypatch.setattr(pipeline, "_evaluate", spy)
    clients = _fake_clients(holder)
    request = CaseRequest("mri-0001", f"Patient/{pid}", f"ServiceRequest/{sr}", date(2026, 3, 2))
    comment = "Please put the physical therapy course first."
    run = run_case(request, from_bundle_files(BUILT), clients, feedback=comment)
    sent = " ".join(p for _, p in clients.drafter.provider.prompts)
    assert comment in sent and "a request, not evidence" in sent
    assert comment not in " ".join(p for _, p in clients.verifier.provider.prompts)
    draft_step = next(s for s in run.steps if s["step"] == "draft + verify")
    assert "redrafted with the nurse's comment" in draft_step["detail"] and run.ok
    assert comment not in json.dumps(run.record())  # the record says a comment was used, not what
    # no comment: the drafter's prompt is exactly what it was, so saved replies still replay
    plain = _fake_clients(holder)
    run_case(request, from_bundle_files(BUILT), plain)
    assert "nurse reviewer" not in " ".join(p for _, p in plain.drafter.provider.prompts)
