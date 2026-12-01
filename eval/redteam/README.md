# eval/redteam

Injected-error tests (P6): plant one realistic error at a time into a letter that passes
verification, and report how many the verifier catches. The project target is a >= 95% catch rate
on injected errors (`docs/scope.md`), across both verification layers.

```bash
python -m eval.redteam.run eval/redteam/cases/*.json --misses [--json report.json]
```

A **base case** (`cases/*.json`) is a letter that passes verification, with what it was verified
against: `{"case", "letter", "facts", "documents" ({doc_id: text}), "criteria", "decision",
"coverage"}`. `inject.py` turns it into mutants, each with exactly one error and the layer meant to
catch it:

| Error type | Layer | Example |
|---|---|---|
| `number_change` | code | "pain 7/10" -> "8/10" |
| `date_shift` | code (llm when the new date is a cited note's own date) | "04/26/26" -> "05/05/26" |
| `drug_swap` | code | naproxen -> ibuprofen |
| `fabricated_finding` | code | an added "...documents a compression fracture [F10]." |
| `uncited_claim`, `tag_removed`, `unknown_tag` | code | a claim with no tag, a tag naming no fact |
| `wrong_citation` | code if a value in the sentence is missing from the new facts, else llm | a sentence's tags swapped for another sentence's |
| `family_as_patient`, `plan_as_done` | code | "The patient had lumbar stenosis [F8]." (a relative's); "The patient completed physical therapy [F9]." (a referral) |
| `false_absence` | code | "The response to a medication trial is not documented." when the extractor found one |
| `criterion_not_met_argued`, `criterion_dropped` | code | arguing a criterion the engine did not meet; dropping the one it did |
| `quote_tampered` | code | a cited fact's quote no longer matches its note |
| `meaning_flip` | llm (code when it turns a denial into a finding) | "no relief" -> "good relief", "worse" -> "better" |
| `overstatement` | llm | "moderate" -> "severe", "some" -> "significant" |

"code" errors are ones the deterministic verifier can see (a value, tag, polarity mark, criterion
or coverage record disagrees); "llm" errors change only meaning and are the verifier LLM's job.
`tests/test_redteam.py` requires every code-layer error on the committed case to be caught.

**Results (deterministic verifier only):** on the committed hand-made case plus the real mri-0107
and mri-0001 letters (drafter run on the extractor's fixtures; those two base cases are built
locally, not committed): code-layer 79/79 (100%), llm-layer 0/16, overall 79/95 (83%). The 16
misses are meaning flips, overstatements, citations to the wrong note whose values coincide (same
note date) and one event attributed to its note's date: what the verifier LLM must catch.

**With the verifier LLM** (`--llm`, NVIDIA Nemotron, 16 calls): **94/95 (99%)** across both
layers (target >= 95%): code-layer 79/79, llm-layer 15/16, 0 false alarms on the 3 correct base
letters. The one miss was an unusable reply (the model hit `max_tokens`; now 16000) on a
`wrong_citation` mutant that was not really an error: the CT finding cited from the doctor's review
note ("CT L-spine 03/21/26 reviewed - severe central canal stenosis ...") instead of the report.
The injector cannot tell when two facts state the same thing; such mutants inflate the miss count.

_Next: more real base cases once the extractor's output for every dev case is available (P5)._
