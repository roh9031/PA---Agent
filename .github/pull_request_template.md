## What and why

## Checklist
- [ ] Tests added or updated; `make lint`, `make schemas`, `make test` pass
- [ ] No PHI, secrets, raw LLM logs or gitignored data committed
- [ ] Schemas/docs updated if contracts changed
- [ ] One reviewer assigned

### Scenario specs (if this PR touches `data/scenarios/`)
- [ ] Followed `docs/spec-writing-guide.md`; description and tags written, `expected` never hand-edited
- [ ] Specs are unassigned (no `patient_file`, no `expected`) and checked with `ground_truth --preview`
- [ ] `python scripts/coverage_report.py` shows 0 tag errors
- [ ] P3 requested as reviewer (spec PRs need P3's approval)
