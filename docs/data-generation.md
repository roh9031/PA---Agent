# Synthetic data workflow

Synthea alone is NOT enough: it gives realistic structured baseline patients but thin notes and no control over
our specific scenarios. We generate from a **scenario spec**.

1. Define scenario variables per use case (onset, therapies, durations, outcomes, red flags, doc styles).
2. Sample ~120 `scenario_spec` JSON files per use case (`data/scenarios/`). The spec is ground truth.
3. Run Synthea for baseline patients (demographics, background conditions, encounters).
4. `data/generators/fhir_builder`: overlay spec facts (conditions, MedicationRequests, Observations) onto the patient; load into HAPI.
5. `data/generators/note_writer`: the LLM (via `agent/llm/client.py`, provider per step from `.env`) writes
   each planned note slot from the facts the spec puts on or before its date, with an evidence map of exact
   quotes; realism (abbreviations, typos, templated negatives, copy-forward) is written in, never changing
   a fact. Notes are committed under `data/notes/<case_id>/` and never regenerated without `--force`.
6. (Noise injection is part of step 5.)
7. `data/generators/auto_check`: code checks every draft against the spec (quotes verbatim, numbers, dates,
   drugs, forbidden / FHIR-only content, negated findings, discharge summaries, conflicts, texture that
   changes a treatment response or the symptom course); failing drafts
   are regenerated with the problems as feedback.
8. Human spot-review (~25%). Dev/test split. Test split mostly hand-written by teammates.
9. Gold labels = expected facts + criteria results computed from the spec.

Humans do: scenario variables, policy encoding review, spot-review, hand-written test cases, advisor review.
