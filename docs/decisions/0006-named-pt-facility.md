# ADR 0006: Named PT programs in criterion 1(a) are examples, not a requirement (default)

**Status:** accepted · **Applies to:** MRI lumbar policy (Capital Health Plan, UMWG 12/11/25), criterion 1(a)

## Context
Criterion 1(a) requires "active participation in a physical therapy program (Center for Orthopedic & Sports
Physical Therapy [COSPT] Back and Neck Program or at Tallahassee Memorial Hospital Outpatient Rehab) OR active
participation in Chiropractic directed care". The parenthetical can be read two ways:

1. **Named facilities required.** PT counts only at COSPT Back and Neck or TMH Outpatient Rehab; PT anywhere
   else does not satisfy 1(a). This is a plausible network-steering rule for a regional plan.
2. **Examples only.** The parenthetical lists the plan's preferred local programs; any PT program counts.

Reasons for reading 2: the chiropractic alternative names no facility, so restricting PT alone would make PT
harder to satisfy than chiropractic care; the footnote restates the requirement as "a minimum of 3 sessions of
physical therapy or chiropractic care" with no facility; and our synthetic patients live in Massachusetts, where
a Tallahassee-only rule would fail almost every PT course for reasons unrelated to the test.

## Decision
- Default to **examples only**: config flag `require_named_pt_facility`, default `false`
  (`GroundTruthConfig` in `data/generators/ground_truth.py`; `--require-named-pt-facility` on its CLI).
- Specs record the program in an optional `rehab_courses[].facility`: `cospt_back_neck`,
  `tmh_outpatient_rehab`, or `other_pt_clinic`. Omitted means not documented. Only `physical_therapy` courses
  take a facility.
- With the flag on, a PT course at `other_pt_clinic` is `NOT_MET`, and a PT course with no documented facility is
  `INSUFFICIENT_EVIDENCE` (a fixable documentation gap -> `NEEDS_INFO`). This combines with the discharge-summary
  rule (ADR 0004): `NOT_MET` outranks `INSUFFICIENT_EVIDENCE`. Chiropractic courses are never restricted.
- The stored `expected.config` records the setting that produced each label. The policy JSON encoding for the
  agent must state the same reading.

## Consequences
Under the default, `facility` is texture for the note writer only. If the payer or our clinical advisor confirms
the restrictive reading, flip the flag and regenerate labels; specs should then carry `facility` on PT courses
so cases do not drift to `NEEDS_INFO`.
