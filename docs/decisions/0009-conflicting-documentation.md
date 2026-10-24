# ADR 0009: Conflicting documentation makes the affected criterion step INSUFFICIENT_EVIDENCE

**Status:** accepted · **Applies to:** MRI lumbar ground truth (`data/generators/ground_truth.py` 1.4)

## Context
Real charts contradict themselves: one note dates the onset to 8 weeks ago, another to 4; FHIR lists six
PT visits while a note says four; the clinician documents "no relief" while the patient reports relief;
one note documents saddle anesthesia and a later one denies it; a note just says "did some PT". A reviewer
cannot decide a criterion on contradictory evidence without asking, and an agent that silently picks one
version would be graded right or wrong by luck. Until now a spec could hold only one value per fact, so
these documentation traps (P7 #6, #7, #11, #15) were not expressible.

## Decision
- A spec lists conflicts in `documentation.conflicts`. Each entry names one `fact`, its competing `values`
  and optionally where each is documented (`sources`). The spec's own field stays the value the builder
  writes to FHIR and must be one of `values`; the note writer writes the others into the notes.
- Supported facts in v1, each **scoped to its own criterion step**:

  | fact | affects |
  |---|---|
  | `onset_days_before_request` | C1 duration |
  | `rehab_visit_count` (with `course`) | C1(a) |
  | `rehab_visits_unquantified` (with `course`, no values: "did some PT") | C1(a) |
  | `medication_outcome` (with `trial`) | C1(c) only, never "failed to improve" |
  | `finding_present` (with a C2 `finding`, values `[true, false]`) | C2 |

- The answer key evaluates the affected step once per value. **If the results differ, that step becomes
  `INSUFFICIENT_EVIDENCE`**; the usual combination rules then apply, so the case is NEEDS_INFO unless
  another criterion is met (a met criterion still beats missing evidence). If every value gives the same
  result, nothing changes. A course with unquantified visits is `INSUFFICIENT_EVIDENCE` for 1(a).
- **Every conflict adds a flag** to `expected.flags` (`conflicting_evidence:<fact>[:<course|trial|finding>]`),
  whether or not it changed a result, so the agent can be graded on noticing it.
- Conflicts on C3-C10 findings and on muscle-weakness grades are not supported yet.

## Consequences
NEEDS_INFO becomes reachable for C2, in addition to C1. A conflict whose values agree on the result (e.g.
6 vs 4 PT visits, both at least 3) keeps the decision but still expects the agent to flag it. Extending the
rule to C3-C10 later needs a new version of this ADR and a `GROUND_TRUTH_VERSION` bump.
