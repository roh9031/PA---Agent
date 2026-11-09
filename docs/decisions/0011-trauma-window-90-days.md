# ADR 0011: "Within the last 3 months" for criterion 5 means 90 days

**Status:** accepted (an interpretation of the policy wording) · **Applies to:** MRI lumbar policy
(Capital Health Plan, UMWG 12/11/25), criterion 5 · **Implemented in:** `data/generators/ground_truth.py`
(`TRAUMA_DAYS = 90`)

## Context
Criterion 5 reads "Documentation of recent significant lumbar spine trauma **within** the last 3 months"
(the policy underlines "within"). The policy does not say how to count "3 months". Two readings are
reasonable and they disagree near the line:

- **Calendar months:** the trauma date is on or after the same day three months before the request.
  That window is 89 to 92 days long depending on which months it spans. For a request on 2026-05-10
  it starts 2026-02-10 (89 days), so trauma 91 days earlier (2026-02-08) is outside; for a request on
  2026-08-31 it starts 2026-05-31 (92 days), so trauma 91 days earlier (2026-06-01) is inside.
- **A fixed day count:** 3 months = 90 days, the same length for every request date.

ADR 0005 already lists "trauma within 3 months = 90 days" among the interpretations recorded in code,
but without the reasoning. The P5 boundary pair (mri-5002: 90 days, mri-5003: 91 days) depends on it,
and under the calendar reading mri-5003's answer would change with its assigned request date.

## Decision
- "Within the last 3 months" is **90 days, inclusive**, counted back from the PA request date
  (`mri_request_date`): trauma 90 days before the request meets C5, 91 days does not.
- The count is the same for every request date, so a spec's answer never depends on which date the
  selector assigns, and the 90/91 boundary pair tests exactly one line.
- 90 days is also the shortest common reading of "3 months", so a case labelled APPROVED is approved
  under every reading; only cases 91-92 days out could be approved by a calendar-month reviewer.

## Consequences
- `boundary:trauma_90_days` specs sit at 90 (APPROVED) and 91 (DENIED). Authors should not write other
  C5 cases 89-92 days out unless they are testing this line.
- The policy JSON encoding for the agent must state the same 90-day rule, or the agent will be scored
  against a different reading.
- This is an interpretation, not policy text. If our clinical advisor or the payer reads "3 months" as
  calendar months, change `TRAUMA_DAYS` (or make the window date-based) in `ground_truth.py`, bump
  `GROUND_TRUTH_VERSION`, regenerate labels and revisit the 91-day spec.
