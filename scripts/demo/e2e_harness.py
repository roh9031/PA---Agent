"""End-to-end demo harness: dev cases through the orchestrator core and the review flow.

    agent.orchestrator.pipeline.run_case (chart -> extract -> engine -> draft + verify -> packet)
    -> compared with the answer key -> nurse review API -> the nurse's action for the
       recommendation: APPROVED is approved and submitted to the mock payer; NEEDS_INFO gets
       request_info and DENIED is escalated to a physician reviewer (the agent's DENIED is a
       recommendation), and neither reaches the payer

The agent steps are the orchestrator's own code; this script adds what only a demo or test needs:
the answer-key comparison, an in-process API and payer, and replayed model replies. Dev cases
only (test-split cases are refused).

Letters: --letters real uses the real drafter and verifier on the NVIDIA API (the models and
settings in pipeline.DEFAULTS / STEP_SETTINGS), through the de-identification gateway; every reply
is saved in <data-root>/eval/runs/demo-letters-cache/ (gitignored) and replayed next time. The
default, --letters fake, uses a fake drafter that cites the facts the drafter's plan allows, and a
fake verifier that accepts every sentence: it shows the pieces fit, not letter quality. The
extractor always replays <data-root>/eval/runs/cache/. With --max-calls 0 (the default) nothing
calls a model, and a reply that is not saved yet fails the step.

Usage (from the repo root):
    python scripts/demo/e2e_harness.py mri-0001 mri-0003 [--data-root PATH] [--cache PATH]
        [--letters fake|real] [--max-calls N] [--api-url URL]

--data-root: the checkout holding data/synthea/built/ and eval/runs/ (default: this repo root)
--cache:     the extractor reply cache (default: <data-root>/eval/runs/cache)
--max-calls: real model calls allowed per step (default 0: replay only)
--return-comment TEXT: the nurse returns the case with this comment instead of deciding; the
             agent redrafts with it (run_case's feedback), delivers revision 2, and the nurse then
             takes the usual action on it. In process only (refused with --api-url). The
             redraft's prompt holds the comment, so its reply is only cached for that exact
             comment: record it once with --max-calls 1 for the comment you plan to demo.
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


class Steps:
    """Prints each step and remembers the ones that failed: a case is ok only if none did."""

    def __init__(self):
        self.failed: list[str] = []

    def __call__(self, name, ok, detail=""):
        print(f"  [{'ok' if ok else 'FAIL'}] {name}: {detail}")
        if not ok:
            self.failed.append(name)
        return ok


def fake_drafter_for(holder, max_sentences=6):
    """A fake drafter: one sentence per fact the drafter's plan allows (make_plan, from the engine
    result the run reports in holder), in plan order; a quote inside one already used is skipped."""
    from agent.drafting.plan import make_plan

    def reply(system, prompt, schema):
        plan = make_plan(holder["engine"], holder["policy"], holder["facts"])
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
                    return {"sentences": out}
        return {"sentences": out}
    return reply


def fake_reviewer(system, prompt, schema):
    ns = [int(n) for n in re.findall(r"^Sentence (\d+):", prompt, re.MULTILINE)]
    return {"sentences": [{"n": n, "supported": True, "issue": ""} for n in ns]}


def clients_for(args, holder):
    from agent.llm import client as llm
    from agent.orchestrator import pipeline
    env = llm.dotenv(args.data_root / ".env")
    if args.letters == "fake":
        env.setdefault("NVIDIA_API_KEY", "unused")  # the extractor only replays
    clients = pipeline.Clients.from_env(
        env, replay={"extractor": args.cache, "drafter": args.letters_cache,
                     "verifier": args.letters_cache}, max_calls=args.max_calls)
    if args.letters == "fake":
        clients.drafter = llm.LLMClient("drafter", llm.FakeProvider(fake_drafter_for(holder)),
                                        "fake-drafter", **pipeline.STEP_SETTINGS["drafter"])
        clients.verifier = llm.LLMClient("verifier", llm.FakeProvider(fake_reviewer),
                                         "fake-verifier", **pipeline.STEP_SETTINGS["verifier"])
    return clients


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


def order_of(bundle, case):
    """The case's MRI ServiceRequest and Patient ids, as intake would record them."""
    resources = [e["resource"] for e in bundle["entry"]]
    patient = next(r["id"] for r in resources if r["resourceType"] == "Patient")
    order = next(r["id"] for r in resources if r["resourceType"] == "ServiceRequest"
                 and case in json.dumps(r.get("meta", {})))
    return f"Patient/{patient}", f"ServiceRequest/{order}"


def result(v):
    return v["result"] if isinstance(v, dict) else v


def run(case, args, policy):
    from agent.orchestrator.pipeline import CaseRequest, from_bundle_files, run_case
    from eval.extraction import cases as evcases

    print(f"=== {case}")
    step = Steps()
    evcases.require_dev(case)
    spec = json.loads((ROOT / "data/scenarios" / f"{case}.json").read_text(encoding="utf-8"))
    exp = spec["expected"]
    built = args.data_root / "data/synthea/built"
    patient, order = order_of(json.loads((built / f"{case}.json").read_text(encoding="utf-8")),
                              case)
    holder = {"policy": policy}

    def seen(name, out):  # the fake drafter needs the engine's plan
        if name == "extract":
            holder["facts"] = out["facts"]
        elif name == "policy engine":
            holder["engine"] = out

    clients = clients_for(args, holder)
    request = CaseRequest(case, patient, order, date.fromisoformat(spec["mri_request_date"]))
    agent_run = run_case(request, from_bundle_files(built), clients, policy, on_step=seen)
    for s in agent_run.steps:
        step(s["step"], s["ok"], f"{s['detail']} ({s['seconds']}s, {s['model_calls']} calls)")
    replays = ", ".join(f"{r.real_calls} real / {r.replayed} replayed" for r in clients.replay)
    print(f"  model calls per step (extractor, drafter, verifier): {replays}")

    engine = agent_run.engine
    if engine is not None:
        met = [k for k, v in engine["criteria"].items() if result(v) == "MET"]
        key_met = [k for k, v in exp["criteria_results"].items() if v == "MET"]
        step("answer key", engine["decision"] == exp["expected_decision"],
             f"{engine['decision']}/{engine.get('denial_reason')} vs "
             f"{exp['expected_decision']}/{exp.get('denial_reason')}; met {met}, key met {key_met}")
    packet = agent_run.packet
    if packet is None:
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
    if args.return_comment:  # the nurse sends it back; the agent redrafts with her comment
        r = http.post(f"/cases/{case}/review", json={"action": "return", "reviewer": "Demo Nurse RN",
                                                     "comment": args.return_comment, "revision": rev})
        if not step("nurse: return", r.status_code == 200,
                    f"HTTP {r.status_code}, status {r.json().get('status')}"):
            return False
        comment_back = r.json()["review"]["comment"]
        again = run_case(request, from_bundle_files(built), clients, policy, on_step=seen,
                         feedback=comment_back)
        redraft = next((s for s in again.steps if s["step"] == "draft + verify"), None)
        step("redraft with the comment", again.deliverable and redraft is not None,
             f"{redraft['detail'] if redraft else 'no draft'} ({redraft['model_calls'] if redraft else 0}"
             " calls)")
        if again.packet is None:
            return False
        before, after = packet["letter"]["text"], again.packet["letter"]["text"]
        step("letter changed", before != after, f"{len(before)} -> {len(after)} characters")
        print("  --- letter the nurse returned ---\n" + "\n".join("  | " + ln for ln in before.splitlines()))
        print("  --- redrafted letter ---\n" + "\n".join("  | " + ln for ln in after.splitlines()))
        packet = again.packet
        r = http.put(f"/cases/{case}/packet", json=packet)
        new_rev = r.json().get("revision")
        if not step("deliver revision", r.status_code == 200 and new_rev == rev + 1,
                    f"HTTP {r.status_code}, revision {rev} -> {new_rev}, status "
                    f"{r.json().get('status')}"):
            return False
        rev = new_rev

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
    p.add_argument("--letters", choices=["fake", "real"], default="fake")
    p.add_argument("--max-calls", type=int, default=0,
                   help="real model calls allowed per step (0: replay only)")
    p.add_argument("--api-url")
    p.add_argument("--return-comment", help="the nurse returns the case with this comment first")
    args = p.parse_args(argv)
    if args.return_comment and args.api_url:
        p.error("--return-comment runs in process only; drop --api-url")
    args.cache = args.cache or args.data_root / "eval/runs/cache"
    args.letters_cache = args.data_root / "eval/runs/demo-letters-cache"

    from agent.orchestrator.pipeline import POLICY_PATH
    from mcp_servers.payer_policy.integrity import load_policy
    policy = load_policy(POLICY_PATH)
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
