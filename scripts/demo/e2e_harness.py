"""End-to-end demo harness: one dev case through every step, in process, with no real LLM calls.

    built bundle -> extractor (cached model replies only) -> policy engine (vs the answer key)
    -> drafter + deterministic verifier + LLM verifier (fake models) -> review packet
    -> nurse review API -> the nurse's action for the recommendation: APPROVED is approved and
       submitted to the mock payer; NEEDS_INFO gets request_info and DENIED is escalated to a
       physician reviewer (the agent's DENIED is a recommendation), and neither reaches the payer

This is a harness, not the orchestrator. By default the drafter and LLM verifier are fakes that
cite the first few facts, which shows the pieces fit together, not letter quality. With
--letters real they are the real models on the NVIDIA API (drafter MiniMax, verifier Nemotron:
different families), through the de-identification gateway; every reply is saved in
<data-root>/eval/runs/demo-letters-cache/ (gitignored), so a later run replays the same letters
without a call. Real calls need NVIDIA_API_KEY in .env and --max-calls N; without it a letter
that is not saved yet fails rather than call. It needs code that is not on
main yet: the policy engine (policy-coding/mri-lumbar, #23), extractor 0.3 (#40, #43) and the
nurse API / submission service (#14-#16, now on main). Run it from a local merge of those.

The extractor step reads the gitignored model-reply cache (eval/runs/cache/) and fails rather than
call a model, so a case whose replies are not cached stops at "extract". Dev cases only.

Usage (from the repo root of the integration checkout):
    python scripts/demo/e2e_harness.py mri-0001 mri-0003 [--data-root PATH] [--cache PATH]
        [--fixture] [--engine-only] [--api-url URL] [--letters fake|real] [--max-calls N]

--data-root: the checkout holding data/synthea/built/ (default: this repo root)
--cache:     the extractor reply cache (default: <data-root>/eval/runs/cache)
--fixture:   use tests/fixtures/extraction/<case>.json instead of the cache
--api-url:   deliver each packet to a running nurse API (e.g. http://localhost:8000) and stop
             there, so the case waits in the nurse queue (in_review) for review in the UI;
             without it the API, submission service and mock payer run in process
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import traceback
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

EXTRACTOR_MODEL = "minimaxai/minimax-m3.1-flash"  # the model the cached replies were recorded with
DRAFTER_MODEL = "minimaxai/minimax-m3.1-flash"     # P6's choices on the NVIDIA API
VERIFIER_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
# short names for the order, as a nurse queue shows them (codes: verified_codes.json)
CPT_DESCRIPTION = {"72148": "MRI lumbar spine without contrast",
                   "72149": "MRI lumbar spine with contrast",
                   "72158": "MRI lumbar spine without, then with contrast"}
def fake_drafter_for(plan, max_sentences=6):
    """A fake drafter reply: one sentence per fact the drafter's plan allows, in plan order,
    quoting it (a quote inside one already used is skipped, so a clause is not repeated)."""
    used, out = [], []
    for point in plan.points():
        for fact in point.facts:
            quote = re.sub(r"\s+", " ", (fact.get("quote") or "").strip().rstrip(".")
                           .replace('"', ""))
            if len(quote) < 8 or any(quote in u or u in quote for u in used):
                continue
            used.append(quote)
            out.append({"text": f"The chart records: {quote}.", "facts": [fact["fact_id"]]})
            if len(out) >= max_sentences:
                break
        if len(out) >= max_sentences:
            break
    return lambda system, prompt, schema: {"sentences": out}


def fake_reviewer(system, prompt, schema):
    ns = [int(n) for n in re.findall(r"^Sentence (\d+):", prompt, re.MULTILINE)]
    return {"sentences": [{"n": n, "supported": True, "issue": ""} for n in ns]}


class Steps:
    """Prints each step and remembers the ones that failed: a case is ok only if none did."""

    def __init__(self):
        self.failed: list[str] = []

    def __call__(self, name, ok, detail=""):
        print(f"  [{'ok' if ok else 'FAIL'}] {name}: {detail}")
        if not ok:
            self.failed.append(name)
        return ok


def result(v):
    return v["result"] if isinstance(v, dict) else v


def rationale(policy, engine, max_facts=5):
    """The engine's reasoning as lines for the nurse's reasoning panel: every gate and criterion,
    and under a failed gate or a criterion that is MET or INSUFFICIENT_EVIDENCE each check with
    its evidence type, the engine's reason and the facts it looked at."""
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


def payer_name(chart, payor):
    """The payer's name: the reference's display, else the referenced Organization's name."""
    if payor.get("display"):
        return payor["display"]
    ref = payor.get("reference") or ""
    org = chart.resources.get(ref) or chart.resources.get(
        "Organization/" + ref.removeprefix("urn:uuid:").removeprefix("Organization/"))
    return (org or {}).get("name")


def build_packet(case, chart, ext, engine, draft, policy, letters_detail):
    cov = next(iter(chart.of_type("Coverage")), None)
    order = next((f for f in ext["facts"] if f["type"] == "order"
                  and f["source"].get("kind") == "resource"), None)
    ov = order["value"] if order else {}
    member = cov and (cov.get("subscriberId") or (cov.get("identifier") or [{}])[0].get("value"))
    payer = cov and payer_name(chart, (cov.get("payor") or [{}])[0])
    missing = [name for name, v in (
        ("Coverage", cov), ("coverage member id", member), ("coverage payer", payer),
        ("order fact", order), ("order CPT", ov.get("cpt")),
        ("order diagnosis codes", ov.get("diagnosis_codes")),
        ("orderer id", ov.get("practitioner_id")), ("orderer name", ov.get("practitioner")),
        ("orderer credential", ov.get("credential"))) if not v]
    if missing:  # a packet with placeholders would pass the schema and hide a broken extraction
        raise ValueError(f"the chart or extraction has no {', '.join(missing)}")
    texts = {n.ref: n.text for n in chart.notes}
    cited = {f["source"]["doc_id"] for f in ext["facts"] if f["source"].get("kind") == "note"}
    docs = [{"doc_id": d["doc_id"], "title": d["title"] or "", "date": d["date"],
             "author": f"{d['author']}, {d['credential']}", "text": texts[d["doc_id"]],
             "text_sha256": d["text_sha256"]}
            for d in ext["documents"] if d["doc_id"] in cited]
    return {
        "case_id": case, "use_case": "mri_lumbar",
        "produced_by": {"kind": "agent", "detail": f"demo harness ({letters_detail})"},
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
            "flags": [str(f) for f in engine.get("flags") or []],
            "rationale": rationale(policy, engine)},
        "letter": {"text": draft.letter},
        "facts": ext["facts"],
        "documents": docs,
        "evidence_coverage": ext["coverage"],
        "verification": {"deterministic": draft.verification.to_packet(),
                         **({"llm": draft.review.to_packet()} if draft.review else {})},
    }


def test_client(app):
    from fastapi.testclient import TestClient
    return TestClient(app)


def nurse_api():
    from api.app import approvals_from, create_app
    from api.store import MemoryStore
    from mcp_servers.submission.payer_client import PayerClient
    from mcp_servers.submission.service import SubmissionService
    from mock_payer.app import create_app as create_payer
    from mock_payer.pas import MockPayer

    payer = test_client(create_payer(MockPayer(pend_reads=1)))

    def send(method, url, body):
        r = payer.request(method, url.removeprefix("http://payer.test"), json=body)
        return r.status_code, r.json()

    store = MemoryStore()
    sub = SubmissionService(PayerClient("http://payer.test", send=send),
                            approvals=approvals_from(store), audit=store.audit)
    return test_client(create_app(store, sub))


def deliver(api_url, case, packet):
    """PUT the packet to a running nurse API; returns (HTTP status, body)."""
    req = urllib.request.Request(f"{api_url.rstrip('/')}/cases/{case}/packet", method="PUT",
                                 data=json.dumps(packet).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def run(case, args, policy):
    from agent.criteria.engine import evaluate_extraction

    from agent.deid.gateway import Deidentifier
    from agent.drafting.drafter import draft_letter
    from agent.drafting.plan import make_plan
    from agent.extraction.chart import load_chart
    from agent.extraction.extract import extract_chart
    from agent.llm import client as llm
    from eval.extraction import cases as evcases
    from eval.extraction.run import CachingProvider

    class NoCalls(llm.Provider):
        name = "nvidia"  # the provider name is part of the cache key

        def complete(self, *a, **k):
            raise llm.LLMError("demo harness makes no model calls; reply not cached")

    print(f"=== {case}")
    step = Steps()
    evcases.require_dev(case)
    spec = json.loads((ROOT / "data/scenarios" / f"{case}.json").read_text(encoding="utf-8"))
    exp = spec["expected"]
    built = args.data_root / "data/synthea/built" / f"{case}.json"
    chart = load_chart(json.loads(built.read_text(encoding="utf-8")),
                       as_of=date.fromisoformat(spec["mri_request_date"]))
    step("load chart", True, f"{len(chart.notes)} notes, order date {chart.order_date}")

    try:
        if args.fixture:
            ext = json.loads((ROOT / "tests/fixtures/extraction" / f"{case}.json")
                             .read_text(encoding="utf-8"))
        else:
            prov = CachingProvider(NoCalls(), args.cache, max_calls=0, use_cache=True,
                                   progress=None)
            ext = extract_chart(chart, llm.LLMClient("extractor", prov, EXTRACTOR_MODEL,
                                                     temperature=0, max_tokens=8192))
    except Exception as e:  # noqa: BLE001 (a harness reports every failure)
        return step("extract", False, f"{type(e).__name__}: {str(e)[:200]}")
    incomplete = [c["kind"] for c in ext["coverage"] if c["status"] == "incomplete"]
    step("extract", True, f"{len(ext['facts'])} facts, incomplete {incomplete}")

    engine = evaluate_extraction(policy, ext, spec["mri_request_date"],
                                 chart={"Patient.birthDate": chart.birth_date.isoformat()})
    met = [k for k, v in engine["criteria"].items() if result(v) == "MET"]
    key_met = [k for k, v in exp["criteria_results"].items() if v == "MET"]
    step("policy engine", engine["decision"] == exp["expected_decision"],
         f"{engine['decision']}/{engine.get('denial_reason')} vs answer key "
         f"{exp['expected_decision']}/{exp.get('denial_reason')}; met {met}, key met {key_met}")
    if args.engine_only:
        return not step.failed

    if args.letters == "real":
        letters = CachingProvider(llm.make_provider("nvidia", llm.dotenv(args.data_root / ".env")),
                                  args.letters_cache,
                                  max_calls=args.max_calls, use_cache=True, progress=None)
        drafter = llm.LLMClient("drafter", letters, DRAFTER_MODEL)
        reviewer = llm.LLMClient("verifier", letters, VERIFIER_MODEL, temperature=0)
    else:
        letters = None
        fake = fake_drafter_for(make_plan(engine, policy, ext["facts"]))
        drafter = llm.LLMClient("drafter", llm.FakeProvider(fake), "fake-drafter")
        reviewer = llm.LLMClient("verifier", llm.FakeProvider(fake_reviewer), "fake-verifier")
    # the drafter and verifier prompts carry chart quotes: both go through the de-ID gateway
    deid = Deidentifier.from_chart(chart.resources.get(chart.patient_id) or {},
                                   chart.of_type("Coverage"))
    try:
        draft = draft_letter(drafter, ext["facts"], engine, policy,
                             {n.ref: n.text for n in chart.notes}, coverage=ext["coverage"],
                             reviewer=reviewer, document_index=ext["documents"], deid=deid)
    except Exception:  # noqa: BLE001 (a harness reports every failure)
        return step("drafter + verifiers", False, traceback.format_exc()[-600:])
    probs = draft.verification.problems
    calls = (f", {letters.real_calls} model calls, {letters.cache_hits} replayed"
             if letters else "")
    if not step("drafter + verifiers", draft.ready,
                f"{args.letters} letter, {draft.attempts} attempt(s), {len(probs)} problems{calls}"
                + ("" if draft.ready else f": {[p.as_dict() for p in probs[:4]]}")):
        return False

    try:
        packet = build_packet(case, chart, ext, engine, draft, policy,
                              f"drafter {DRAFTER_MODEL}, verifier {VERIFIER_MODEL}"
                              if args.letters == "real" else "fake drafter and verifier")
    except ValueError as e:
        return step("build packet", False, str(e))
    import jsonschema
    schema = json.loads((ROOT / "schemas/review_packet.schema.json").read_text(encoding="utf-8"))
    errs = list(jsonschema.Draft202012Validator(schema).iter_errors(packet))
    if not step("packet schema", not errs, "; ".join(e.message[:100] for e in errs[:5])):
        return False

    if args.api_url:
        try:
            status, body = deliver(args.api_url, case, packet)
        except (urllib.error.URLError, OSError) as e:
            return step("deliver packet", False, f"cannot reach {args.api_url}: {e}")
        step("deliver packet", status == 200 and body.get("integrity_ok") is True,
             f"HTTP {status}, status {body.get('status')}, revision {body.get('revision')}, "
             f"integrity ok {body.get('integrity_ok')} "
             f"{json.dumps(body.get('problems') or '')[:400]}")
        return not step.failed

    http = nurse_api()
    r = http.put(f"/cases/{case}/packet", json=packet)
    body = r.json()
    if not step("deliver packet", r.status_code == 200,
                f"HTTP {r.status_code}, revision {body.get('revision')} "
                f"{json.dumps(body.get('problems') or '')[:400]}"):
        return False
    integ = http.get(f"/cases/{case}").json().get("integrity") or {}
    step("integrity", not integ.get("blocking"),
         f"blocking {integ.get('blocking')}, warnings {(integ.get('warnings') or [])[:3]}")

    old = body["revision"]
    rev = http.put(f"/cases/{case}/packet", json=packet).json().get("revision")
    step("redeliver while in review", rev == old + 1, f"revision {old} -> {rev}")
    r = http.post(f"/cases/{case}/review", json={"action": "approve", "reviewer": "Demo Nurse RN",
                                                 "revision": old})
    step("stale revision refused", r.status_code == 409, f"HTTP {r.status_code}")
    # the nurse's action for what the agent recommends; only an approval goes to the payer
    action, comment = {
        "APPROVED": ("approve", ""),
        "NEEDS_INFO": ("request_info", "demo: ask the clinic for the missing documentation"),
        "DENIED": ("escalate", "demo: criteria not met per the agent, route to a physician"),
    }[engine["decision"]]
    r = http.post(f"/cases/{case}/review", json={"action": action, "reviewer": "Demo Nurse RN",
                                                 "comment": comment, "revision": rev})
    if not step(f"nurse: {action}", r.status_code == 200,
                f"HTTP {r.status_code}, status {r.json().get('status')} "
                f"{json.dumps(r.json().get('problems') or '')[:300]}"):
        return False
    if action != "approve":
        r = http.post(f"/cases/{case}/submit")
        step("not sent to the payer", r.status_code == 409,
             f"submit refused: HTTP {r.status_code} {r.json().get('error')}")
        return not step.failed

    r = http.post(f"/cases/{case}/submit")
    if not step("submit to mock payer", r.status_code == 200,
                f"HTTP {r.status_code}, status {r.json().get('status')}"):
        return False
    b = http.post(f"/cases/{case}/submission/refresh").json()
    step("payer status", b.get("status") == "payer_approved",
         f"{b.get('status')}, pre-auth ref {(b.get('submission') or {}).get('pre_auth_ref')}")
    return not step.failed


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("cases", nargs="+")
    p.add_argument("--data-root", type=Path, default=ROOT)
    p.add_argument("--cache", type=Path)
    p.add_argument("--fixture", action="store_true")
    p.add_argument("--engine-only", action="store_true")
    p.add_argument("--api-url")
    p.add_argument("--letters", choices=["fake", "real"], default="fake")
    p.add_argument("--max-calls", type=int, default=0,
                   help="real drafter / verifier calls allowed (0: replay saved letters only)")
    args = p.parse_args(argv)
    args.cache = args.cache or args.data_root / "eval/runs/cache"
    args.letters_cache = args.data_root / "eval/runs/demo-letters-cache"

    from mcp_servers.payer_policy.integrity import load_policy
    policy = load_policy(str(ROOT / "policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json"))
    ok = {}
    for case in args.cases:
        try:
            ok[case] = bool(run(case, args, policy))
        except Exception:  # noqa: BLE001 (a harness reports every failure)
            print(traceback.format_exc()[-1500:])
            ok[case] = False
    print("\n" + ", ".join(f"{c}: {'ok' if v else 'FAILED'}" for c, v in ok.items()))
    return 0 if all(ok.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
