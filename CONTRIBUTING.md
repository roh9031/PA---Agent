# Contributing
- Commit directly to `main` and push. No feature branches; pull requests only when the repo owner asks
  for one (e.g. at a milestone).
- Keep CI green: run `make lint`, `make schemas` and `make test` before pushing.
- Never commit PHI, secrets, `.env`, or raw LLM logs.
- Schema changes require updating `schemas/examples/` and docs.
- One GitHub Issue per task; reference it in the commit message.
