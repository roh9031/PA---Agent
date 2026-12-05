# agent/drafting

Medical-necessity drafter: writes the letter (`review_packet.schema.json` `letter.text`), checks it
with the deterministic verifier and redrafts until it passes. Every claim carries a `[F#]` tag.

```python
from agent.drafting.drafter import draft_letter
from agent.llm.client import LLMClient

draft = draft_letter(LLMClient.for_step("drafter", temperature=0), extraction["facts"],
                     engine_result, policy, documents, coverage=extraction["coverage"],
                     reviewer=LLMClient.for_step("verifier", temperature=0, max_tokens=16000),
                     deid=Deidentifier.from_chart(patient, coverage_resources))
draft.letter                      # the letter text
draft.verification.to_packet()    # verification.deterministic for the review packet
draft.history                     # per attempt: the verifier's problems
draft.ready                       # passed verification, has a narrative and (with a
                                  # reviewer) the verifier LLM passed it: the only drafts an
                                  # orchestrator may present as verified
```

**The best failing draft is always returned** (so the nurse can see why it failed), with
`ready == False`; `narrative_missing` is set when no LLM call produced usable sentences. The
orchestrator must route a draft that is not `ready` as unverified, never as a finished letter.
Model sentences that cite no listed fact, or only say something is missing, are left out of the
letter (and reported back to the model): only code writes uncited lines.

Inputs: the extractor's facts and coverage (`schemas/extraction_result.schema.json`), the policy
engine's result (`agent/criteria` `evaluate()`), the policy JSON, and the note texts the facts'
spans index into (`{doc_id: text}` or the packet's `documents` list).

**Who writes what**

| Part | Written by |
|---|---|
| What the letter covers: per criterion, the policy leaves and the facts that decided them (`plan.py`) | code, from the engine result |
| The request line (`Request: MRI lumbar spine, without contrast (CPT 72148).`) | code, from the order fact |
| Narrative sentences, each with the fact ids it rests on (`{"sentences": [{"text", "facts"}]}`) | the LLM, from the plan's facts only |
| Conclusions: "These findings meet criterion 9 [..].", "Criterion 1 cannot be confirmed: a PT discharge summary is not documented.", gate and denial lines | code |

The LLM sees only the quotes of the facts the engine used (at most 3 per leaf, newest first, one per
distinct quote), marked DENIED / FAMILY / PLANNED where they are; it never names a criterion or a
result. Its sentences go through the verifier; problems in them are sent back with its draft
(`max_attempts`, default 3) and the draft with the fewest problems is kept. Problems in
code-written lines (e.g. a "not documented" line that contradicts the extractor's coverage, which
comes from upstream) cannot be fixed by a redraft and are left flagged for the nurse.

**A case the nurse returned** is drafted again with the review's comment:
`draft_letter(..., feedback=case["review"]["comment"])`. The comment is shown to the model on every
attempt as a request (reword, reorder, add or drop sentences), never as evidence: the letter is
verified exactly as without it, so a comment asking for something no quote states is left out
after the verifier flags it, and the code-written lines (request, conclusions, recommendation) do
not change. With `deid=` the comment is de-identified too. Without a comment the prompt is
unchanged, so saved replies still replay; `draft.run["nurse_feedback"]` records that one was used.

Model: `DRAFTER_PROVIDER` / `DRAFTER_MODEL` (`.env`). The verifier LLM must be a different family.

| File | |
|---|---|
| `plan.py` | `make_plan(engine_result, policy, facts)`: argued, documented, missing and unmet leaves; the order; the failed gate |
| `drafter.py` | the prompt (`drafter-1`), reply checks, letter assembly and the draft / verify / redraft loop |

Tests: `tests/test_drafter.py` (FakeProvider; plan, prompt, redrafts, NEEDS_INFO, gate denial).

_Status: v0.1. First real run (minimax-m3.1-flash, prompt drafter-1, dev cases with the extractor's
fixtures and the engine's output): mri-0107 (C9) passed on the first draft; mri-0003 (NEEDS_INFO)
passed except one code-written line, "the response to a medication trial is not documented", which
the verifier flags because the extractor found four responses (an engine/extractor disagreement on
`temporality: historical`, raised with P3 and P5)._
