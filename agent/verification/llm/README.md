# agent/verification/llm

Verifier LLM: a second model, from a **different family than the drafter** (ADR 0003), reads each
narrative sentence next to the exact quotes it cites and flags what code cannot see: a change of
meaning. Output is `verification.llm` in `schemas/review_packet.schema.json`.

```python
from agent.verification.llm.reviewer import review_letter

review = review_letter(LLMClient.for_step("verifier", temperature=0, max_tokens=16000),
                       letter_text, facts, code_lines={1, 6, 7})
review.passed        # True / False; None if no usable reply came back after a retry
review.problems      # [{"line", "sentence", "issue"}]
review.to_packet()   # {"passed", "model", "notes"}
```

It flags a sentence that is stronger or weaker than its quotes, reverses their meaning, moves an
event to another time (a note's date is when it was written, not when everything in it happened),
moves a condition to another person, states a plan as done, or adds something no quote contains.
It does not judge style or medical correctness.

**Which lines it reads.** `code_lines` names the lines code wrote (the request line and the
conclusions); every other line is reviewed, tagged or not (an untagged one is shown as citing no
quote). The drafter always passes them. Without them (eval/redteam's frozen letters) it guesses
from the wording: tagged lines that do not start with "Request:" / "Recommendation:" or name a
criterion.

**An unusable reply** (an error, or a sentence left without a verdict) is asked again once; only
then is `passed` None. In the drafter that counts as an objection: the draft is not ready, another
draft is tried, and the packet shows `passed: false` with "the verifier LLM gave no usable
verdict", never `null`.

In the drafter: `draft_letter(..., reviewer=LLMClient.for_step("verifier"))` reviews every draft
that passes the deterministic verifier and sends objections back like the verifier's problems.
With `deid=Deidentifier.from_chart(patient, coverage)` (agent/deid), every call of both models goes
through the de-identification gateway, since both prompts carry chart quotes.
In the injected-error report: `python -m eval.redteam.run CASES --llm` asks it about every mutant
code missed and about each unchanged base letter (an objection there is a false alarm).

Model: `VERIFIER_PROVIDER` / `VERIFIER_MODEL`. The drafter runs on MiniMax
(`minimaxai/minimax-m3.1-flash`), so the verifier uses NVIDIA Nemotron
(`nvidia/nemotron-3.5-lightning-30b-a3b`); it reasons before answering (about 4-6k thinking tokens,
~40 s per call), so give it a large `max_tokens` (16000: at 8000 one review in the
measurement ran out of room, `stopped early: length`, and counted as unusable, never as a pass).

Tests: `tests/test_llm_verifier.py` (FakeProvider).

_Status: v0.1, prompt `verifier-llm-1`. Measured with `eval/redteam --llm` (Nemotron, the 3
committed base letters, 221 injected errors, 2026-12-02): both layers together caught 221/221;
the 14 errors code let through (6 meaning flips and overstatements, 6 wrong citations whose
values match, 1 date moved onto a note date, 1 fabricated finding) were all caught by the
verifier LLM, with 0 false alarms on the correct letters. The deterministic number is locked by
a test; this LLM run is recorded in `eval/redteam/results/` (see `eval/redteam/README.md`)._
