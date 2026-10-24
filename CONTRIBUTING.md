# Contributing

## Until the spec sprint starts
- The repo owner is the only contributor and **commits directly to `main`**. No branches or PRs.
- Before every push: `bash scripts/ci_check.sh` (ruff, schema validation and pytest in a fresh clone
  without the gitignored Synthea data, exactly as CI runs them).

## From the spec sprint
- **Teammates work on their own branches**, named after the workstream or task: `specs/p2-boundaries`,
  `ehr-mcp/get-documents`. Pull `main` into your branch daily, and prefix commit messages with the
  workstream (`[specs] P2 duration boundary pair`).
- **Spec PRs** (anything under `data/scenarios/`) contain **unassigned** specs: no `patient_file`, no
  `expected`. Check each with `python -m data.generators.ground_truth --preview <spec>` and
  `python scripts/coverage_report.py` (0 tag errors). **P3 approves every spec PR** after checking it
  against the policy PDF. Follow `docs/spec-writing-guide.md`.
- **After merge, the repo owner runs the batch** (`python scripts/run_batch.py`: selector, final labels,
  build, coverage report) and commits the assigned, labelled specs to `main`.
- Other PRs need one approving review and green CI.

## Always
- Keep CI green (`make lint`, `make schemas`, `make test`, or `bash scripts/ci_check.sh`).
- Never commit PHI, secrets, `.env`, raw LLM logs, the Synthea pool or other gitignored data.
- Schema changes require updating `schemas/examples/` and docs.
- One GitHub Issue per task; link it in the PR or commit.
- Data releases are git tags `data-v1` … `data-v4` on `main`.
