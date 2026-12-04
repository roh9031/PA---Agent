# agent/orchestrator

Runs one prior-authorization case through the agent in a fixed order. The LLM never picks what
runs next (docs/architecture.md). A plain Python state machine for now; each step maps to one
LangGraph node if we move to LangGraph later.

```
chart -> extract -> policy engine -> draft + verify (de-identified) -> review packet
   (pipeline.py: one case)                                             -> nurse API (worker.py)
```

_Status: the core (`pipeline.py`, `replay.py`) is on main: the four demo cases run chart to
payer through it (`scripts/demo/e2e_harness.py`), and a returned case is redrafted with the
nurse's comment (`feedback=`). The worker (`worker.py`: intake, delivery, acting on the nurse's
review) and the command line are being written on `orchestrator/worker`._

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

## The worker (to do: `worker.py`, `__main__.py`)
- **Pick up cases:** `GET /cases?status=received` on the nurse API (cases registered with
  `POST /intake`; `case["intake"]` has `patient_id` and `service_request_id`). Intake has no
  submission date yet; add an optional one so `as_of` can be set.
- **Deliver:** `PUT /cases/{case_id}/packet` with `run.packet`, retrying on a connection error;
  a 422 is a bug in the packet (log it, don't retry). Keep `run.record()` in the audit log.
- **Act on the review:** `returned` (the nurse sent it back, `case["review"]["comment"]` says
  why): run again with `run_case(..., feedback=case["review"]["comment"])` and deliver the new
  revision (the drafter takes the comment as a request, never as evidence). `needs_info`: wait until the chart has new
  documents, then run again. Other statuses are the nurse's or the payer's.
- **Command line:** `python -m agent.orchestrator run <case_id> --patient ... --order ...` (one
  case, print the steps) and `serve` (poll the API).

Tests: `tests/test_orchestrator.py` (the whole run only where built bundles exist locally).
