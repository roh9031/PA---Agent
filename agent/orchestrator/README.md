# agent/orchestrator

Runs one prior-authorization case through the agent in a fixed order. The LLM never picks what
runs next (docs/architecture.md). Two runners with the same steps and the same result: the plain
Python one (`pipeline.run_case`, the default) and a LangGraph `StateGraph` (`graph.py`,
`--graph`), where each step is one node.

```
chart -> extract -> policy engine -> draft + verify (de-identified) -> review packet
   (pipeline.py: one case)                                             -> nurse API (worker.py)
```

_Status: the core (`pipeline.py`, `replay.py`) is on main: the four demo cases run chart to
payer through it (`scripts/demo/e2e_harness.py`), and a returned case is redrafted with the
nurse's comment (`feedback=`). The worker (`worker.py`: intake, delivery, acting on the nurse's
review) and the command line are on main too (below)._

## LangGraph: `graph.run_case_graph` (`--graph`)
The same five steps as LangGraph nodes, each running `run_case`'s own step function through
`pipeline.record_step`, so the packet, the run record and every check are identical; only the
control flow is LangGraph's:
```
START -> chart -> extract -> policy_engine -> draft_verify -> packet -> END
            each node: "next" to the following node, or "stop" to END if its step failed
```
The edges are fixed (no LLM picks one). `run_case_graph` takes `run_case`'s arguments and returns
the same `Run`; the worker and `run` use it with `--graph`, and
`python -m agent.orchestrator graph` prints the graph as Mermaid. `tests/test_orchestrator_graph.py`
checks that both runners give the same packet, step record and stops. Checked on the four demo
cases, from bundle files and from HAPI, replay only: identical packets and records; through the
worker (`serve --graph`) the four reached the nurse queue and a return was redrafted, approved and
certified. Needs `langgraph` (in the `services` extra). LangSmith tracing is switched off around
every run whatever the environment says: the graph state holds chart text that is not
de-identified (the de-ID gateway covers model calls only).

## The core: `pipeline.run_case`
```python
from agent.orchestrator.pipeline import CaseRequest, Clients, from_bundle_files, from_ehr, run_case

request = CaseRequest(case_id="mri-0001", patient_id="Patient/<id>",
                      service_request_id="ServiceRequest/<id>", as_of=date(2026, 3, 2))
clients = Clients.from_env()                     # models per step from .env, see below
run = run_case(request, from_ehr(ehr_service), clients)   # or from_bundle_files(dir)
run.ok          # True when every step passed and there is a packet
run.packet      # the review packet (schemas/review_packet.schema.json), or None
run.steps       # [{step, ok, detail, seconds, model_calls}], also when a step failed
run.record()    # for the audit trail: ids, steps, decision; no clinical text
```

- **Charts** come from a `ChartSource`, a function of the request returning a FHIR Bundle:
  `from_ehr(EHRService)` (the EHR MCP's `get_chart`, i.e. HAPI) or `from_bundle_files(dir)`
  (built bundles, `<dir>/<case_id>.json`, no HAPI).
- **The order under review** is `service_request_id`: the engine evaluates that order only, and a
  chart without it fails the "policy engine" step.
- **`as_of`** is the PA submission date: the evidence window ends there and the engine's request
  date is that day. Without it, the chart's latest clinical date is used.
- **A failed step stops the run** with its reason in `run.steps`. Nothing is filled in: a chart
  with no Coverage, order or orderer fails the "packet" step instead of sending "?" to the nurse.
  A letter that did not pass both verifiers is never presented as verified: "draft + verify" is
  recorded as failed and the packet goes to the nurse flagged `letter_not_verified`, with the
  verifiers' results in it (`run.deliverable`; a problem in a code-written line cannot be
  fixed by a redraft). Only a draft with no model reply at all stops the run.
- It never reads a scenario spec, the notes folder or the answer key (a test checks).

### Models (`Clients.from_env`)
Per step, from `.env` (`EXTRACTOR_PROVIDER` / `EXTRACTOR_MODEL`, `DRAFTER_*`, `VERIFIER_*`), else:

| Step | Provider | Model |
|---|---|---|
| extractor | nvidia | `minimaxai/minimax-m3.1-flash` |
| drafter | nvidia | `minimaxai/minimax-m3.1-flash`, temperature 0 |
| verifier | nvidia | `nvidia/nemotron-3.5-lightning-30b-a3b` (a different family from the drafter), temperature 0, max_tokens 16000 |

`replay=` saves every reply and answers a repeated request from disk (`replay.py`), so a demo
or rerun makes no calls: one directory (a subfolder per step) or `{step: directory}`, which
reads the existing caches too (the extractor's `eval/runs/cache/`, the demo letters'
`eval/runs/demo-letters-cache/`). `max_calls=0` replays only and fails a request that is not
saved.

## The worker: `worker.py`, `__main__.py`
```
python -m agent.orchestrator serve [--api http://localhost:8000] [--interval 10] [--once]
    [--bundles data/synthea/built | --hapi URL] [--state FILE] [--audit FILE]
    [--replay-step STEP=DIR ...] [--max-calls N]
python -m agent.orchestrator run <case_id> --patient Patient/<id> --order ServiceRequest/<id>
    [--as-of YYYY-MM-DD] [--feedback "..."] [--deliver API_URL] [--out packet.json]
```
- **New cases:** `GET /cases?status=received` (registered with `POST /intake`, whose optional
  `submission_date` becomes `as_of`), `run_case`, then `PUT /cases/{id}/packet`.
- **Returned:** runs again with `feedback=case["review"]["comment"]` and delivers a new revision.
- **needs_info:** remembers the documents each packet was built from and runs again when the
  chart has a new or changed one (the API takes a new packet for a `needs_info` case).
- **Delivery** retries a connection error or 502/503/504 with backoff; a 422 (a bug in the
  packet) is logged and never retried; a 409 means the nurse acted first.
- **Failures:** a run with no packet is retried with backoff, then left alone after
  `--max-attempts`; a chart that cannot be read (HAPI down, a missing bundle) is retried later
  and never given up on; any other error on one case is logged and the poll goes on; `serve`
  keeps polling after a failed poll. Other statuses are the nurse's or the payer's.
- **Audit:** one JSON line per event with `run.record()`, ids, statuses and counts; never note
  or letter text. Packets waiting for an unreachable API stay in memory, never in `--state`.
- **Demo without API keys:** `--max-calls 0` with every step replayed
  (`--replay-step extractor=eval/runs/cache --replay-step drafter=eval/runs/demo-letters-cache
  --replay-step verifier=eval/runs/demo-letters-cache`). The demo replies were recorded from
  bundle files (`--bundles`); a HAPI chart names some Synthea note authors the bundle leaves as
  "unknown", so those prompts are new and need `--max-calls` above 0 once.

Tests: `tests/test_orchestrator.py` (the whole run only where built bundles exist locally),
`tests/test_orchestrator_worker.py` (the worker against the real nurse API, in process).
