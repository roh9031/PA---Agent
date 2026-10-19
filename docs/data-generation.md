# Synthetic data workflow

Synthea alone is NOT enough: it gives realistic structured baseline patients but thin notes and no control over
our specific scenarios. We generate from a **scenario spec**.

1. Define scenario variables per use case (onset, therapies, durations, outcomes, red flags, doc styles).
2. Sample ~120 `scenario_spec` JSON files per use case (`data/scenarios/`). The spec is ground truth.
3. Run Synthea for baseline patients (demographics, background conditions, encounters).
4. `data/generators/fhir_builder`: overlay spec facts (conditions, MedicationRequests, Observations) onto the patient; load into HAPI.
5. `data/generators/note_writer`: LLM drafts 3-8 notes per case from the spec, using varied personas/styles/models.
6. `data/generators/noise_injector`: typos, abbreviations, date formats, copy-forward, contradictions, missing info.
7. `data/generators/auto_check`: code confirms every spec fact appears in the notes; failures regenerate.
8. Human spot-review (~25%). Dev/test split. Test split mostly hand-written by teammates.
9. Gold labels = expected facts + criteria results computed from the spec.

Humans do: scenario variables, policy encoding review, spot-review, hand-written test cases, advisor review.
