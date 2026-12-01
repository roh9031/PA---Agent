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
~40 s per call), so give it a large `max_tokens` (16000: at 8000 one review in the
measurement ran out of room, `stopped early: length`, and counted as unusable, never as a pass).

Tests: `tests/test_llm_verifier.py` (FakeProvider).

_Status: v0.1, prompt `verifier-llm-1`. Measured with `eval/redteam --llm` (Nemotron, 3 base
letters, 95 injected errors): both layers together caught 94/95 (99%); the verifier LLM caught
15/16 of the errors code cannot see (every overstatement and meaning flip) with 0 false alarms on
the correct letters. The one miss was an unusable reply (max_tokens), on a mutant that was not
really an error (the same CT finding cited from the doctor's review note instead of the report)._
