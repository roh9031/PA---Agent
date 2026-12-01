# agent/verification/llm

Verifier LLM: a second model, from a **different family than the drafter** (ADR 0003), reads each
narrative sentence next to the exact quotes it cites and flags what code cannot see: a change of
meaning. Output is `verification.llm` in `schemas/review_packet.schema.json`.

```python
from agent.verification.llm.reviewer import review_letter

review = review_letter(LLMClient.for_step("verifier", temperature=0, max_tokens=8000),
                       letter_text, facts)
review.passed        # True / False; None if the reply was unusable (never counted as a pass)
review.problems      # [{"line", "sentence", "issue"}]
review.to_packet()   # {"passed", "model", "notes"}
```

It flags a sentence that is stronger or weaker than its quotes, reverses their meaning, moves an
event to another time (a note's date is when it was written, not when everything in it happened),
moves a condition to another person, states a plan as done, or adds something no quote contains.
It does not judge style or medical correctness. Code-written lines (request, criterion and
recommendation lines) are left to the deterministic verifier.

In the drafter: `draft_letter(..., reviewer=LLMClient.for_step("verifier"))` reviews every draft
that passes the deterministic verifier and sends objections back like the verifier's problems.
In the injected-error report: `python -m eval.redteam.run CASES --llm` asks it about every mutant
code missed and about each unchanged base letter (an objection there is a false alarm).

Model: `VERIFIER_PROVIDER` / `VERIFIER_MODEL`. The drafter runs on MiniMax
(`minimaxai/minimax-m3.1-flash`), so the verifier uses NVIDIA Nemotron
(`nvidia/nemotron-3.5-lightning-30b-a3b`); it reasons before answering (about 4-6k thinking tokens,
~40 s per call), so give it `max_tokens` 8000.

Tests: `tests/test_llm_verifier.py` (FakeProvider).

_Status: v0.1, prompt `verifier-llm-1`. First real probe (Nemotron): the hand-made C9 letter
passes with no objection; the planted "moderate" -> "severe" is flagged ("says severe-to-severe;
the quote says moderate-to-severe")._
