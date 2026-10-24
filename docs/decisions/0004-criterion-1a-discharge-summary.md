# ADR 0004: Criterion 1(a) requires a PT/chiropractic discharge summary

**Status:** accepted · **Applies to:** MRI lumbar policy (Capital Health Plan, UMWG 12/11/25)

## Context
The policy text contradicts itself on criterion 1(a):
- Body: active participation in PT or chiropractic-directed care "which must include at least 3 visits
  **and/or** a discharge summary".
- Footnote: conservative treatment "should include documentation of a minimum of 3 sessions of physical therapy
  or chiropractic care within the past 6 months which **INCLUDES** a discharge summary".

Read literally, the body is satisfied by 3 visits alone (or by a discharge summary alone); the footnote needs both.

## Decision
Use the strict footnote reading: criterion 1(a) is met only with **>= 3 PT/chiropractic sessions within the last
6 months AND a documented discharge summary**.

- It is a config flag, `require_discharge_summary`, default `true`
  (`GroundTruthConfig` in `data/generators/ground_truth.py`; `--lenient-discharge-summary` on its CLI).
- With the flag on, >= 3 sessions without a discharge summary is `INSUFFICIENT_EVIDENCE`, so the case
  becomes `NEEDS_INFO` (a fixable documentation gap), not `DENIED`. Fewer than 3 sessions is `NOT_MET`.
- With the flag off, >= 3 sessions OR a discharge summary is `MET`.
- Specs record visit dates and discharge-summary presence separately, so gold labels can be recomputed under
  either reading. The stored `expected.config` records which reading produced each label.
- The policy JSON encoding for the agent (`policies/mri_lumbar/`) must state the same reading explicitly.

## Consequences
The strict reading is the one a utilization reviewer is least likely to dispute, so the agent will ask for a
discharge summary rather than submit without one. If the payer or our clinical advisor confirms the lenient
reading, flip the flag and regenerate labels; no spec changes are needed.
