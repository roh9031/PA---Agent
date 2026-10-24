# ADR 0008: Urinary symptoms with a non-neurological cause do not satisfy criterion 2

**Status:** accepted · **Applies to:** MRI lumbar policy (Capital Health Plan, UMWG 12/11/25), criterion 2

## Context
Criterion 2 requires "objective neurological deficits as indicated by ANY of the following", and the first
item is "urinary urgency, frequency, retention, or overflow incontinence". Read literally, any urinary
frequency qualifies. But urinary frequency and urgency are very often explained by something else: a
urinary tract infection, a diuretic, pregnancy or benign prostatic enlargement. A symptom with a documented
non-neurological cause is not a neurological deficit, and the criterion's heading says the deficit must be
neurological. An extractor that matches "urinary frequency" literally would wrongly approve through C2.

## Decision
- Urinary symptoms whose documented cause is not neurological (e.g. a known UTI) do **not** satisfy C2.
- Specs encode them as a separate finding, `urinary_symptoms_non_neurologic`, which maps to no criterion.
  It takes the same `detail` vocabulary as the C2 urinary finding (`urgency`, `frequency`, `retention`,
  `overflow_incontinence`), and the notes state the explaining cause.
- `urinary_urgency_frequency_retention_or_overflow` remains the C2 finding, for urinary symptoms that are,
  or are suspected to be, neurological (e.g. retention with saddle anesthesia).
- `ground_truth.py` records the non-qualification in the case explanation.
- The policy JSON encoding for the agent must state the same rule, and the gold set includes at least one
  UTI-explained case (P8 #15 in docs/spec-writing-guide.md) so the agent is measured on this trap.

## Consequences
A case whose only urinary symptom has a documented non-neurological cause falls through to C1 or another
criterion. If our clinical advisor or the payer reads C2 more broadly, add the finding to C2 in
`ground_truth.py`, bump `GROUND_TRUTH_VERSION`, and regenerate labels.
