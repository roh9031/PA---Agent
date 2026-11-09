# ADR 0005: Ground-truth decision rule for scenario specs

**Status:** accepted · **Implemented in:** `data/generators/ground_truth.py`

## Decision
Each scenario's `expected_decision` is computed from the spec, never typed by hand:

1. **Gates first.** Member age >= 13 and an MD/DO orderer. A failed gate gives `DENIED` with
   `denial_reason` `administrative_age_not_eligible` or `administrative_orderer_not_eligible` (DC, NP, PA).
   A met criterion never overrides a failed gate. Criteria are still computed and reported, so the agent's
   criteria agreement is scored on these cases too.
2. **APPROVED** if any criterion C1-C10 is `MET`.
3. **NEEDS_INFO** if none is met but at least one is `INSUFFICIENT_EVIDENCE` (the activity is documented but a
   required piece is missing, e.g. no PT discharge summary, or no documented medication response).
4. **DENIED** with `denial_reason` `criteria_not_met` otherwise.

Inside C1, sub-requirements combine as ALL-of: any `NOT_MET` makes C1 `NOT_MET` (more documents cannot fix a
3-week history), else any `INSUFFICIENT_EVIDENCE` makes it `INSUFFICIENT_EVIDENCE`.

## What DENIED means
`DENIED` is the agent's **recommendation**, not a final determination: "criteria not met (or an administrative
gate failed); route to a physician reviewer." Under the policy only qualified reviewers make medical-necessity
determinations, and our system is administrative decision support with a human in the loop.

## Independence
The ground-truth function lives in `data/generators/`, apart from the agent's policy engine, and must not import
or be imported by `agent/` or `mcp_servers/`. Shared code would make evaluation circular. A test enforces this.

## Interpretations recorded in code
"Beyond 6 weeks" = more than 42 days; "last 6 months" = 183 days; trauma "within 3 months" = 90 days
(ADR 0011);
C7 "surgery within the past 6 months to 1 year" = within 365 days; C2 muscle weakness qualifies at MRC grade
<= 3; C8 "significant pain" uses the most recent pain score (>= 5).
