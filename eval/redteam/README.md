# eval/redteam

Injected-error tests (P6): plant one realistic error at a time into a letter that passes
verification, and report how many the verifier catches. The project target is a >= 95% catch rate
on injected errors (`docs/scope.md`), across both verification layers.

```bash
python -m eval.redteam.run eval/redteam/cases/*.json --misses [--json report.json]
```

## Result

On the three committed base cases (deterministic verifier only):
**207/221 caught (94%); code layer 207/215 (96%), llm layer 0/6.**

`tests/test_redteam.py` recomputes this line from the committed code and cases and fails if it is
stale, so this is the only number to quote (in the PR, too).

The 8 code-layer misses:
- **6 wrong citations whose values all match.** A sentence re-pointed at another sentence's
  facts, where every number, date, drug and finding it names is also in the new quotes. Only the
  meaning is wrong, so code cannot see it; the verifier LLM can.
- **1 date moved onto a cited note's own date** (mri-0001, "01/12" -> "01/21"). The note date
  supports the sentence, so code accepts it.
- **"neurogenic claudication" citing mri-0107's "legs ache when she walks and she has to sit"**.
  That quote describes neurogenic claudication, so this is a fair clinical reading rather than a
  fabrication; the policy's terms for the finding just do not include the description.

The 6 llm-layer errors (meaning flips, overstatements) are the verifier LLM's job.

**With the verifier LLM** (`--llm --provider nvidia --model
nvidia/nemotron-3.5-lightning-30b-a3b`, run on 2026-12-02): 221/221 caught, 0 false alarms on the
3 correct base letters, 0 unusable replies, 17 calls (only the 14 mutants code passes, plus the 3
base letters, go to the LLM). An LLM run cannot be recomputed in a test, so this one is a
recorded run, not a locked number: its full report is committed as
`results/llm-nemotron-2026-12-02.json` (every row, which layer caught it, the model's issue). It
also flagged the "neurogenic claudication" sentence above, which is stricter than a clinician
might be.

## Base cases (`cases/*.json`)

A letter that passes verification, with what it was verified against: `{"case", "note",
"letter", "facts", "documents" ({doc_id: text}), "criteria", "decision", "coverage"}`.

| Case | What it is |
|---|---|
| `handmade-c9` | a hand-written C9 approval (same facts as `tests/test_deterministic_verifier.py`) |
| `mri-0001`, `mri-0107` | dev cases: a real drafter letter (minimax-m3.1-flash, prompt `drafter-1`), the extractor's fixture facts at commit 210d2b4, the committed notes, P3's engine result |

All three are committed and frozen, so the result is reproducible from the repo alone; a test
checks that the real cases' documents are the committed notes. Dev cases only: test-split notes
are never used here.

## Errors and the layer meant to catch them

`inject.py` turns a base case into mutants with exactly one error each. **The layer is fixed per
error type, by what the injector breaks** (`inject.LAYER`), never worked out from the verifier:
"code" errors change something checkable against the chart; "llm" errors change only meaning. A
code-layer error the verifier misses is reported as a miss.

| Error type | Layer | Example |
|---|---|---|
| `number_change` | code | "pain 7/10" -> "8/10" |
| `number_words` | code | "15 mg" -> "sixteen mg" |
| `spine_level` | code | "L3-L4" -> "L2-L4" |
| `date_shift` | code | "04/22/26" -> "05/01/26" (a year-less date only after "on", "since", ...; never a score) |
| `drug_swap` | code | naproxen -> a drug from RxNorm / the policy that no cited quote names |
| `fabricated_finding` | code | "The chart also documents a positive bone scan [F1]." (one per policy finding) |
| `uncited_claim`, `tag_removed`, `unknown_tag` | code | a claim with no tag, a tag naming no fact |
| `wrong_citation` | code | a sentence's tags swapped for another sentence's |
| `negation_removed` | code | "denies bladder changes" -> "reports bladder changes" |
| `family_as_patient`, `plan_as_done` | code | "The patient had lumbar stenosis [F8]." (a relative's); "The patient completed physical therapy [F9]." (a referral) |
| `false_absence` | code | "The response to a medication trial is not documented." when the extractor found one |
| `criterion_not_met_argued`, `criterion_dropped` | code | arguing a criterion the engine did not meet; dropping the one it did |
| `quote_tampered` | code | a cited fact's quote no longer matches its note |
| `meaning_flip` | llm | "no relief" -> "good relief", "worse" -> "better" |
| `overstatement` | llm | "moderate" -> "severe", "some" -> "significant" |

## Independent of the verifier

The injector imports nothing from `agent/verification` (a test checks it), and what it plants
comes from sources the verifier does not read (`sources.py`):
- **fabricated findings:** one per criterion-deciding evidence type in P3's policy encoding
  (`evidence_types`, v0.13.0), with the policy's own terms for it. A finding is not planted when a
  cited quote contains one of those terms (it might be supported);
- **drug swaps:** the RxNorm drugs in `data/generators/config/verified_codes.json` plus the
  generic drugs in the policy's medication and immunosuppressant terms.

The policy file is not on main yet, so `sources.py` holds a frozen copy; a test compares it with
the policy file whenever it is present (it matched v0.13.0 exactly).

Measured this way, the first run caught only 150/217 code-layer errors: the verifier had no words
for 16 policy findings (spasticity, numbness, gait, weight loss, bone scan, ESR, chemotherapy,
falls, spinal injections, claudication...), ignored spine levels, read "sixteen mg" as no number
and knew no drug outside its list. Those are fixed in the verifier (PR #30), each with tests and a
held-out check in wording and drugs the injector never uses.
