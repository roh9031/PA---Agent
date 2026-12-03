# agent/verification/deterministic

Code checks on a drafted letter, no LLM: every claim must be supported by the text of the facts it
cites. Output is `verification.deterministic` in `schemas/review_packet.schema.json` (nurse API).

```python
from agent.verification.deterministic.verify import verify_letter, criteria_from_engine

result = verify_letter(letter_text, facts, documents,
                       criteria=criteria_from_engine(engine_result, policy),
                       decision=engine_result["decision"])
result.passed        # every check passed
result.problems      # [Problem(check, message, sentence, line)]: feedback for a redraft
result.to_packet()   # {"passed": ..., "checks": [{"name", "passed", "detail"}]}
```

| Check | Fails when |
|---|---|
| `tags` | a `[F#]` names no fact |
| `cited` | a sentence states something with no `[F#]` (fixed lines, headings and "X is not documented" are exempt) |
| `spans` | a cited note fact's quote is not the text at its span (`spans.verify_span`), or its document is missing |
| `numbers` | a number in the sentence (dose, score, grade, count, lab value; "fifteen mg" too) or a spine level ("L4-5" = L4, L5) is in no cited quote |
| `dates` | a date in the sentence is in no cited quote (or code-written date: a resource fact's dates, a note's own date) |
| `drugs` | a drug named in the sentence is in no cited fact (brand and generic names match; a drug the list lacks is still found by its naming stem: rituximab, tofacitinib, sirolimus) |
| `terms` | a finding that decides a criterion (discharge summary, fracture, fever, stenosis, cancer, numbness, gait, weight loss, ESR, injections, ...; `values.KEY_TERMS`) is in no cited quote; a denied finding ("denies numbness, fever and weight loss") is not a claim |
| `polarity` | a cited fact that is denied (`present: false`), about family (`subject: family`) or a plan (`temporality: planned`) is stated as the patient's present, completed fact |
| `criteria` | a MET criterion is not argued, or argued without any fact that decided it; a criterion that is not MET is argued as met; the decision disagrees with the criteria |

**Only chart text counts as support.** A note fact's `value` fields (number, count, date, drug) are
model output and are never used; a resource fact's fields are written by code and are.

| File | |
|---|---|
| `spans.py` | `verify_span(doc_text, fact)`: the quote is exactly the text at the span |
| `letter.py` | sentences and their `[F#]` tags (tags before or after the period, `[F2][F3]` or `[F2, F3]`) |
| `values.py` | dates, numbers (TID = 3, "x6" = 6, "twenty-five mg" = 25; codes ignored), spine levels, drug names, key findings |
| `verify.py` | the checks and `verify_letter` |

Letter conventions the drafter must follow are in `verify.py`'s docstring. Resource facts (no
offsets) are not span-checked here; whether the review packet carries them is open with the nurse
API owner.

Tests: `tests/test_deterministic_verifier.py` (a hand-made C9 case, one planted error per check).

_Status: v0.1. Not yet: checking "not documented" sentences against the extractor's coverage
records (needs the drafter's inputs), and the verifier LLM (`agent/verification/llm/`)._
