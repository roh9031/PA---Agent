# ADR 0010: Weight loss with a documented cause does not satisfy criterion 3

**Status:** accepted · **Applies to:** MRI lumbar policy (Capital Health Plan, UMWG 12/11/25), criterion 3

## Context
Criterion 3 accepts "unexplained weight loss" as the support for a suspected malignancy. The policy's own
word is *unexplained*: weight lost on an intentional diet or a new exercise program has a documented cause
and is not a malignancy signal. The gold set needs this decoy (P4 #8 in docs/spec-writing-guide.md), but
the spec schema could not encode it: any `body_weight` reading 5% or more below baseline showed
`unexplained_weight_loss`, so the link rule demanded that finding, and notes could mention weight loss
only alongside it.

## Decision
- Weight loss whose documented cause is not a disease process (an intentional diet, an exercise program)
  does **not** satisfy C3.
- Specs encode it as a separate finding, `weight_loss_explained`, which maps to no criterion. It requires
  `detail` (`intentional_diet`, `exercise_program`) and `"note"` in `documented_in`: the notes must state
  the cause, or the chart reads as unexplained weight loss. The note writer is briefed with the cause and
  auto_check requires the quote to name it.
- A `body_weight` drop of 5% or more shows `weight_loss_explained` instead of `unexplained_weight_loss`
  when the spec lists `weight_loss_explained` on that day; a spec may not list both on one day.
- `ground_truth.py` records the non-qualification in the case explanation. No label changes, so
  `GROUND_TRUTH_VERSION` stays 1.5.
- The policy JSON encoding for the agent must state the same rule.

## Consequences
A case whose only C3 support is explained weight loss is DENIED through C3 (or falls to another
criterion). If our clinical advisor reads "unexplained" more loosely, add the finding to `C3_SUPPORT` in
`ground_truth.py`, bump `GROUND_TRUTH_VERSION`, and regenerate labels.
