# PA Agent: Autonomous Prior Authorization Agent

An AI agent that reads a patient's chart, checks it against an insurer's prior-authorization policy,
drafts a fully cited letter, verifies it with deterministic code plus a second LLM, and routes it to
a nurse, who approves it before it is submitted to a **mock** payer. Built for NU Launch Labs.

> **Synthetic data only. No real PHI. Administrative decision support, not clinical decision-making.**

**Core rule: the LLM never invents facts.** It returns exact quotes with character offsets; code
finds every quote in the note and checks every date, value, drug and code before anything reaches a
nurse. The decision itself is code: a policy engine runs the payer's criteria, encoded as reviewed
JSON, over those facts. "Insufficient evidence" is always a valid answer.

## Results

Use case A, outpatient lumbar spine MRI (CPT 72148 / 72149 / 72158) under Capital Health Plan's
commercial policy: 3 gates and 10 criteria.

### Held-out evaluation (47 test cases nobody tuned on)

| Stage | Result | How it was measured |
|---|---|---|
| Evidence extraction | **99.0%** of expected facts found (789 / 797) | Gold evidence maps written with each note |
| Quote validity | **100%** of kept quotes found verbatim in the chart | Every quote span-checked in code |
| Decisions | **43 / 47** match the answer key (91%) | Answer key computed from each case's spec by code independent of the agent |
| Misses | All 4 confirmed as real agent errors, not bad test cases | Independent human review off the pipeline |
| Letter verification (red team) | **221 / 221** injected errors caught; code alone 207 / 215 (96%); 0 false alarms | One planted error per letter, 3 dev letters |

Three of the four misses are background history the extractor did not pick up (a cancer history,
an infection source, a prior surgery). These are extractor 0.3's final held-out numbers. Later fixes
are measured on new dev cases, never re-scored on the test set.

### End to end (four demo cases, chart to payer)

| Case | Agent recommends (= answer key) | Letter | Nurse | Payer |
|---|---|---|---|---|
| mri-0001 | Approved, criterion 1 (failed conservative care) | Passed both verifiers, 1st draft | Approve | Certified |
| mri-0003 | Needs info (PT discharge summary missing) | Passed both verifiers, 1st draft | Request info | Not sent |
| mri-0005 | Denied: ordered by a chiropractor | Passed both verifiers, 1st draft | Escalate | Not sent |
| mri-0107 | Approved, criterion 9 (spinal stenosis) | Passed both verifiers, 1st draft | Approve | Certified |

The run went intake → orchestrator worker → nurse API → mock payer. A returned letter was redrafted
from the nurse's comment, passed both verifiers again and was certified. An approval of an outdated
letter revision was refused (HTTP 409), and no case reached the payer without a nurse's approval of
that exact letter. Model replies were recorded once and replayed (0 network calls).

### Against the definition of done (`docs/scope.md`)

| Target | Status |
|---|---|
| 0 fabricated facts in final packets | **Partly met**: 0 invented quotes (all 1,567 held-out quotes verbatim, 0 rejected; the API re-checks every cited quote). Not shown: the scorer flagged 12 verbatim quotes read as a claim the case does not have and 3 contradicted values, not yet reviewed (that needs the test notes), and only extractor output was measured, not final packets (`docs/design/extractor.md`) |
| ≥95% catch rate on injected errors | **Met**: 100% with both layers (96% by code alone) |
| ≥90% criteria agreement with gold labels | **Met**: 91% decision agreement on held-out cases |
| Measured handling-time reduction vs a baseline | **Not met**: no timed baseline of manual review yet |
| Recorded demo with a refusal and a blocked-error case | **In progress** |

**Limits:** synthetic charts (Synthea backgrounds and LLM-written notes), one policy, 47 held-out
cases (one case moves agreement by about 2 points), and the gold covers only the injected notes.

## How it works

```
order -> chart (EHR MCP, HAPI FHIR) -> extract (LLM quotes, code checks) -> policy engine (code)
      -> draft letter (LLM, cites facts only) -> verify (code, then an LLM from another family)
      -> nurse review (UI + API, quotes re-checked) -> submit (Submission MCP, FHIR PAS) -> payer
```

- **Orchestrator** (`agent/orchestrator/`): runs the steps in a fixed order, so the model never
  chooses what runs next. The worker polls the nurse API, runs new cases, redrafts returned ones
  with the nurse's comment, and reruns needs-info cases when the chart gets new documents.
- **Four MCP servers** (`mcp_servers/`): EHR (HAPI FHIR), Coding (ICD-10-CM / CPT), Payer Policy
  (reviewed policy JSON), Submission (Da Vinci PAS bundle to the mock payer).
- **Nurse review** (`api/`, `ui/`): every citation opens the source note with the quote
  highlighted. Approve, return to agent, request info or escalate. An approval covers one exact
  letter revision, and only an approved letter can be submitted.
- **Data** (`data/`): Synthea patients as background, plus a scenario spec per case that injects
  the lumbar workup and gives a known answer. 103 specs, 73 cases with notes, 341 notes.

More: [docs/architecture.md](docs/architecture.md), [docs/scope.md](docs/scope.md),
[docs/data-generation.md](docs/data-generation.md), [docs/design/](docs/design/).

## Run the demo on localhost

**You need:** Python 3.11+, Node 24, the data release unpacked (see [Getting the data](#getting-the-data))
and the demo reply caches (`demo-caches.zip` from the repo owner, unzipped at the repo root, giving
`eval/runs/cache/` and `eval/runs/demo-letters-cache/`). Docker is only needed for HAPI, or to run
the whole demo in containers (next section).

**Once:**
```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[services,dev]"      # macOS / Linux: .venv/bin/pip
cp .env.example .env                                  # NVIDIA_API_KEY only for live model calls
cd ui && npm install && cd ..
```

**Each time**, one terminal per line, from the repo root (Windows paths; on macOS / Linux use
`.venv/bin/python`):
```bash
.venv/Scripts/python -m uvicorn mock_payer.app:app --port 8090      # 1. mock payer
.venv/Scripts/python -m uvicorn api.app:app --port 8000             # 2. nurse API
cd ui && npm run dev                                                # 3. UI: http://localhost:3000
.venv/Scripts/python -m agent.orchestrator serve --bundles data/synthea/built --max-calls 3 \
    --replay-step extractor=eval/runs/cache \
    --replay-step drafter=eval/runs/demo-letters-cache \
    --replay-step verifier=eval/runs/demo-letters-cache              # 4. worker, polls every 10 s
.venv/Scripts/python scripts/demo/intake_demo_cases.py              # 5. register the 4 demo cases
```

Within about 10 seconds the worker delivers the four packets and they appear in the queue. Recorded
replies replay with no network. `--max-calls 3` lets "Return to agent" redraft live with any new
comment (it needs `NVIDIA_API_KEY`); use `--max-calls 0` for a fully offline run. The API keeps cases
in memory, so restarting it empties the queue: run step 5 again.

**Without the worker:** `python scripts/demo/e2e_harness.py mri-0001 mri-0003 mri-0005 mri-0107`
runs the same four cases in one process and prints every step, and `--api-url http://localhost:8000`
delivers them to a running API instead.

### Or with Docker: one command

**You need:** Docker Desktop, the data release unpacked, the demo caches unzipped and a `.env` (as
above; no Python or Node install). Then, from the repo root:
```bash
docker compose --profile demo up --build      # UI: http://localhost:3000
```
This builds two images (`infra/docker/`: one for the Python services, one for the UI; about 2 minutes
the first time, seconds after that) and starts the mock payer, the nurse API, the orchestrator worker
and the UI, then registers the four demo cases; they reach the queue in under a minute. The built
bundles, the reply caches and `.env` are mounted from your checkout, never copied into an image.
`Ctrl+C` stops it; `docker compose --profile demo down` removes the containers (the API keeps cases in
memory, so the next start begins fresh). The ports are the same as above, so stop a localhost run first.

HAPI is not part of the demo profile: its 2.5 GB heap does not fit next to it in Docker's default 4 GB,
and the demo reads charts from the bundle files. Start it on its own with `docker compose up -d hapi-fhir`.

**Charts from HAPI instead of bundle files:**
```bash
docker compose up -d postgres hapi-fhir      # FHIR base: http://localhost:8080/fhir
.venv/Scripts/python scripts/load_hapi.py --skip-empty
```
Then start the worker without `--bundles`. HAPI charts name some Synthea note authors that the
bundle files leave as "unknown", so their prompts differ from the recorded ones: allow
`--max-calls` once to record them.

## Getting the data
You do not need Synthea, the patient index or the builder: the repo owner publishes each data release as
a zip on the team shared drive and a git tag on `main`. The current release is **`data-v2`**: 79 assigned
cases (the 16 starting cases, the P3-P6 sprint packs and five P7 specs), 73 of them with clinical notes,
the 558 curated Synthea base patients the selector picks from, the Synthea hospital and practitioner
bundles, and the index files. Six bundles (mri-5001, 7004, 7006, 7007, 7011, 7015) still have empty note
slots, which the HAPI loader refuses, so load data-v2 with `--skip-empty` (step 3). `data-v1` (the 16
starting cases) is still valid.

1. **Download** `data-v2.zip` and `data-v2.zip.sha256` from the shared drive (`data-v2.manifest.json`
   is there too, for reference). Ask the repo owner for the folder link if you don't have it.
2. **Check out the matching code** and unpack (it verifies the zip's checksum and every file, and puts
   them in the gitignored `data/synthea/{index,pool,built}/`):
   ```bash
   git fetch --tags && git checkout data-v2
   python scripts/unpack_release.py /path/to/data-v2.zip
   ```
   Then `git checkout main` to keep working; the data stays in place.
3. **Start HAPI and load it** (Docker Desktop running; a few minutes):
   ```bash
   docker compose up -d hapi-fhir        # FHIR base: http://localhost:8080/fhir
   python scripts/load_hapi.py --skip-empty   # data-v2: skips the six cases without notes
   ```
   The loader waits for HAPI, loads the hospital and practitioner bundles first, then one transaction
   per case, and prints a verification table: every resource found by id, every conditional create
   matching exactly one resource, the case's injected resources and note texts as in the bundle.
   With data-v2 it first lists the six skipped cases and ends with `73/73 cases verified` (data-v1:
   `16/16`). It is safe to re-run (resources are written by id, so nothing is duplicated). Without
   `--skip-empty` it refuses the whole run if any bundle's note slots are still empty.
   `--verify-only` just checks. HAPI gets a 2.5 GB heap in `docker-compose.yml`; the default ran
   out of memory partway through the load.
4. **HAPI keeps its data inside the container.** `docker compose down` (or recreating the
   container) empties it; run step 3 again to reload. MinIO is not used yet and only starts with
   `docker compose --profile storage up`.

Each case's spec (with its expected decision) is `data/scenarios/<case>.json`, and its notes are in
`data/notes/<case>/`. Use only **dev** cases while building; test cases are for the evaluation run.

## Development
```bash
.venv/Scripts/python -m pytest -q          # tests (the HTTP layer is blocked in tests)
.venv/Scripts/ruff check .                 # lint (ruff 0.17.2, pinned)
python scripts/validate_schemas.py         # schemas, specs and policy integrity
bash scripts/ci_check.sh                   # what CI runs, in a fresh clone; run before every push
cd ui && npm test && npm run typecheck     # UI logic and types
```
Contributing rules (branches, PRs, review partners, spec authoring): [CONTRIBUTING.md](CONTRIBUTING.md),
[docs/teammate-quickstart.md](docs/teammate-quickstart.md), [docs/spec-writing-guide.md](docs/spec-writing-guide.md).

## Team and ownership
| Area | Built by |
|---|---|
| Synthetic data pipeline, evidence extractor and evaluation, orchestrator core (Langgraph), minor changes in nurse UI and API | Rohini (repo owner) |
| Drafter, both verifier layers, de-ID gateway, red team | Sonal |
| Policy engine, policy JSON, Policy and Coding MCP servers | Kari |
| Orchestrator worker | Catalina |
| EHR MCP server | Khush |
| Submission MCP, mock payer, nurse ui and API | Amiya |
| Scenario spec packs (test cases) | Rohini, Khush, Kari, Shanqin, Amiya, Sonal, Jaidev |

## Repo map
`schemas/` contracts · `mcp_servers/` four MCP servers · `agent/` pipeline (extraction, criteria,
drafting, verification, orchestrator, deid) · `policies/` reviewed criteria + source PDFs · `data/`
synthetic data, specs, notes · `mock_payer/` · `api/` nurse review API · `ui/` nurse review UI ·
`eval/` extraction evaluation and red team · `scripts/` data, loading and demo tools · `docs/`
