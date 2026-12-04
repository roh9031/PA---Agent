# Evidence extractor: design proposal (P5)

**Status:** proposal, not built. Branch `extractor`. Owner: P5 (evidence extractor).
Needs agreement with **P3** (policy engine, consumes the facts) and **P6 / Sonal** (drafter, cites
them as `[F#]`); the open points are marked **[P3]** / **[P6]** / **[P2]**.

## 0. Decisions (repo owner, 2026-11-15)

P3, P6 and P2 left the open points below to the repo owner; these are now the contract.

1. **Fact kinds and value shapes** are those in sections 4 and 5. `schemas/fact.schema.json` grows
   additively (new `type` values, `source.kind`, value attributes); the old values stay valid.
   A new `schemas/extraction_result.schema.json` wraps the facts with coverage records and a run header.
2. **Conflicts arrive as several facts**, one per value and source; the extractor never resolves them.
3. **The extractor reports attributes and the engine decides**: mechanism of injury, specialty,
   credential, polarity, subject (patient / family), temporality, stated cause. "Significant
   trauma", "eligible evaluator" and "explained" are P3's calls.
4. **Note window:** the LLM reads notes dated within **365 days before the MRI order**
   (`ServiceRequest.authoredOn`); 365 rather than 183 so C7's "surgery within a year" operative and
   follow-up notes are read. Older history comes from structured Conditions, Procedures and
   MedicationRequests only. A red flag that exists only in an older note is treated as historical.
5. **Citations:** `fact_id`s (F1, F2, ...) are stable within one run; the drafter cites only the ids
   it is given and gets the coverage records to write "not documented" sentences. `source` carries
   the real FHIR resource id, so a citation points at the chart, not at the prompt's opaque id.
6. **Sanitizing** happens in the chart reader (section 2); P2's EHR MCP should apply the same rules.
7. **Data issue, fixed on `main` (2026-11-19):** the builder coded FHIR exam Observations with the
   spec's own finding names (`urn:pa-agent:finding`, display "pain worse standing or extension"),
   handing the agent the answer key's categories. Exam Observations now use clinical wording
   ("Low back pain worse with standing and lumbar extension", "Babinski sign positive (extensor
   plantar response)") with a verified SNOMED code where one fits, and the builder's validator
   fails any bundle whose display text carries a spec finding name. Of the 16 dev cases only
   mri-0107 had one; it was rebuilt.
8. **Models:** `minimaxai/minimax-m3.1-flash` first (section 9); compare
   `nvidia/nemotron-3.5-lightning-30b-a3b` at the first milestone.

## 1. Job and boundaries

Given one case, produce every policy-relevant fact the chart supports, each tied to an exact,
machine-checkable source, plus an explicit **not found** for each required fact the chart does not
support. The extractor states what the chart says; it never decides a criterion (that is P3's
engine) and never resolves a conflict (ADR 0009: it reports every value with its source).

Core rule (CLAUDE.md): the LLM never invents facts. It proposes quotes; **code** locates each quote,
computes the offsets and rejects anything that is not verbatim.

## 2. Input: the chart, and only the chart

`agent/extraction/chart.py` is a stand-in for P2's EHR MCP until it exists, with the same shape the
MCP will return, so swapping it later is a one-line change.

- **Reads:** one built bundle, `data/synthea/built/<case>.json` (or, later, the EHR MCP for a patient
  id). Nothing else.
- **Never reads** `data/scenarios/` (spec, `expected`, tags, description), `data/notes/` (gold
  evidence maps hold the note writer's briefing, which is derived from the spec) or any index file.
  Enforced three ways: the module takes a bundle dict, not a path; a test scans `agent/extraction/`
  for those paths and imports (like the existing ground-truth independence test); and the eval
  harness passes the extractor a sanitized copy only.
- **Sanitizes before anything is shown to the model**, because the built bundle leaks the answer:
  - drop every `meta.tag` with a `urn:pa-agent:*` system (`injected`, `case-id`, `note-slot`,
    `payer-relabelled`);
  - drop `urn:pa-agent:*` identifiers (`note-slot` "mri-0001:note-0", practitioner roster ids);
  - replace resource ids with opaque per-run ids (`N1`, `N2` for notes; `R1`... for resources), kept
    in a private map for the output. Injected ids are uuid5 and Synthea's are not, so the raw ids
    alone would tell a model which notes were injected. **[P2]** the EHR MCP should do the same, or
    the agent sees the leak in production too.
- **Builds the chart view:**
  - **Notes:** every DocumentReference with a text/plain attachment, base64-decoded to a Python `str`;
    offsets are indices into exactly that string (no newline or whitespace normalisation). Each note
    carries its date, type display (LOINC), author name and credential, encounter type and
    `description`.
  - **Structured data:** Conditions, Encounters (with type and practitioner role/specialty),
    MedicationRequests, Observations (pain scores, vitals, labs with reference range and flag),
    Procedures, DiagnosticReports/ImagingStudies (conclusion text), the MRI ServiceRequest (CPT,
    reason codes, requester credential), Coverage, Patient birth date and sex.

**Note volume.** A case has 3-15 injected notes plus about 20 Synthea notes spanning 10 years
(mri-0001: 25 notes). Sending all of them to the LLM wastes credits. Proposal: LLM-read every note
dated inside the policy's longest window that matters for the episode (the 183-day lookback, plus the
episode), and handle older history (cancer, prior surgery, RA, HIV, IV drug use) from the structured
Conditions/Procedures deterministically. **Risk to discuss:** a red flag recorded only in an old
note (P7 #12 `historical_finding`, a resolved cauda equina "2015") would then be found only if it is
also structured; that is arguably correct (it is historical), but it is a choice. **[P3]**

## 3. Two extraction paths

1. **Deterministic (code, no LLM)** for structured resources: labs with flags, temperatures, weights,
   pain-score Observations, encounters and their specialties, procedures, conditions with onset and
   abatement, MedicationRequests (status, period, requester), the order's CPT / ICD-10 codes and the
   orderer's credential. Exact by construction, free, and the only path for FHIR-only evidence
   (mri-0104's ESR, P7 #10).
2. **LLM** for note text only: one call per note (notes are 1-4k characters; per-note calls keep the
   prompt small, make retries cheap and keep offsets unambiguous). The model returns, per fact, the
   fact kind, its normalized value, the **quote** and the note id. It never returns offsets.

## 4. Output

Facts follow `schemas/fact.schema.json`: `fact_id` (F1, F2, ...), `type`, `value`, `source {doc_id,
char_start, char_end}`, `quote`. Plus one **coverage record per required fact kind**:
`{"kind": "rehab_discharge_summary", "status": "found" | "not_found", "fact_ids": [...],
"searched": ["N1", "N3", ...]}`. `not_found` is a first-class answer (INSUFFICIENT_EVIDENCE is always
valid); a kind the extractor never looked for is a bug.

Schema changes needed (each is a contract change: `schemas/examples/`, docs, CONTRIBUTING):

- **`type` enum is too small.** Today: condition_onset, failed_therapy, medication, lab, red_flag,
  imaging, other. Proposed: `symptom_onset`, `symptom_course`, `pain_character`, `pain_score`,
  `evaluation`, `medication_trial`, `medication_response`, `rehab_course`, `rehab_visit`,
  `rehab_discharge_summary`, `adl_interference`, `activity_modification`, `red_flag`, `lab`, `vital`,
  `imaging`, `history`, `procedure`, `injury`, `order`, `other`. **[P3]** the engine keys on these;
  **[P6]** the drafter groups citations by them.
- **Structured sources have no character offsets.** Add `source.kind: "note" | "resource"`; for a
  resource, `{resource_type, resource_id, path}` (e.g. `Observation/R12`, `valueQuantity.value`) and
  a `quote` that is the canonical rendered value (`"ESR 72 mm/h (H)"`), verified by re-rendering the
  resource rather than by span.
- **Negation and attribution in `value`:** `{"present": true|false, "subject": "patient" |
  "family", "temporality": "current" | "historical"}` for findings and history, so "denies saddle
  anesthesia", "mother had breast cancer" and "cauda equina 2015, resolved" become facts with the
  right polarity instead of being dropped or, worse, extracted as positives (P7 #1-3, #12).
- **Coverage records** (above) and a run header (model, prompt version and hash, per-call usage from
  `LLMClient.calls`).

## 5. What to extract (aligned with the policy)

| Kind | Policy | Source | Notes |
|---|---|---|---|
| symptom onset (date or duration + anchor date) | C1 "> 6 weeks" | notes, Condition onset | every distinct value with its source; conflicts kept (ADR 0009) |
| symptom course (improving / unchanged / worsening) | C1 "failed to improve" | notes | |
| pain type and location (axial / radicular, side) | C3 "localized lumbar pain" | notes | |
| pain scores with date | C8 "at least 5" (latest) | Observations, notes | |
| evaluations: date, specialty, credential | C1(b); gate (MD/DO) | Encounters, PractitionerRole, notes | physiatry, ED, chiro are not 1(b) evaluators; that is P3's call, but the extractor must report specialty faithfully |
| medication trials: drug, dose, start/end | C1(c) "trial use of" | MedicationRequests, notes | |
| medication responses | C1(c) "documentation of the response" | notes | `undocumented` must come out as not_found, not guessed |
| PT/chiro course: type, facility, visit count, dates, plan of care | C1(a) "at least 3 visits" | Encounters/Procedures (97162/97110/98940), notes | count encounters deterministically; note counts are separate facts (P7 #4 copy-forward, #7 source conflict, #11 vague "did some PT") |
| rehab discharge summary present | C1(a) and footnote | DocumentReference type + text | |
| ADL interference / activity modification | C1(d) | notes | |
| red flags C2 (each deficit, MRC grade, reflex side, gait type) | C2 | exam Observations, notes | antalgic gait and UTI-explained urinary symptoms are facts too, with their attribution, so P3 can reject them (ADR 0007, 0008) |
| C3: suspicion of malignancy, cancer history, weight change, suspicious lesion | C3 | notes, Conditions, weight Observations, imaging | weight-loss explanation (ADR 0010) as a fact attribute |
| C4: immunosuppressant meds (with dates), RA / lupus / AS / MS / ALS / HIV | C4 | MedicationRequests, Conditions, notes | a completed course is reported with its end date |
| C5: trauma event, mechanism, date | C5 (90 days, ADR 0011) | ED Encounter/Condition, notes | strain vs trauma is P3's call; report mechanism verbatim |
| C6: suspicion of infection, fever, ESR, recent spinal surgery/injection, IV drug use, other infection | C6 | vitals, labs, Procedures, Conditions, notes | |
| C7: prior surgery (type, level, date), new symptoms, complication, hardware concern | C7 | Procedures, imaging, notes | |
| C8-C10: imaging findings, claudication, standing/extension pain, wide-based gait / Romberg, cyst/mass, Schmorl's, Paget's | C8-C10 | DiagnosticReports, notes | |
| order: CPT, ICD-10 codes (incl. retired M54.5), orderer credential/specialty, date | gates, P7 #8 | ServiceRequest | |
| conflicts | ADR 0009 | all of the above | the extractor never picks a value; two facts with different values and sources are the conflict signal **[P3]** |

**To agree with P3:** the fact-kind list and value shapes above; that conflicts arrive as multiple
facts, not a resolved value; who decides "significant trauma", "ineligible evaluator", "explained"
findings (proposal: the extractor reports attributes, the engine decides); the old-note window.

**To agree with P6 (Sonal):** `[F#]` ids are stable within a run only; the drafter cites the fact
ids it is given and never quotes text the extractor did not return; whether the drafter needs the
coverage records to write "not documented" sentences.

## 6. Span check

Reuse `agent/verification/deterministic/spans.py` (`verify_span(doc_text, fact)`) and grow it there,
since the verifier will run the same check on the drafter's citations:

1. The model returns `{note_id, quote, occurrence_hint}`; code finds the quote in that note's text
   (`str.find`, then every occurrence). One occurrence: take it. Several: use the hint (the preceding
   words the model gave) or the occurrence nearest the other facts from the same note; if still
   ambiguous, keep the first and record `ambiguous: true`.
2. Not found verbatim: **rejected** (counted, logged, never emitted). No fuzzy matching in the
   extractor; a near-miss quote is a model error, and a fuzzy matcher would hide made-up text.
   (Optional retry once per note with the rejected quotes listed, as the note writer does.)
3. Every emitted note fact passes `verify_span` against the sanitized note text; resource facts pass
   a re-render check. A test asserts no fact leaves the extractor without passing.
4. Value checks in code where possible: numbers, dates and doses in `value` must appear in the quote
   (reuse the note checker's number/date parsing ideas, not its spec-dependent parts).

## 7. Evaluation (dev cases only)

`eval/extraction/` (not under `agent/`, so the agent never imports gold).

- **Which cases:** only `split == "dev"`. The harness reads the split through one function,
  `dev_cases()`, which opens each spec only to read `split` (and, for dev cases, `findings`; see
  below) and returns case ids; it refuses a test
  case id even if passed explicitly. Test-split notes and evidence maps are never opened (a test
  patches `open` and fails on any `data/notes/<test case>/` path). Today all 16 noted cases are dev;
  test-split notes, when they exist, are spot-checked by a teammate, never by this loop (CLAUDE.md).
- **Gold:** the 593 quoted evidence entries in the 72 dev notes (`note-N.evidence.json`:
  `{fact, quote, start, end}`), about 20 fact kinds: onset, pain_character, symptom_course, adl,
  activity_modification, pain_score:<date>, evaluation:<date>:<specialty>, medication:N (start,
  outcome), rehab:N (visits, visit:<date>, discharge_summary, outcome, plan), finding:N,
  chart:{labs, vitals, imaging, history, procedures, injuries, background_meds}:N, conflict:N:M,
  mri_order. Gold note ids map to bundle DocumentReferences by the `docref` in each evidence file's
  slot (evaluation side only).
- **Gold quotes exist only for notes.** FHIR-only evidence (a finding with `documented_in: ["fhir"]`,
  e.g. mri-0104's ESR, P7 #10) never appears in any note, so it has no gold quote. It is evaluated
  against the **spec's findings with `documented_in` containing `"fhir"`**: each such finding must be
  matched by a resource-sourced fact of the compatible kind, on the same day (findings with both
  `"fhir"` and `"note"` count for both paths). This is **evaluator side only**: `eval/extraction/`
  reads `findings` from the dev specs through the same guarded loader as `split`, and nothing from
  the spec ever reaches the extractor's input, prompts or code.
- **Mapping gold to extracted:** a gold entry is **matched** by an extracted fact in the same note
  whose span overlaps it (character overlap, at least half of the shorter span) and whose type is
  compatible with the gold kind (a fixed table: `medication:N:outcome` -> `medication_response`,
  `rehab:N:discharge_summary` -> `rehab_discharge_summary`, `finding:N` -> `red_flag`, ...). One gold
  entry can be matched by one fact; ties go to the larger overlap.
- **Metrics:**
  - **fact recall** = matched gold quotes / gold quotes, overall and per kind and per criterion;
  - **quote validity** = facts passing the span check / facts proposed by the model (before
    rejection); target 100% after rejection by construction, so the number tracked is the model's
    raw rate;
  - **made-up facts** (target 0): an emitted fact that is verbatim but asserts something the case
    does not have: a positive red flag, history or treatment that maps to no briefed fact of that
    note (the evidence map's `facts`, MUST and MAY), or a value that contradicts the matched gold fact
    (wrong number, wrong drug, wrong polarity: "denies saddle anesthesia" extracted as present). Each
    is listed for review, never just counted;
  - **not-found accuracy:** for each required kind, `not_found` when the case has no such fact and
    `found` when it has one (e.g. mri-0003's missing discharge summary must be `not_found`);
  - **FHIR-evidence recall** = spec findings documented in `"fhir"` matched by a resource-sourced
    fact / all such findings (see Gold above), plus, as a secondary check, coverage of the bundle's
    case-tagged injected resources (the evaluator reads the tags; the extractor never sees them).
- **Report:** per case and overall, written to a gitignored `eval/runs/<timestamp>/` with the model,
  prompt hash and token usage.

## 8. Credit-aware dev loop

- **Fake first:** every code path runs with `FakeProvider` (canned replies built from gold quotes)
  in tests and in a `--dry-run` eval, at zero credits.
- **Response cache:** a gitignored on-disk cache keyed by (model, prompt version, prompt hash), so
  re-running the evaluator after a code-only change costs nothing; `--no-cache` to force.
- **Iterate on 1-2 dev cases:** mri-0001 (C1 APPROVED, 5 notes, every C1 kind) and mri-0104 (C6
  with an FHIR-only ESR and an IV drug use history); add mri-0008 (FHIR 6 vs notes 2 conflict) when
  working on conflicts. About 5-12 LLM calls per iteration.
- **Milestone runs only on all 16 dev cases:** about 72 injected notes plus the in-window Synthea
  notes, roughly 80-110 calls. A `--max-calls` budget aborts a run before it overspends; the run
  header records calls and tokens.
- **Model comparison** is part of the first milestone: run the same 2 dev cases on each candidate
  model and keep the best two (by recall, quote validity and made-up facts), from different families.

## 9. Models (NVIDIA provider, probed 2026-11-08)

`/v1/models` lists 84 models, but that is NVIDIA's catalogue, not what this key can call. A 60-token
probe of ten instruction-following candidates found:

| Model | Result |
|---|---|
| minimaxai/minimax-m3.1-flash | answers in about 2 s; passed the structured-output test call (valid JSON, verbatim quote) |
| nvidia/nemotron-3.5-lightning-30b-a3b | answers, but spent its whole 60-token budget reasoning; needs a larger `max_tokens` |
| mistralai/mistral-large-4-1t-a52b, deepseek-ai/deepseek-v4.1-flash, openai/gpt-oss-20b, google/gemma-4-31b-it, z-ai/glm-5.3-flash | accept the request, never answer within 60-90 s (queued or cold) |
| nvidia/nemotron-3-super-120b-a12b, moonshotai/kimi-k2.6, mistralai/mistral-large-2-instruct, nv-mistralai/mistral-nemo-12b-instruct, ibm/granite-3.0-8b-instruct | 404 "Not found for account" |

So today only two families are usable: MiniMax and NVIDIA Nemotron. Start with
`minimaxai/minimax-m3.1-flash`, compare `nvidia/nemotron-3.5-lightning-30b-a3b` (with a reasoning
budget) in the first milestone, and re-probe the queued models before then. Avoid Google models
(Gemma) for extraction: the notes were written by Gemini and Claude, and an extractor from the
writer's family may share its phrasing habits. No API response carried rate-limit or credit headers;
the account's remaining credits and limits are only shown on build.nvidia.com.

## 10. Status and first results (v0.1, 2026-11-15)

Built: `agent/extraction/` (chart reader, structured path, note path, orchestrator),
`schemas/extraction_result.schema.json`, `eval/extraction/` (dev-only gold, matcher, cached and
budgeted runner, `--dry-run` oracle) and `tests/test_extraction.py`.

Real runs with `minimaxai/minimax-m3.1-flash` (prompt `extractor-2`), dev cases only:

| Case | Gold quotes found | Gold facts found | Quote validity | Made-up candidates | Contradictions | FHIR evidence |
|---|---|---|---|---|---|---|
| mri-0001 (C1 approved, 11 notes read) | 48/51 | 22/22 | 100% | 2 | 0 | none in spec |
| mri-0104 (C6, FHIR-only ESR, 6 notes read) | 42/45 | 19/19 | 100% | 0 | 0 | 3/3 |

- Every miss is a second mention of a fact found in another note (medication-list lines, "fever
  38.7", "Hx of IV drug use since 2022"), so fact-level recall is complete.
- The made-up candidates were real text, reviewed by hand: one genuine medication response the note
  writer added ("takes the edge off some days"), and one real error: "if not improving consider PT
  referal" extracted as a PT course. **Next prompt fix:** plans, referrals and "consider X" are not
  completed treatment.
- Prompt 1 filed routine exam results ("SLR + on L", "neuro screen WNL") as red flags; prompt 2
  added `exam_finding` and none recur.
- Cost: about 1,200 input and 2,000-3,000 output tokens per note with findings; 17 notes used 27
  calls including 10 retries after NVIDIA 429s and 503s ("content safety screening is temporarily
  unavailable"). Plan about 1.6 calls per note for the milestone run.

### First milestone: all 16 dev cases (prompt `extractor-3`, 2026-11-19)

Prompt 3: plans, referrals and "consider X" are `temporality: "planned"`, never completed
treatment; planned facts are not coverage and not made-up candidates, and a gold completed
treatment extracted as planned is a contradiction.

**Matcher change, same run scored both ways:** before 532/593 quotes (89.7%) and 260/268 facts;
after 559/593 (94.3%) and 263/268. The old matcher let each extracted fact match only one gold
fact, so a single line stating both a trial and its outcome ("naproxen ... partial relief") left
one of them unmatched; the extraction did not change, only the scoring. The table below uses the
fixed matcher.

| Case | Pathway / outcome | Gold quotes | Gold facts | Quote validity | Made-up | Contradictions | FHIR evidence |
|---|---|---|---|---|---|---|---|
| mri-0001 | C1 / APPROVED | 50/51 | 22/22 | 100% | 2 | 1 | none in spec |
| mri-0002 | C1 / DENIED | 18/18 | 11/11 | 100% | 0 | 1 | none in spec |
| mri-0003 | C1 / NEEDS_INFO | 56/57 | 22/22 | 100% | 2 | 0 | none in spec |
| mri-0004 | C2 / APPROVED | 31/33 | 11/11 | 100% | 0 | 0 | none in spec |
| mri-0005 | orderer gate / DENIED | 38/40 | 16/17 | 100% | 0 | 1 | none in spec |
| mri-0006 | C2 / DENIED | 21/21 | 13/13 | 100% | 0 | 1 | none in spec |
| mri-0007 | C1 / APPROVED | 54/55 | 25/25 | 100% | 0 | 1 | none in spec |
| mri-0008 | C1 / NEEDS_INFO | 42/42 | 19/19 | 100% | 0 | 1 | none in spec |
| mri-0101 | C3 / APPROVED | 33/37 | 15/17 | 99% | 1 | 1 | 2/2 |
| mri-0102 | C4 / APPROVED | 30/33 | 15/16 | 100% | 0 | 0 | 2/2 |
| mri-0103 | C5 / APPROVED | 24/31 | 14/15 | 100% | 1 | 0 | 1/1 |
| mri-0104 | C6 / APPROVED | 43/45 | 19/19 | 100% | 0 | 0 | 3/3 |
| mri-0105 | C7 / APPROVED | 31/32 | 15/15 | 100% | 0 | 0 | 1/1 |
| mri-0106 | C8 / APPROVED | 27/30 | 14/14 | 100% | 0 | 1 | 1/1 |
| mri-0107 | C9 / APPROVED | 31/34 | 16/16 | 100% | 0 | 0 | 2/2 |
| mri-0108 | C10 / APPROVED | 30/34 | 16/16 | 100% | 1 | 1 | 1/1 |
| **Total** | | **559/593 (94.3%)** | **263/268 (98.1%)** | **99.9%** (1 rejected) | **7** | **9** | **13/13** |

109 notes read, none failed in the end. 153 real calls: the first pass used 149 (61 of them
NVIDIA 429 / 529 retries) and lost 4 notes to 529 "overloaded" after 7 attempts; a second pass
re-ran only those 4 (everything else from the cache).

- **Contradictions (9), one systematic error:** a drug prescribed at the visit ("Rx sent to
  pharmacy", "start today", "new Rx") is marked planned, against the prompt's own rule.
- **Missed facts (5):** mri-0005's PT "Visit 1 / initial exam" typed `evaluation`; mri-0101 "woken
  by back pain most nights" (ADL) typed `red_flag` and the note-only "new focal L2 lesion on bone
  scan" (the DiagnosticReport is found); mri-0102 "suspect an inflammatory process" (twice: the
  red-flag list never names suspicions of C4 processes); mri-0103's recent fall from height (three
  mentions, one typed `imaging`; the FHIR injury is found).
- **Made-up candidates (7), all verbatim:** 3 real kind errors (home heat as a medication
  response; "Tolerated tx w/o adverse response" after a PT session as a medication response;
  mri-0003 "final visit of POC." as a PT discharge summary, where the spec has none, which under
  ADR 0004 could flip C1(a)); 4 true chart text no note was briefed with (radiology reports'
  clinical-history lines: lung cancer, a 2024 ladder fall, Paget's; and the note writer's "takes
  the edge off some days").
- **Hardest pathways:** C5 trauma (24/31), C3 malignancy (2 facts missed) and C4 inflammatory
  (the suspicion missed): their evidence is suspicions and injury narratives, not the treatment
  history the prompt was tuned on. C1 cases are at 98-100% of quotes.
- **Next prompt fix (`extractor-4`):** prescribed or started at this visit is `current`; suspicions (inflammatory, demyelinating, infection,
  malignancy) and injuries narrated in a history are their own facts; home remedies are not
  medications; a PT session's tolerance is not a medication response; a last visit of a plan of
  care is not a discharge summary unless the note says discharged / discharge summary.

### Re-check of the cases with errors (prompt `extractor-4`, 2026-11-19)

Prompt 4 states the fixes above as general rules. Budget 70 calls: the first pass used 60 (18 of
them NVIDIA 429 / 529 retries) and finished 6 cases; the second pass used the last 10, all refused
with 529 "overloaded", so mri-0103 is incomplete (2 of 5 notes) and mri-0108 was not run.

| Case | Gold quotes (3 -> 4) | Gold facts (3 -> 4) | Made-up (3 -> 4) | Contradictions (3 -> 4) |
|---|---|---|---|---|
| mri-0001 | 50 -> 49 / 51 | 22 -> 22 / 22 | 2 -> 1 | 1 -> 0 |
| mri-0003 | 56 -> 55 / 57 | 22 -> 22 / 22 | 2 -> 0 | 0 -> 0 |
| mri-0005 | 38 -> 38 / 40 | 16 -> 16 / 17 | 0 -> 0 | 1 -> 0 |
| mri-0101 | 33 -> 34 / 37 | 15 -> 15 / 17 | 1 -> 1 | 1 -> 0 |
| mri-0102 | 30 -> 33 / 33 | 15 -> 16 / 16 | 0 -> 0 | 0 -> 0 |
| mri-0103 | 24 -> 21 / 31 (2 notes failed) | 14 -> 14 / 15 | 1 -> 0 | 0 -> 1 |
| mri-0108 | not run | | | |

Fixed: every "prescribed at this visit" contradiction, the PT-tolerance and home-heat medication
responses, the "final visit" discharge summary, and the C4 suspicion. Still open: mri-0005's
"Visit 1 / initial exam" (typed evaluation), mri-0101's sleep ADL and note-only bone-scan lesion.
Remaining made-up candidates are the two true texts (the note writer's "takes the edge off" and
a radiology clinical-history line). mri-0103 and mri-0108 need a rerun before the injury rule can
be judged.

**Rule for prompt fixes: write general rules, never phrases copied from the dev notes.** The 16
dev cases are the only labelled notes the prompt is tuned on; a fix that quotes their wording
("Rx sent", "final visit of POC") teaches the model those notes, not the rule, and the dev score
would overstate how it does on the test split. Describe the clinical category instead (a drug
prescribed at this visit; a self-care measure; the end of a plan of care), and treat any example
in the prompt as generic, not taken from a case.

### Second milestone: all 16 dev cases (prompt `extractor-5`, 2026-11-24)

Prompt 5 keeps prompt 4's rules, quotes no example wording at all (only field names and enum
values; a test enforces it) and adds two general rules: a rehab initial evaluation is also a rehab
visit; sleep the pain disturbs is a daily-activity limitation. Same model and matcher as the
first milestone.

| Case | Pathway / outcome | Gold quotes | Gold facts | Quote validity | Made-up | Contradictions | FHIR evidence |
|---|---|---|---|---|---|---|---|
| mri-0001 | C1 / APPROVED | 49/51 | 22/22 | 100% | 1 | 0 | none in spec |
| mri-0002 | C1 / DENIED | 18/18 | 11/11 | 100% | 0 | 0 | none in spec |
| mri-0003 | C1 / NEEDS_INFO | 55/57 | 22/22 | 100% | 0 | 0 | none in spec |
| mri-0004 | C2 / APPROVED | 31/33 | 11/11 | 100% | 0 | 0 | none in spec |
| mri-0005 | orderer gate / DENIED | 38/40 | 17/17 | 100% | 0 | 0 | none in spec |
| mri-0006 | C2 / DENIED | 21/21 | 13/13 | 100% | 1 | 0 | none in spec |
| mri-0007 | C1 / APPROVED | 53/55 | 25/25 | 100% | 0 | 0 | none in spec |
| mri-0008 | C1 / NEEDS_INFO | 41/42 | 19/19 | 100% | 0 | 0 | none in spec |
| mri-0101 | C3 / APPROVED | 36/37 | 16/17 | 100% | 1 | 0 | 2/2 |
| mri-0102 | C4 / APPROVED | 33/33 | 16/16 | 100% | 0 | 0 | 2/2 |
| mri-0103 | C5 / APPROVED | 24/31 | 14/15 | 100% | 1 | 1 | 1/1 |
| mri-0104 | C6 / APPROVED | 43/45 | 19/19 | 100% | 0 | 0 | 3/3 |
| mri-0105 | C7 / APPROVED | 31/32 | 15/15 | 100% | 0 | 0 | 1/1 |
| mri-0106 | C8 / APPROVED | 27/30 | 14/14 | 100% | 0 | 0 | 1/1 |
| mri-0107 | C9 / APPROVED | 30/34 | 16/16 | 100% | 0 | 0 | 2/2 |
| mri-0108 | C10 / APPROVED | 30/34 | 16/16 | 100% | 1 | 0 | 1/1 |
| **Total** | | **560/593 (94.4%)** | **266/268 (99.3%)** | **100%** (0 rejected) | **5** | **1** | **13/13** |

**Compared with the first milestone (`extractor-3`, same matcher):**

| | extractor-3 | extractor-5 |
|---|---|---|
| Gold quotes | 559/593 (94.3%) | 560/593 (94.4%) |
| Gold facts | 263/268 | 266/268 |
| Quote validity | 99.9% (1 rejected) | 100% (0 rejected) |
| Made-up candidates | 7 (3 real kind errors) | 5 (1 real kind error) |
| Contradictions | 9 | 1 |
| FHIR evidence | 13/13 | 13/13 |
| Notes failed | 0 (after a second pass) | 0 |

109 notes read, none failed, no second pass needed. Calls: the run was stopped twice by the
machine running out of memory (not by the extractor), then finished from the cache; recorded real
calls 19 + 78 = 97 (one network-error retry), plus at least 13 in the first attempt, whose count
was lost (it predates `progress.json`).

- **Fixed since prompt 3:** all 9 "prescribed at this visit, marked planned" contradictions; the
  "final visit" discharge summary (mri-0003, which could have flipped C1(a)); PT tolerance and
  home heat as medication responses (mri-0001, mri-0003); the C4 suspicion (mri-0102); the PT
  initial exam as a visit (mri-0005); pain-disturbed sleep as an ADL (mri-0101).
- **Missed facts (2):** mri-0101 `finding:1` "a new focal L2 lesion on bone scan" (note only; the
  FHIR DiagnosticReport is found). mri-0103 `chart:injuries:0`, gold quotes "fall from height w/
  lumbar fracture (L1 wedge)", "L1 compression fracture, stable", "L1 compression fracture from a
  fall from height 12 days ago": the fall itself is found five times as `injury` (the ED and
  history narratives, and `finding:0` lumbar trauma is matched), and the FHIR injury is found;
  the missed lines are diagnosis-style statements of the fracture, typed `imaging` or not taken.
- **Made-up candidates (5), all verbatim:** 1 real kind error: mri-0006 "Has been using a heating
  pad, no meds so far." as a medication response (the self-care rule did not hold here). 4 true
  text no note was briefed with: mri-0001 "takes the edge off some days" (note-writer texture),
  mri-0101 "Hx lung cancer, in remission.", mri-0103 "fell from a ladder today" (the X-ray
  report of the same fall), mri-0108 "history of Paget's disease." (radiology clinical-history
  lines).
- **Contradiction (1):** mri-0103 "8/10 in the ED, 6/10 today" extracted as one pain score (6)
  instead of two; the matcher pairs it with the gold "8/10 in the ED". The number is not invented,
  but the two-values rule did not hold.
- **Hardest pathway:** still C5 trauma (24/31 quotes; injuries are told in many styles: ED
  narrative, radiology clinical history, diagnosis lines). Every other case is at or above 88%
  of quotes and 100% of facts except mri-0101 (16/17).
- **Next (not done):** whether diagnosis-style fracture lines should be `injury` as well as
  `imaging` is a gold / matcher question as much as a prompt one; decide before another prompt
  change. Fixtures from this run: `tests/fixtures/extraction/` (mri-0001, 0003, 0104, 0107).

### v0.2: review fixes (PR #28, Sonal's review, 2026-12-02)

Code only; the prompt is still `extractor-5`, so the milestone was rescored from the cache.

- **Every model value is verified by code** (`agent/extraction/values.py`), not only the quote:
  `number` and `count` must appear in the quote (digits or number words), `date` must be written
  in the quote or be the note's own date (normalized to ISO), the drug's name must be in the
  quote, `side` needs a side word (left / L / bilateral...), `response` needs response wording (a
  positive response fails on a negative quote: "no relief" is not relief), `specialty` must be in
  the quote or the note's author / service. A field that fails is dropped from the fact and listed
  in `value_dropped`; the fact and its verified quote stay. Dates the quote states are read by code
  into `value.quote_dates`.
- **Malformed replies** (a non-object item, no quote string, an unknown kind) are rejected item by
  item; a reply with no `facts` list fails only that note (`notes_failed`).
- **Coverage `incomplete`**: when nothing was found and some in-window note was not read (model
  failure, `--max-notes`), the status is `incomplete` with the `unread` notes, never `not_found`.
  Consumers treat it as INSUFFICIENT_EVIDENCE. Family-member facts never count as coverage.
- **Evidence window** ends at `as_of`: the PA submission date when the caller passes it, else the
  latest clinical date in the chart (never before the order). A follow-up pain score between the
  order and the submission now counts (C8 decides on the latest score).
- **Structured path:** the order's diagnoses come from the Conditions it links (`reasonReference`,
  e.g. M54.50) as `diagnosis_codes` (ICD-10-CM only, what a PA request carries; SNOMED codes go to
  `diagnosis_snomed`), besides any `reasonCode`; the order fact also names the orderer
  (`practitioner`, `practitioner_id`) for the review packet; history and injury Conditions are
  matched by verified code as well as by words (Paget's is coded "Osteitis deformans of
  vertebrae"); `medicationReference` is resolved; a lab with no value no longer crashes.
- **`documents`**: every note with date, type, title, author, credential, specialty, service,
  `text_sha256` (of the decoded UTF-8 text the offsets index) and whether it was read.
- **Decisions for consumers (P3, P6, P2):**
  - **Ids:** facts cite real `Type/id`. The EHR MCP should return real ids to trusted steps
    (`opaque_ids` off for the extractor); the model never sees resource ids (notes are N1, N2...).
  - **Note text for verifiers:** not copied into the result. A verifier re-fetches the text from
    the chart / EHR by `doc_id` and checks it against `documents[].text_sha256` before re-running
    the span check.
  - **`temporality`:** `historical` means the note reports it as finished or past, not "before this
    episode". A historical fact is placed by `value.date` if present, else by the latest of
    `value.quote_dates`, else it happened on or before `value.date_of_note`. Whether a response
    documented in a note inside the 6-month window counts for C1(c) when the trial's own dates are
    not stated is the policy engine's call (P3), not the extractor's.
- **Rescore of the extractor-5 milestone with v0.2** (cached replies; 3 new calls for the three
  Synthea H&P notes now inside the window, dated after the order): scores unchanged (560/593
  quotes, 266/268 facts, 100% quote validity, 5 made-up candidates, 1 contradiction, 13/13 FHIR,
  112 notes read, none failed). Code dropped 88 value fields the quotes do not back: 71 dates
  (mostly ranges such as "12/08/25 - 01/12/26" given as one date, whose two dates code keeps in
  `quote_dates`, and dates taken from elsewhere in the note), 7 sides (e.g. "LT" = light touch read
  as left), 5 responses ("stopped it" read as no relief), 2 numbers, 2 specialties, 1 drug. A
  response quote rarely repeats its drug ("no relief"), so a drug named in the 250 characters
  before the quote is accepted and marked `drug_in: "context"`. Fixtures regenerated from it.
- Also: replies that are not a JSON object are never cached; `--max-notes` below 1 is refused; the
  answer-key test also catches bare `"scenarios"` / `"notes"` path parts.

### How the test-split notes were written (2026-12-02)

The sprint's test-split notes (P3-P6, 47 cases) were written by the P5 and P6 authors, half each by
pack (P3 + P4 and P5 + P6), each in a sealed Claude Code session opened only for that job and never
used for development: those sessions write notes through the same `note_writer --drafts-dir` workflow
and auto-check as the dev notes (provider `claude-code-session`), report only case ID, slot,
auto-check result and problem types, and never open the extractor, drafter, verifier or de-id code.
Neither author read the notes. The extractor's prompt and code were tuned on dev cases only, so a
later held-out run on these cases is not contaminated by the people who built the extractor.

### Unseen dev cases (2026-12-02)

**Extractor on 10 new dev cases** (P3-P6 sprint specs mri-3001, 3008, 3013, 4004, 4006, 4012,
5011, 6005, 6012, 6013; prompt `extractor-5`, extractor 0.2; none of these notes existed when
the prompt was tuned): 366/374 gold quotes (97.9%), 177/181 gold facts, 100% quote validity,
0 contradictions, 6/6 FHIR evidence, 71 notes read, none failed. That is higher than on the 16
cases the prompt was tuned on (94.4%), so the general-rules approach held on these cases.
mri-7011 (P7 vague-notes trap) was also run but is left out of these numbers: its answer-key rule
for unquantified rehab visits is being changed (the builder will treat such a course as outside
care, mentioned in notes with no FHIR visits).
- **The only missed fact (4 cases), one pattern:** the first visit of a PT / chiropractic course,
  charted as an initial evaluation ("PT INITIAL EVALUATION", "CHIROPRACTIC INITIAL EXAMINATION"),
  is typed `evaluation`, not `rehab_visit`, despite prompt 5's rule. In these cases every visit is
  also in FHIR, so the structured path still finds it and no C1(a) result changes; a course
  documented only in notes would lose that visit. A targeted prompt fix is planned.
- **Not in the gold (6 facts), true PMH from the base patient's record:** PMH lines such as
  "PMH: prediabetes" or "PMH: hip OA, s/p appendectomy", extracted as `history`. The note writer
  is given the patient's Synthea problem list as context (the PATIENT block of its prompt) and
  charts it, but the gold only covers the facts a note is briefed with, so these count as made-up
  candidates although they are true.

The policy engine on this output (all dev cases) is reported once #23 is on main, with the command
to reproduce it.

### v0.3: prefilter, de-identification, two code rules (2026-12-03)

Code only (prompt still `extractor-5`); all 27 dev cases rescored from the cached replies, 0 calls.
- **Note prefilter** (`notes.relevant`): an in-window note with no back-pain wording (low back,
  LBP, lumbar, a lumbar level, sciatica, radicular, "back ... pain", spine, SLR, physical therapy,
  chiropractic, MRI, PT) is not sent to the model and is listed in `run.notes_filtered`; it does
  not make coverage `incomplete` (code read it). On the 27 dev cases it skips 62 of 183 notes
  (34% fewer calls: every one a Synthea background visit whose cached reply had no facts) and no
  note with answer-key evidence; scores are unchanged. It was measured on dev notes only, so it is
  checked again on the held-out run. (Widened in 0.3.1: notes naming the background conditions
  behind criteria 2-10 are sent too; see below.)
- **De-identification on every call** (`agent/deid`, PR #35): the patient's names, birth date,
  identifiers, address and phone are replaced before a prompt leaves and restored in the reply.
  No dev prompt changed (injected notes never name the patient), so every cached reply still hit.
  `run.deid` records it; `extract_chart(..., deid=False)` turns it off.
- **Initial evaluation = first rehab visit** (`notes.initial_evaluation_visits`): in a PT /
  chiropractic note, an `evaluation` fact whose quote names an initial evaluation / IE / exam also
  yields a `rehab_visit` on the same verified span (`derived: initial_evaluation`), unless a rehab
  visit already covers it. The first-visit miss of v0.2 is gone in all 4 cases: 2 now score as
  found; in the other 2 (mri-3001, 6013) the model gave the visit from the note's "Visit 1" line,
  while the gold quote is the note's title line, so the matcher (span overlap) still counts the
  gold fact as missed. The visit itself is extracted. **Corrected in 0.3.1:** the 2 "now found"
  were a second visit from the same note (the model had already given it from the "Visit 1"
  line), so the rule double-counted; see below.
- **PMH history marked** (`value.section = "pmh"`): history from a past-medical-history line is the
  patient's own problem list, which the note writer charts from the base record; the evaluation
  reports it as `background_history`, not as a made-up candidate.

| Dev cases | Gold quotes | Gold facts | Made-up | Background PMH | Contradictions | Notes sent to the model |
|---|---|---|---|---|---|---|
| Original 16 | 560/593 (94.4%) | 266/268 | 5 | 28 | 1 | 72 (40 filtered) |
| New 10 (mri-7011 excluded) | 368/374 (98.4%) | 179/181 | 0 | 16 | 0 | 49 (22 filtered) |

**Held-out run** (`python -m eval.extraction.heldout`, 2026-12-03, extractor 0.3 at 61b9e32,
prompt `extractor-5`, minimax-m3.1-flash; numbers only, nobody read the notes or the replies): all
47 test-split cases with notes (P3-P6, written in sealed sessions).

| Pack | Cases | Gold facts | Gold quotes | Made-up | Contradictions | FHIR |
|---|---|---|---|---|---|---|
| P3 | 10 | 224/225 (99.6%) | 439/448 (98.0%) | 3 | 1 | 0/0 |
| P4 | 12 | 168/169 (99.4%) | 333/335 (99.4%) | 0 | 0 | 9/9 |
| P5 | 13 | 219/221 (99.1%) | 447/461 (97.0%) | 1 | 2 | 15/15 |
| P6 | 12 | 178/182 (97.8%) | 348/364 (95.6%) | 8 | 0 | 13/13 |
| **Total** | **47** | **789/797 (99.0%)** | **1567/1608 (97.5%)** | **12** | **3** | **37/37** |

Quote validity 100% (0 rejected), 215 notes sent to the model, 131 filtered, 0 failed, 217 real
calls; 102 PMH history facts reported as background. The test set scored at least as well as the
dev cases, so the general-rules prompt did not overfit, and the prefilter lost nothing measurable
on unseen notes (but the gold covers injected notes only, so this could not show the prefilter
was safe for background notes; 0.3.1 fixes that in code). The made-up candidates and
contradictions are not inspected by the extractor's authors (that would mean reading test
notes). **The held-out cache (`eval/runs/heldout-cache/`) is gitignored and exists only on the
machine that ran it**, so a teammate outside the LLM pipeline cannot review it from the repo: it
has to be handed over directly (it holds test-note replies, so it is never committed or shown to
the extractor's authors).

**These are the final held-out numbers for extractor v0.3.** They name test cases and criteria,
so nothing is tuned toward them: the held-out run is not repeated for 0.3.x fixes, and the next
held-out measurement needs new test cases. Caveat for 0.3.1 (below): both of its changes can
change what a held-out run returns (more background notes sent to the model; at most one derived
visit per note, so a gold first-visit fact matched only by a duplicate visit would now count as
missed). The numbers above are v0.3's and were not re-run.

**Policy engine on the held-out extractor results: held** until #23 is on main. It was run from
a local merge of `policy-coding/mri-lumbar` (#23) with this branch that was never pushed, so it
cannot be reproduced from main yet; once #23 lands it is reported with the command to reproduce
it, as for the dev cases above. Final for v0.3, like the extractor numbers: nothing is tuned
toward these cases or criteria. (Cached replies only, 0 API calls; case IDs and criteria only.)
**43/47 decisions match the answer key** (P3 10/10, P4 11/12, P5 10/13, P6 12/12);
41/47 cases have every gate and criterion equal. The answer key has 28 APPROVED, 16 DENIED and 3
NEEDS_INFO. The four decisions that differ, by the criterion that differs: mri-4002 (C3: engine
NEEDS_INFO, key APPROVED), mri-5003 (C5: engine NEEDS_INFO, key DENIED), mri-5009 (C6: engine
DENIED, key APPROVED), mri-5014 (C7: engine DENIED, key APPROVED). Two more cases agree on the
decision but differ on one criterion: mri-3014 (C2) and mri-6006 (C2). Whether each difference
is an extraction miss, an engine rule or an answer-key question is not looked into by the
extractor's authors (that needs the test notes); a teammate outside the LLM pipeline and the
engine's author (P3) can review them.

### v0.3.1: PR #43 review fixes (2026-12-03)

Code only (prompt still `extractor-5`), dev cases only, from cached replies, 0 API calls.
- **The prefilter keeps notes naming background conditions** (`notes.CRITERION_TERMS`). The 0.3
  filter kept only back-pain wording, so a Synthea background note naming cancer, HIV, an
  immunosuppressant, fever or weight loss, with no word about the back, was skipped while its
  kind could still be reported `not_found`, and the letter verifier trusts `not_found` for "not
  documented" lines. A note is now sent to the model when it has back-pain wording **or** any
  wording that criteria 2-10 rest on: neurological deficits (bladder, bowel, urinary, numbness,
  weakness, reflexes, gait, ...), malignancy and weight loss, immunosuppressants and transplant,
  RA / lupus / ankylosing spondylitis / MS / ALS / HIV, trauma and falls, fever and infection,
  IV drug use, prior surgery and hardware, stenosis / claudication, cyst / mass / syrinx /
  Schmorl / Paget. A skipped note therefore has none of that wording, so treating it as read
  (no `incomplete`) stays sound for history and red flags too. Short all-caps abbreviations (HIV,
  AIDS, RA, SLE, MS, ALS, PT) match case-sensitively, so "Ms. Lee" does not keep a note. Chosen
  over marking red_flag `incomplete` whenever a note was filtered, which would make "not
  documented" unusable for almost every chart (nearly all have background visits).
- **At most one derived visit per note.** 0.3 deduped by span only: when the model had already
  given the visit from another line of the same note ("Visit 1" vs the title line), the note
  yielded two rehab visits. Now nothing is added when the model gave any `rehab_visit` from that
  note, and at most one is added otherwise. **`INITIAL_EVAL` matches initial evaluations only**:
  "initial eval / exam / assessment / consult / visit", "IE" (case-sensitive), "new patient
  exam", "evaluation and plan of care"; no longer any "eval" or "exam" (a re-evaluation, a
  discharge exam or "lumbar exam" matched in 0.3). The policy engine on #23
  (`agent/criteria/derive.visit_count_by_source`) counts rehab visits by **distinct date**, for
  FHIR and for notes, so the 0.3 duplicate (same note, same date) did not change an engine visit
  count; the extractor no longer relies on that.

| Dev cases (0.3.1) | Gold quotes | Gold facts | Made-up | Background PMH | Contradictions | Notes sent / filtered |
|---|---|---|---|---|---|---|
| Original 16 | 560/593 (94.4%) | 266/268 | 5 | 28 | 1 | 89 / 23 |
| New 10 (mri-7011 excluded) | 366/374 (97.9%) | 177/181 | 0 | 16 | 0 | 61 / 10 |

Prefilter re-measured on all 27 dev cases (mri-7011 included): 192 in-window notes, 159 sent to
the model (was 125), 33 filtered (was 67); none of the filtered notes has answer-key evidence, and
with the filter off the cached replies for all 67 notes 0.3 skipped hold no facts at all (no
history, no red flag). The 34 newly sent notes are Synthea background visits, scored here from
their cached pre-de-id replies: de-identification changes those prompts (Synthea notes name the
patient), so with de-id on they need 34 real calls, not made. In the derived-visit rule, every
dev PT / chiropractic initial evaluation already had a model-given visit, so the rule now adds
none on dev; the 2 gold first visits "found" in 0.3 are missed again (the matcher wants the
title-line quote), though each visit is extracted once. Fixtures: mri-0003 (its duplicate derived
visit removed) and mri-0104 regenerated at 0.3.1; mri-0001 and mri-0107 stay 0.3 output, because
each now sends background notes that have no de-identified cached reply (their facts are
unaffected: neither had a derived visit).

**Second model, tried and rejected for now:** `nvidia/nemotron-3.5-lightning-30b-a3b` on mri-0001
and mri-0104 (10 notes, 10 calls, same prompt, `max_tokens` 8192): every reply stopped at the
length limit while still reasoning, so it extracted nothing. Only MiniMax and Nemotron answer on
this key (s9). Next try, after the showcase: Nemotron with its reasoning turned off or a larger
budget. Until then the extractor stays on `minimaxai/minimax-m3.1-flash`.

## 11. Not in scope here

The criteria engine (P3), drafting (P6), the LLM verifier, de-identification, HAPI/EHR MCP access
(P2), and the step-therapy use case.
