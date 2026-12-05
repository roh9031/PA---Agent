"""The orchestrator's core: one case, from chart to review packet, in a fixed order.

    chart -> extract -> policy engine -> draft + verify (de-identified) -> review packet

`run_case` never reads a scenario spec or an answer key; it sees what a deployed agent sees: the
chart (from the EHR MCP's get_chart or a bundle file), the policy and the order under review. Each
step is recorded (status, seconds, model calls) for the audit trail, and a step that fails stops
the run with the reason: a case with no packet is reported, never filled with placeholders.
Delivering the packet, and acting on the nurse's review, is the worker's job (worker.py).

The LLM never chooses what runs next: the order is fixed here (docs/architecture.md).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from agent.criteria.engine import evaluate_extraction
from agent.deid.gateway import Deidentifier
from agent.drafting.drafter import draft_letter
from agent.extraction.chart import Chart, load_chart
from agent.extraction.extract import extract_chart
from agent.llm import client as llm
from agent.orchestrator.replay import ReplayProvider

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json"
PACKET_SCHEMA = ROOT / "schemas/review_packet.schema.json"

# P5 / P6 choices on the NVIDIA API (the verifier is a different model family from the drafter).
# Override per step in .env: EXTRACTOR_PROVIDER / EXTRACTOR_MODEL, DRAFTER_*, VERIFIER_*.
DEFAULTS = {"extractor": ("nvidia", "minimaxai/minimax-m3.1-flash"),
            "drafter": ("nvidia", "minimaxai/minimax-m3.1-flash"),
            "verifier": ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b")}
# the settings the drafter and verifier were measured with (P6). Nemotron reasons for ~4-6k tokens
# before it answers, so at 8k a review can stop on "length", which counts as an unusable review.
STEP_SETTINGS = {"extractor": {"temperature": 0, "max_tokens": 8192},
                 "drafter": {"temperature": 0},
                 "verifier": {"temperature": 0, "max_tokens": 16000}}
# flag on a packet whose letter did not pass both verifiers: it still goes to the nurse, marked
LETTER_NOT_VERIFIED = "letter_not_verified"
# short names for the order, as the nurse queue shows them (codes: verified_codes.json)
CPT_DESCRIPTION = {"72148": "MRI lumbar spine without contrast",
                   "72149": "MRI lumbar spine with contrast",
                   "72158": "MRI lumbar spine without, then with contrast"}


# --- inputs ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class CaseRequest:
    """One prior-authorization request, as intake records it."""
    case_id: str                    # mri-NNNN
    patient_id: str                 # Patient/<id>, as the EHR knows it
    service_request_id: str         # the MRI order under review (ServiceRequest/<id>)
    as_of: date | None = None       # the PA submission date; the evidence window ends here


@dataclass
class Clients:
    extractor: llm.LLMClient
    drafter: llm.LLMClient
    verifier: llm.LLMClient
    replay: list[ReplayProvider] = field(default_factory=list)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None,
                 replay: dict[str, Path] | Path | None = None,
                 max_calls: int | None = None) -> Clients:
        """Model clients per step from .env (DEFAULTS where unset).

        replay: save every reply and answer a repeated request from disk; either one directory
        (each step gets <dir>/<step>/) or {step: directory}, e.g. the extractor's existing cache.
        max_calls: real calls allowed per step when replaying (None: no limit, 0: replay only)."""
        env = llm.dotenv() if env is None else env
        if isinstance(replay, (str, Path)):
            replay = {step: Path(replay) / step for step in DEFAULTS}
        made, replays = {}, []
        for step, (provider, model) in DEFAULTS.items():
            prefix = step.upper()
            name = env.get(f"{prefix}_PROVIDER", "").strip().lower() or provider
            inner = llm.make_provider(name, env)
            if replay and step in replay:
                inner = ReplayProvider(inner, replay[step], max_calls)
                replays.append(inner)
            made[step] = llm.LLMClient(step, inner,
                                       env.get(f"{prefix}_MODEL", "").strip() or model,
                                       **STEP_SETTINGS[step])
        return cls(**made, replay=replays)

    def calls(self) -> int:
        return sum(len(c.calls) for c in (self.extractor, self.drafter, self.verifier))


ChartSource = Callable[[CaseRequest], dict]


def from_ehr(service) -> ChartSource:
    """Charts from the EHR MCP service (mcp_servers.ehr.service.EHRService.get_chart)."""
    return lambda request: service.get_chart(request.patient_id)


def from_bundle_files(directory: Path) -> ChartSource:
    """Charts from built bundles on disk, <directory>/<case_id>.json (no HAPI needed)."""
    return lambda request: json.loads((Path(directory) / f"{request.case_id}.json")
                                      .read_text(encoding="utf-8"))


# --- the run --------------------------------------------------------------------------------

class StepFailed(Exception):
    pass


@dataclass
class Run:
    request: CaseRequest
    steps: list[dict] = field(default_factory=list)
    packet: dict | None = None
    engine: dict | None = None
    extraction: dict | None = None

    @property
    def ok(self) -> bool:
        """Every step passed and there is a packet."""
        return self.packet is not None and all(s["ok"] for s in self.steps)

    @property
    def deliverable(self) -> bool:
        """There is a packet for the nurse. It may be flagged: a letter that did not pass both
        verifiers is delivered with the LETTER_NOT_VERIFIED flag rather than stopping the case."""
        return self.packet is not None

    def record(self) -> dict:
        """What the audit trail keeps: ids, steps and counts, no clinical text."""
        return {"case_id": self.request.case_id, "ok": self.ok, "deliverable": self.deliverable,
                "steps": self.steps, "decision": (self.engine or {}).get("decision"),
                "flags": (self.packet or {}).get("recommendation", {}).get("flags", [])}


def record_step(run: Run, clients: Clients, on_step: Callable[[str, object], None] | None,
                name: str, work: Callable[[], tuple]):
    """Run one step and record it on `run` (status, detail, seconds, model calls). `work` returns
    (output, detail) or (output, detail, False) for a step that failed but lets the run go on.
    A failing step raises StepFailed after it is recorded. Shared by run_case and the LangGraph
    version (graph.py), so both keep the same audit record."""
    start, calls = time.monotonic(), clients.calls()
    try:
        out, detail, *soft = work()  # a third value False: failed, but the run goes on
    except StepFailed as e:
        run.steps.append({"step": name, "ok": False, "detail": str(e),
                          "seconds": round(time.monotonic() - start, 2),
                          "model_calls": clients.calls() - calls})
        raise
    except Exception as e:
        run.steps.append({"step": name, "ok": False, "detail": f"{type(e).__name__}: {e}"[:500],
                          "seconds": round(time.monotonic() - start, 2),
                          "model_calls": clients.calls() - calls})
        raise StepFailed(name) from e
    run.steps.append({"step": name, "ok": soft[0] if soft else True, "detail": detail,
                      "seconds": round(time.monotonic() - start, 2),
                      "model_calls": clients.calls() - calls})
    if on_step is not None:
        on_step(name, out)
    return out


def run_case(request: CaseRequest, charts: ChartSource, clients: Clients,
             policy: dict | None = None,
             on_step: Callable[[str, object], None] | None = None,
             feedback: str | None = None) -> Run:
    """Chart to review packet for one case. Returns the Run; run.packet is None if a step failed
    (run.steps says which and why). A letter that did not pass verification is not a stop: its
    step is recorded as failed and the packet goes out flagged LETTER_NOT_VERIFIED, so a person
    sees the case (problems in code-written lines cannot be fixed by a redraft).
    on_step(name, output) is called after each step that produced an output (progress, tests).
    feedback: the nurse's comment on a case she returned (the review's `comment`). The drafter gets
    it as a request, never as evidence (draft_letter's `feedback`), and the letter is verified
    exactly as without it; the run record says a comment was used, not what it said."""
    from mcp_servers.payer_policy.integrity import load_policy
    policy = policy or load_policy(POLICY_PATH)
    run = Run(request)

    def step(name, work):
        return record_step(run, clients, on_step, name, work)

    try:
        chart = step("chart", lambda: _chart(request, charts))
        ext = run.extraction = step("extract", lambda: _extract(chart, clients))
        engine = run.engine = step("policy engine",
                                   lambda: _evaluate(policy, ext, chart, request))
        draft = step("draft + verify",
                     lambda: _draft(chart, ext, engine, policy, clients, feedback))
        run.packet = step("packet", lambda: _packet(request, chart, ext, engine, draft, policy,
                                                    clients))
    except StepFailed:
        pass
    return run


def _chart(request: CaseRequest, charts: ChartSource):
    chart = load_chart(charts(request), as_of=request.as_of)
    if chart.patient_id is None:
        raise StepFailed("the chart has no Patient")
    return chart, f"{len(chart.notes)} notes, order date {chart.order_date}"


def _extract(chart: Chart, clients: Clients):
    ext = extract_chart(chart, clients.extractor)
    incomplete = [c["kind"] for c in ext["coverage"] if c["status"] == "incomplete"]
    return ext, f"{len(ext['facts'])} facts, coverage incomplete for {incomplete or 'nothing'}"


def _evaluate(policy: dict, ext: dict, chart: Chart, request: CaseRequest):
    request_date = (request.as_of or chart.window_end or date.today()).isoformat()
    engine = evaluate_extraction(policy, ext, request_date,
                                 chart={"Patient.birthDate": chart.birth_date.isoformat()},
                                 request_order=request.service_request_id)
    order = engine.get("request_order")
    if order is not None and not order.get("matched"):
        raise StepFailed(f"the chart has no order {request.service_request_id}")
    return engine, f"{engine['decision']}" + (f" ({engine['denial_reason']})"
                                              if engine.get("denial_reason") else "")


def _draft(chart: Chart, ext: dict, engine: dict, policy: dict, clients: Clients,
           feedback: str | None = None):
    deid = Deidentifier.from_chart(chart.resources.get(chart.patient_id) or {},
                                   chart.of_type("Coverage"))
    draft = draft_letter(clients.drafter, ext["facts"], engine, policy,
                         {n.ref: n.text for n in chart.notes}, coverage=ext["coverage"],
                         reviewer=clients.verifier, document_index=ext["documents"], deid=deid,
                         feedback=feedback)
    redraft = " (redrafted with the nurse's comment)" if draft.nurse_feedback else ""
    if draft.ready:
        return draft, f"{draft.attempts} attempt(s), passed both verifiers{redraft}"
    last = (draft.history or [{}])[-1]
    why = last.get("error") or last.get("problems") or last.get("review_problems") or [
        p.as_dict() for p in draft.verification.problems][:5]
    if all("error" in h for h in draft.history):  # no model reply at all: an outage, not a letter
        raise StepFailed(f"no draft after {draft.attempts} attempt(s); last error: {why}")
    # never presented as verified: delivered flagged, with the verifiers' results in the packet
    return draft, (f"not ready after {draft.attempts} attempt(s), delivered flagged{redraft}; "
                   f"last attempt: {str(why)[:300]}"), False


def _packet(request, chart, ext, engine, draft, policy, clients):
    packet = build_packet(request, chart, ext, engine, draft, policy,
                          f"extractor {clients.extractor.model}, drafter {clients.drafter.model}, "
                          f"verifier {clients.verifier.model}")
    import jsonschema
    schema = json.loads(PACKET_SCHEMA.read_text(encoding="utf-8"))
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(packet))
    if errors:
        raise StepFailed("packet fails its schema: " + "; ".join(e.message[:120]
                                                                 for e in errors[:5]))
    return packet, f"{len(packet['facts'])} facts, {len(packet['documents'])} documents"


# --- the packet -----------------------------------------------------------------------------

def result(v):
    return v["result"] if isinstance(v, dict) else v


def payer_name(chart: Chart, payor: dict) -> str | None:
    """The payer's name: the reference's display, else the referenced Organization's name."""
    if payor.get("display"):
        return payor["display"]
    ref = payor.get("reference") or ""
    org = chart.resources.get(ref) or chart.resources.get(
        "Organization/" + ref.removeprefix("urn:uuid:").removeprefix("Organization/"))
    return (org or {}).get("name")


def rationale(policy: dict, engine: dict, max_facts: int = 5) -> list[str]:
    """The engine's reasoning for the nurse's reasoning panel: every gate and criterion, and under
    a failed gate or a criterion that is MET or INSUFFICIENT_EVIDENCE each check with its evidence
    type, the engine's reason and the facts it looked at."""
    def checks(prefix):
        out = []
        for nid, node in engine["nodes"].items():
            if not nid.startswith(prefix + ".") or "evidence" not in node or node["result"] is None:
                continue
            facts = node.get("deciding_facts") or node.get("facts") or []
            more = f" +{len(facts) - max_facts}" if len(facts) > max_facts else ""
            out.append(f"  {nid} {node['result']}: {node['evidence']}, {node['reason']}"
                       + (f" ({', '.join(facts[:max_facts])}{more})" if facts else ""))
        return out

    lines = [f"Decision {engine['decision']}"
             + (f" ({engine['denial_reason']})" if engine.get("denial_reason") else "")]
    for gate in policy["gates"]:
        res = result(engine["gates"][gate["id"]])
        lines.append(f"{gate['id']} {res}: {gate['description']}")
        if res != "MET":
            lines += checks(gate["id"].split("_")[0])  # G2_orderer -> its checks G2.*
    for criterion in policy["criteria"]:
        res = result(engine["criteria"][criterion["id"]])
        lines.append(f"{criterion['id']} {res}: {criterion['title']}")
        if res != "NOT_MET":
            lines += checks(criterion["id"])
    return lines


def build_packet(request: CaseRequest, chart: Chart, ext: dict, engine: dict, draft, policy: dict,
                 produced_by: str) -> dict:
    """The review packet (schemas/review_packet.schema.json). A missing piece is a StepFailed,
    never a placeholder: a packet with "?" would pass the schema and hide a broken chart."""
    cov = next(iter(chart.of_type("Coverage")), None)
    order = next((f for f in ext["facts"] if f["type"] == "order"
                  and f["source"].get("kind") == "resource"
                  and _same_ref(f["source"].get("resource_id"), request.service_request_id)),
                 None)
    ov = order["value"] if order else {}
    member = cov and (cov.get("subscriberId") or (cov.get("identifier") or [{}])[0].get("value"))
    payer = cov and payer_name(chart, (cov.get("payor") or [{}])[0])
    missing = [name for name, v in (
        ("Coverage", cov), ("coverage member id", member), ("coverage payer", payer),
        (f"order fact for {request.service_request_id}", order), ("order CPT", ov.get("cpt")),
        ("order diagnosis codes", ov.get("diagnosis_codes")),
        ("orderer id", ov.get("practitioner_id")), ("orderer name", ov.get("practitioner")),
        ("orderer credential", ov.get("credential"))) if not v]
    if missing:
        raise StepFailed(f"the chart or extraction has no {', '.join(missing)}")
    texts = {n.ref: n.text for n in chart.notes}
    cited = {f["source"]["doc_id"] for f in ext["facts"] if f["source"].get("kind") == "note"}
    docs = [{"doc_id": d["doc_id"], "title": d["title"] or "", "date": d["date"],
             "author": ", ".join(x for x in (d.get("author"), d.get("credential")) if x),
             "text": texts[d["doc_id"]], "text_sha256": d["text_sha256"]}
            for d in ext["documents"] if d["doc_id"] in cited]
    return {
        "case_id": request.case_id, "use_case": "mri_lumbar",
        "produced_by": {"kind": "agent", "detail": f"orchestrator ({produced_by})"},
        "patient": {"id": chart.patient_id, "birth_date": chart.birth_date.isoformat(),
                    "gender": chart.sex},
        "coverage": {"id": f"Coverage/{cov['id']}", "payer_name": payer, "member_id": member},
        "order": {"service_request_id": order["source"]["resource_id"], "cpt": ov["cpt"],
                  "description": CPT_DESCRIPTION.get(ov["cpt"], "Lumbar spine MRI"),
                  "diagnosis_codes": ov["diagnosis_codes"], "authored_on": ov.get("date")},
        "orderer": {"id": ov["practitioner_id"], "name": ov["practitioner"],
                    "credential": ov["credential"], "specialty": ov.get("specialty", "")},
        "recommendation": {
            "decision": engine["decision"], "denial_reason": engine.get("denial_reason"),
            "gates": {k: result(v) for k, v in (engine.get("gates") or {}).items()},
            "criteria_results": {k: result(v) for k, v in (engine.get("criteria") or {}).items()},
            "flags": [str(f) for f in engine.get("flags") or []]
            + ([] if draft.ready else [LETTER_NOT_VERIFIED]),
            "rationale": rationale(policy, engine)},
        "letter": {"text": draft.letter},
        "facts": ext["facts"],
        "documents": docs,
        "evidence_coverage": ext["coverage"],
        "verification": {"deterministic": draft.verification.to_packet(),
                         **({"llm": draft.review.to_packet()} if draft.review else {})},
    }


def _same_ref(a: str | None, b: str | None) -> bool:
    """ServiceRequest/<id>, urn:uuid:<id> and a bare id name the same order."""
    def bare(ref):
        return (ref or "").rsplit("/", 1)[-1].removeprefix("urn:uuid:")
    return bool(a) and bool(b) and bare(a) == bare(b)
