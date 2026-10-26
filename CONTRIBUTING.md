# Contributing

## Team rule: never push to `main`
GitHub has **no branch protection** on this repo, so a push to `main` would go straight in. That makes it
a team rule: **never push to `main`. Every change goes through a pull request** from your own branch,
spec or code. The only direct commits to `main` are the repo owner's batch, notes and release commits
(the results of `scripts/run_batch.py` after your PRs merge).

New to the repo? Start with `docs/teammate-quickstart.md`: setup and the exact commands for one spec.

## Branches and pull requests
- **Work on your own branch**, named after the workstream or task: `specs/p2-boundaries`,
  `ehr-mcp/get-documents`. Pull `main` into your branch daily, and prefix commit messages with the
  workstream (`[specs] P2 duration boundary pair`).
- **Spec PRs** (anything under `data/scenarios/`) contain **unassigned** specs: no `patient_file`, no
  `expected`. Check each with `python -m data.generators.ground_truth --preview <spec>` and
  `python scripts/coverage_report.py` (0 tag errors). Follow `docs/spec-writing-guide.md`.
- **Self-check every spec against the policy PDF before opening the PR (required)**:
  `policies/mri_lumbar/MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf`, as in the guide's step 9, with
  one line per spec in the PR description.
- **Each spec PR needs one approval from the author's review partner:**

  | Pair | |
  |---|---|
  | P1 and P2 | review each other's spec PRs |
  | P3 and P4 | |
  | P5 and P6 | |
  | P7 and P8 | |

  **P3 remains the contact for policy questions** (what the PDF means, a label you think is wrong).
- **Merge only after the partner's approval and green tests**, then delete the branch.
- **After merge, the repo owner runs the batch** (`python scripts/run_batch.py`: selector, final labels,
  build, coverage report) and commits the assigned, labelled specs to `main`.
- Other PRs need one approving review and green CI.

## Always
- Keep CI green (`make lint`, `make schemas`, `make test`, or `bash scripts/ci_check.sh`).
- Never commit PHI, secrets, `.env`, raw LLM logs, the Synthea pool or other gitignored data.
- Schema changes require updating `schemas/examples/` and docs.
- One GitHub Issue per task; link it in the PR or commit.
- Data releases are git tags `data-v1` … `data-v4` on `main`.
