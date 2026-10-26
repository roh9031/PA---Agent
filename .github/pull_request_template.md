## What and why

## Checklist
- [ ] Opened from my own branch (never pushed to `main`)
- [ ] Tests added or updated; `python scripts/validate_schemas.py` and `python -m pytest -q` pass
  (code PRs: `ruff check .` too)
- [ ] No PHI, secrets, raw LLM logs or gitignored data committed
- [ ] Schemas/docs updated if contracts changed
- [ ] One reviewer assigned

### Scenario specs (if this PR touches `data/scenarios/`)
- [ ] Followed `docs/spec-writing-guide.md`; description and tags written, `expected` never hand-edited
- [ ] Specs are unassigned (no `patient_file`, no `expected`) and checked with `ground_truth --preview`
  and `python scripts/check_build.py`
- [ ] `python scripts/coverage_report.py` shows 0 tag errors
- [ ] **Self-checked every spec against the policy PDF** (quickstart 2.9 / guide step 9); one line per spec below
- [ ] Review partner requested (P1-P2, P3-P4, P5-P6, P7-P8); merge only after their approval and green tests

#### PDF self-check (one line per spec)
<!-- mri-2001: C1 duration, PDF criterion 1 "> 6 weeks", 43 d -> MET, checked -->
