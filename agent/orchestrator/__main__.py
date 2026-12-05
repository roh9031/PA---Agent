"""Command line for the orchestrator.

One case, printing each step:
    python -m agent.orchestrator run mri-0001 --patient Patient/<id> --order ServiceRequest/<id> \\
        [--as-of 2026-03-02] [--bundles data/synthea/built] [--feedback "..."] \\
        [--deliver http://localhost:8000] [--out packet.json]

The worker, polling the nurse API:
    python -m agent.orchestrator serve [--api http://localhost:8000] [--interval 10] [--once] \\
        [--audit eval/runs/orchestrator-audit.jsonl] [--state eval/runs/orchestrator-state.json]

LangGraph: --graph (run or serve) runs each case as the LangGraph graph in graph.py, the same steps
and checks; `python -m agent.orchestrator graph` prints it as Mermaid.

Charts: --bundles DIR reads built bundles (<dir>/<case_id>.json, no HAPI); otherwise the EHR
service on HAPI (--hapi, default $HAPI_BASE_URL or http://localhost:8080/fhir).

Models (both commands): per step from .env (see pipeline.Clients.from_env). Replay without API
keys:
    --replay DIR               one directory, a subfolder per step (saved replies are reused)
    --replay-step STEP=DIR     per step, e.g. extractor=eval/runs/cache
                               drafter=eval/runs/demo-letters-cache verifier=...
    --max-calls 0              replay only: a request that is not saved fails its step
With --max-calls 0 and every step replayed, no API key is needed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date
from pathlib import Path

from agent.llm import client as llm
from agent.orchestrator import pipeline, worker
from agent.orchestrator.pipeline import CaseRequest, Clients, from_bundle_files, from_ehr

STEPS = tuple(pipeline.DEFAULTS)
NO_KEY = "replay-only-no-calls"  # stands in for a key no request will use (max_calls=0)


def _replay(args) -> dict[str, Path] | None:
    replay: dict[str, Path] = {}
    if args.replay:
        replay |= {step: Path(args.replay) / step for step in STEPS}
    for item in args.replay_step or []:
        step, sep, directory = item.partition("=")
        if not sep or step not in STEPS:
            raise SystemExit(f"--replay-step wants STEP=DIR with STEP one of {', '.join(STEPS)}")
        replay[step] = Path(directory)
    return replay or None


def make_clients(args) -> Clients:
    # .env, then the environment (as agent.llm.client does when it reads its own settings)
    env = {**(llm.dotenv(Path(args.env)) if args.env else llm.dotenv()), **os.environ}
    replay = _replay(args)
    if args.max_calls == 0 and replay and set(replay) == set(STEPS):
        # nothing will be called, so the providers need no real key
        for name in ("NVIDIA_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
            if not env.get(name):
                env[name] = NO_KEY
    return Clients.from_env(env, replay=replay, max_calls=args.max_calls)


def make_charts(args):
    if args.bundles:
        return from_bundle_files(Path(args.bundles))
    from mcp_servers.ehr.hapi_client import DEFAULT_BASE, HapiClient
    from mcp_servers.ehr.service import EHRService
    return from_ehr(EHRService(HapiClient(args.hapi or os.environ.get("HAPI_BASE_URL",
                                                                      DEFAULT_BASE))))


def make_runner(args):
    if getattr(args, "graph", False):
        from agent.orchestrator.graph import run_case_graph  # needs langgraph ([services] extra)
        return run_case_graph
    return None  # the worker's default, pipeline.run_case


def cmd_graph(args) -> int:
    from agent.orchestrator.graph import mermaid
    print(mermaid())
    return 0


def cmd_run(args) -> int:
    request = CaseRequest(args.case_id, args.patient, args.order,
                          date.fromisoformat(args.as_of) if args.as_of else None)
    audit = worker.AuditLog(args.audit)
    api = worker.NurseAPI(args.deliver) if args.deliver else None
    w = worker.Worker(api, make_charts(args), make_clients(args), audit=audit,
                      runner=make_runner(args))
    print(f"=== {request.case_id}  {request.patient_id}  {request.service_request_id}  "
          f"as_of {request.as_of or 'chart latest date'}"
          + ("  (with the nurse's comment)" if args.feedback else ""))
    run = w.run(request, feedback=args.feedback, trigger="command line")
    for s in run.steps:
        print(f"  [{'ok' if s['ok'] else 'FAIL'}] {s['step']}: {s['detail']} "
              f"({s['seconds']}s, {s['model_calls']} model calls)")
    for r in w.clients.replay:
        print(f"  replay {r.directory}: {r.real_calls} real, {r.replayed} replayed")
    if run.packet is None:
        print("  no packet")
        return 1
    rec = run.packet["recommendation"]
    print(f"  decision {rec['decision']}"
          + (f" ({rec['denial_reason']})" if rec.get("denial_reason") else "")
          + (f", flags {rec['flags']}" if rec.get("flags") else ""))
    if args.out:
        Path(args.out).write_text(json.dumps(run.packet, indent=2), encoding="utf-8")
        print(f"  packet written to {args.out}")
    if api is not None:
        result = api.deliver(request.case_id, run.packet)
        body = result.body if isinstance(result.body, dict) else {}
        print(f"  delivered: HTTP {result.status}, status {body.get('status')}, revision "
              f"{body.get('revision')}, integrity ok {body.get('integrity_ok')}"
              + (f"; problems {result.problems()[:5]}" if result.problems() else ""))
        audit("packet_delivered" if result.ok else "delivery_rejected" if result.rejected
              else "delivery_failed", request.case_id, http_status=result.status,
              revision=body.get("revision"), integrity_ok=body.get("integrity_ok"))
        return 0 if result.ok else 1
    return 0 if run.ok else 1


def cmd_serve(args) -> int:
    api = worker.NurseAPI(args.api)
    w = worker.Worker(api, make_charts(args), make_clients(args),
                      audit=worker.AuditLog(args.audit), state=worker.State.load(args.state),
                      max_attempts=args.max_attempts, retry_after=args.retry_after,
                      runner=make_runner(args))
    if args.once:
        for outcome in w.poll():
            print(json.dumps(outcome, default=str))
        return 0
    try:
        w.serve(args.interval)
    except KeyboardInterrupt:
        w.state.save()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m agent.orchestrator",
                                description="Run prior-authorization cases through the agent.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--bundles", help="built bundles directory (<dir>/<case_id>.json)")
    common.add_argument("--hapi", help="HAPI FHIR base URL (default $HAPI_BASE_URL)")
    common.add_argument("--replay", help="replay directory, a subfolder per step")
    common.add_argument("--replay-step", action="append", metavar="STEP=DIR")
    common.add_argument("--max-calls", type=int, default=None,
                        help="real model calls per step when replaying (0: replay only)")
    common.add_argument("--env", help=".env file (default: the repo's .env)")
    common.add_argument("--audit", help="append the audit trail to this JSON-lines file",
                        default=os.environ.get("ORCHESTRATOR_AUDIT_LOG"))
    common.add_argument("-v", "--verbose", action="store_true")
    common.add_argument("--graph", action="store_true",
                        help="run each case as the LangGraph graph (graph.py); same steps")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", parents=[common], help="one case, printing each step")
    r.add_argument("case_id")
    r.add_argument("--patient", required=True, help="Patient/<id>")
    r.add_argument("--order", required=True, help="the MRI order, ServiceRequest/<id>")
    r.add_argument("--as-of", help="the PA submission date, YYYY-MM-DD")
    r.add_argument("--feedback", help="a nurse's comment on a returned case (redraft with it)")
    r.add_argument("--deliver", metavar="API_URL", help="PUT the packet to this nurse API")
    r.add_argument("--out", help="write the packet to this file")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("serve", parents=[common], help="poll the nurse API and act on cases")
    s.add_argument("--api", default=os.environ.get("NURSE_API_URL", "http://localhost:8000"))
    s.add_argument("--interval", type=float, default=10, help="seconds between polls")
    s.add_argument("--once", action="store_true", help="one poll, then exit")
    s.add_argument("--state", help="remember documents and failures across restarts (JSON)")
    s.add_argument("--max-attempts", type=int, default=3)
    s.add_argument("--retry-after", type=float, default=60,
                   help="seconds before retrying a failed run (doubles each time)")
    s.set_defaults(func=cmd_serve)

    g = sub.add_parser("graph", parents=[common], help="print the LangGraph graph (graph.py) as Mermaid")
    g.set_defaults(func=cmd_graph)

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
