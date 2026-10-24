# ADR 0007: Antalgic gait does not satisfy criterion 2

**Status:** accepted · **Applies to:** MRI lumbar policy (Capital Health Plan, UMWG 12/11/25), criterion 2

## Context
Criterion 2 requires "objective neurological deficits as indicated by ANY of the following", including
"gait abnormality (e.g., ataxic)". Notes for back pain very often say "antalgic gait", meaning the patient
limps to avoid pain. That is a gait abnormality in plain English, but it reflects pain, not a neurological
deficit, and the policy's example (ataxic) is neurological. An extractor or criteria evaluator that matches
"abnormal gait" literally would wrongly approve through C2.

## Decision
- Antalgic gait is **not** a C2 gait abnormality. Only neurological gaits qualify.
- Specs encode it as a separate finding, `antalgic_gait`, which maps to no criterion.
- `gait_abnormality` must carry a `detail` naming a neurological gait: `ataxic`, `steppage_foot_drop`,
  `spastic`, or `wide_based`. There is no `antalgic` value, so the schema rejects antalgic gait encoded as
  `gait_abnormality`.
- `ground_truth.py` records the non-qualification in the case explanation.
- The policy JSON encoding for the agent must state the same rule, and the gold set includes antalgic-gait
  cases (starting with `mri-0006`) so the agent is measured on this trap.

## Consequences
Cases whose only exam abnormality is a limp fall through to C1 or another criterion. If our clinical advisor
or the payer reads C2 more broadly, add the finding to C2 in `ground_truth.py`, bump `GROUND_TRUTH_VERSION`,
and regenerate labels.
