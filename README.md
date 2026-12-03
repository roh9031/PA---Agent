# PA Agent: Autonomous Prior Authorization Agent

An AI agent that gathers chart evidence, checks it against structured payer criteria, drafts a fully cited
prior-authorization packet, verifies it with deterministic code plus a second LLM, and routes it to a nurse
for approval before submission to a **mock** payer. Built for NU Launch Labs.

> **Synthetic data only. No real PHI. Administrative decision support, not clinical decision-making.**

## Core principle
The LLM never invents facts. It extracts quotes with character offsets; code verifies every quote, date,
lab value and drug before anything reaches a nurse.

## Scope
- **Use case A:** MRI lumbar spine (built end to end first)
- **Use case B:** step-therapy drug (policy and data from week 3; joins after the week-9 gate)
- Out of scope: real PHI, real EHR/payer integrations, autonomous submission, appeals, full CPT redistribution

See [docs/scope.md](docs/scope.md), [docs/architecture.md](docs/architecture.md), [docs/timeline.md](docs/timeline.md).

## Quick start
```bash
cp .env.example .env
make up          # postgres, hapi-fhir (http://localhost:8080/fhir), minio
make schemas     # validate JSON schemas
make test
```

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
3. **Start HAPI and load it** (Docker Desktop running; about a minute):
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
   `--verify-only` just checks.
4. **HAPI keeps its data inside the container.** `docker compose down` (or removing the container)
   empties it; run step 3 again to reload.

Each case's spec (with its expected decision) is `data/scenarios/<case>.json`, and its notes are in
`data/notes/<case>/`. Use only **dev** cases while building; test cases are for the evaluation run.

## Team and ownership
| Workstream | Owner | Backup |
|---|---|---|
| EHR / data | TBD | TBD |
| Policy / coding | TBD | TBD |
| LLM pipeline | TBD | TBD |
| Orchestration / UI / eval | TBD | TBD |

## Repo map
`schemas/` contracts · `mcp_servers/` four MCP servers · `agent/` pipeline · `policies/` reviewed criteria ·
`data/` synthetic data + gold set · `mock_payer/` · `api/` · `ui/` · `eval/` · `infra/` · `docs/`
