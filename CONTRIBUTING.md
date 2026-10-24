# Contributing
- **`main` is protected.** Work on a branch, open a pull request into `main`, and merge after **one
  approving review** and green CI. Never push to `main` directly.
- **Branches** are named after the workstream: `data-pipeline`, `ehr-mcp`, `policy-mcp`, `coding-mcp`,
  `extractor`, `drafter-verifier`, `orchestrator-eval`, `api-ui`. Use a sub-branch for a separate piece
  (`ehr-mcp/get-documents`, `specs/p2-boundaries`) and pull `main` into your branch daily.
- **Commit messages** start with the workstream: `[ehr-mcp] add get_conditions tool`.
- **Scenario-spec PRs** (anything under `data/scenarios/`) need **P3's approval**; P3 checks each spec
  against the policy PDF. Follow `docs/spec-writing-guide.md`.
- Keep CI green: run `make lint`, `make schemas` and `make test` (or the commands behind them) before
  opening a PR.
- Never commit PHI, secrets, `.env`, raw LLM logs, the Synthea pool or other gitignored data.
- Schema changes require updating `schemas/examples/` and docs.
- One GitHub Issue per task; link it in the PR.
- Data releases are git tags `data-v1` … `data-v4`, made on `main` after the release PR merges.
