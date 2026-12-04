# policies/mri_lumbar

Use case A: Capital Health Plan, *Precertification of Outpatient Lumbar Spine MRI*, Commercial
(CPT 72148, 72149, 72158; last UMWG approval 12/11/25).

| File | |
|---|---|
| `MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf` | The source document. Read by people, never by the agent. |
| `chp_mri_lumbar_outpatient_com.json` | The encoding the policy engine reads (`schemas/policy.schema.json`). |
| `pdf_crosswalk.md` | Every PDF requirement beside the rule that encodes it, and how it is read: the page to sign off against. |

## How the encoding is built

- **Gates first** (age >= 13; MD/DO orderer), then **C1-C10** as `all` / `any` trees of leaves, three-valued
  (MET, NOT_MET, INSUFFICIENT_EVIDENCE), combined as ADR 0005 says.
- **Evidence types** are the policy's own vocabulary (`saddle_anesthesia`, `eligible_evaluation`, ...).
  Each says how the engine finds it in the extractor's facts (`docs/design/extractor.md` on the
  `extractor` branch): which fact types and sources, which words (`terms_any`, `terms_also_any`,
  `terms_none`, matched as whole words in `evaluation.term_fields` or the match's own `fields`; a
  `terms_none` word vetoes only its own clause), and which attribute filters. The extractor reports
  what the chart says; this file decides what it means.
- **What each construct means at run time** (dates, missing values, `select`, derived evidence,
  exclusions, conflicts, the decision) is fixed in `docs/design/policy-semantics.md`.
- **C1 counts only this episode's care**: not planned, not a prior episode (`temporality`), and dated
  on or after the onset (`since`).
- **Aligned with the extractor** (`extractor` branch, `docs/design/extractor.md` and
  `eval/extraction/match.py`): every evidence type accepts each fact type the extractor's own
  evaluator treats as correct for that kind (a discharge summary typed `rehab_course`, a response on
  the trial's own fact, a cancer history typed `red_flag`, a radiologic finding mentioned in a
  `red_flag` or `history` fact as long as it names the imaging). When the extractor's kinds or value
  fields change, re-check this file and `EXTRACTOR_VALUE_FIELDS` in `integrity.py`.
- **Readings of ambiguous text** are either parameters (`require_discharge_summary`, ADR 0004;
  `require_named_pt_facility`, ADR 0006) or look-alikes that never count (`antalgic_gait`, ADR 0007;
  UTI-explained urinary symptoms, ADR 0008; explained weight loss, ADR 0010), each with its decision
  record. Conflicting documentation is evaluated per value (ADR 0009); trauma is 90 days (ADR 0011).
- Every criterion has a `source_ref` (PDF page and section) and the documents that support it
  (`supporting_documents`, for `get_required_attachments`). Every interpretation the PDF does not
  settle carries a `review_note`.

## Changing it

1. Edit the JSON and bump `version` (semver) on every change.
2. Run `python scripts/validate_schemas.py` (schema + `mcp_servers/payer_policy/integrity.py`) and
   `pytest tests/test_policies.py tests/test_policy_terms.py`.
3. When you change a word list, add a row to `tests/test_policy_terms.py` for the phrase you meant to
   catch (or stop catching). `agent/criteria/match.py` applies the lists exactly as the engine will.
4. Tune term lists on **dev** cases only, never on test cases.

## Review

_Status: draft (v0.13.0), not yet reviewed against the PDF. On the 16 dev cases the word lists
recognise every red-flag quote the notes were written to show (53/53); test cases are never used._ Sign-off means a second person reads every
rule against the PDF, confirms or changes each `review_note`, and sets `review.status` to `reviewed`
with `reviewed_by` and `reviewed_on`.

**Decisions needed** (each an ADR candidate; marked `DECISION NEEDED` in the JSON):

- C7: "within the past 6 months to 1 year" read as within 365 days (the literal reading is 183-365).
- C9: pain worse with standing **and** extension, matched as either one.
- C9: "progressive or debilitating" claudication not tested separately.
- C2 vs C9: a wide-based gait meets C2 (ADR 0007 lists it); a Romberg sign or wide-based stance
  meets only C9. Should a wide-based gait with no stenosis meet C2?

**Other open items:**

- Physiatry, ED, urgent care and spine surgery are not 1(b) evaluators (the answer key agrees; no
  ADR yet).
- "6 weeks of conservative treatment" measured from the first to the last documented treatment in
  the last 6 months (0.10.0), from the window start for a trial already under way (0.11.0).
- No recency window for "recent" spinal surgery, IV drug use or invasive procedure (C6), as the
  answer key does.
- Fever >= 38.0 C / 100.4 F; elevated ESR = the lab's high flag; weight loss >= 5% in 6 months.
- An objective dermatomal or limb sensory deficit on exam counts as "severe, persistent, or
  progressive" sensory loss (C2).
- C5: the injury must name the back or spine (0.10.0); a strain counts only when the same words name
  a fall, collision or assault (0.11.0).
- C10: a Schmorl's node is not checked to have been found on an x-ray first.
- With `require_named_pt_facility` on, another named clinic and an undocumented facility both give
  INSUFFICIENT_EVIDENCE (ADR 0006 makes the first NOT_MET).
- C3 measured weight loss: the period (now 183 days) must be agreed with the data and extractor
  teams; the synthetic baseline weight can be 1-3 years old.
- A medication response is not yet tied to a particular trial's drug.
- A structured prescription counts only when a note names the same drug (`corroborated_by`), until
  the extractor sends each prescription's reason (the injected ones point to the back pain).
- A current oral steroid burst for the back pain itself still counts as an immunosuppressant (C4):
  decision needed.

## Changes

- **0.13.0** (the extractor owner's review of the engine, PR #28 follow-up; matches extractor v0.2):
  - P3 decision for C1(c): an undated finished trial or response in a note inside the window
    ("tried meloxicam, no relief, stopped") is placed on its note's date
    (`evaluation.historical_at_note_date`) and counts; it never extends the treatment span.
  - C1(c) responses that name no drug ("No relief") form their own group
    (`group_unstated_apart`), so they no longer raise a false `medication_outcome` conflict with a
    named drug's response; found on the real extractor fixtures mri-0001 and mri-0003.
  - `evaluate_extraction()` takes the extraction result as it comes (facts, coverage, `as_of`,
    reported as `evidence_as_of`).
  - `tests/test_engine_extraction.py` runs the engine on the committed real extractor output
    (`tests/fixtures/extraction/`, on main) against the answer key; it runs in CI once main is merged.
- **0.12.0** (connecting to extractor v0.2 on main, tested on its real fixtures):
  - Engine: `evaluate(..., coverage=)` reads the extraction result's coverage; a kind marked
    `incomplete` turns a leaf that finds nothing into INSUFFICIENT_EVIDENCE (`coverage_incomplete`
    in the result). A historical fact with no date is placed by the latest of its `quote_dates`.
    `request_order` may be written any way (Type/id, bare id, urn:uuid, server URL); the result
    says whether it matched.
  - `terms_together` also pairs a word with a bare neighbouring comma item ("malignancy,
    suspected", "decreased sensation, perineum", "worse with: sitting, standing, extension"); a
    neighbour that says more ("numbness of L foot") still does not.
  - `explained_weight_loss` (ADR 0010) no longer needs both words in one clause ("weight loss,
    intentional, from a diet" fixed, a 0.11.0 regression); an unchanged diet or exercise is vetoed.
  - `motor_weakness`: normal exams ("strength 5/5", "normal strength") are not weakness; grades
    alone ("EHL 3/5") are; a normal exam written as a denial competes as one.
  - `integrity.EXTRACTOR_VALUE_FIELDS` adds `diagnosis_codes`, `quote_dates`, `drug_in`.
- **0.11.0** (holistic review: the PDF, the engine, the parser and the answer key, four independent
  reviewers; every fix tested on hand-made charts and checked against a 190-case sweep):
  - Negation: "No A, B, or C" negates the whole list, "or" / "nor" carry it, a negative after the term
    counts ("Spondylolisthesis: none", "Romberg (-)", "clonus not elicited"), "neg", "(-)", "w/o".
  - Denials worded naturally ("sensation intact", "toes downgoing", "gait normal", "DTRs symmetric")
    reach their finding (`denial_terms_any`), so a documented-then-denied finding is a conflict; a
    partial one ("reflexes otherwise symmetric") is not. Urinary symptoms are grouped per symptom.
  - C2 qualifiers: mild or intermittent sensory loss, symmetric or bilateral reflex changes and a
    generic abnormal gait no longer count; weakness on an exam finding does; urinary symptoms with a
    BPH, diuretic or pregnancy cause do not (ADR 0008).
  - Look-alikes: mass effect and organ cysts (C10), aortic or carotid stenosis (C9), surgery on another
    joint (C7), "low suspicion" (C3), PrEP and sleep aids (C4), family cancer history.
  - C1: base-record prescriptions count only when a note names the drug (`corroborated_by`); a trial
    under way when the window opens counts; an undated course mention in a later note places no
    treatment and no count; brand names and plurals; telephone contacts named as such; more
    specialty spellings.
  - C5: a strain is an excluding fact (`excluded_by lifting_strain`) unless a collision or fall is
    named with it. G2: other credentials (DPM, RN, ...) are "other"; the MRI order must state its CPT.
  - Engine: dates read before derived attributes (a surgery after the request is set aside), `since`
    from the onset's earliest reading, deterministic value grouping, bilateral spellings, malformed
    input never crashes.
- **0.10.0** (second independent review; engine and policy fixes, tested on hand-made charts):
  - C1 treatment: 6 weeks is the course's own length (first to last treatment), not the time from
    its start to the request date (`treatment_span`, was `span_to_request_date`).
  - C5: the injury must name the back or spine (`where site = lumbar`; "lbp" added): coded injuries
    in the base record (burns, lacerations, a jaw fracture) no longer count.
  - C1(b): a telephone contact (a PCP telephone follow-up) is not an evaluation (`contact`).
  - A rounded duration passes or fails only if its whole range does; an exact date within its
    range decides (engine, semantics 6.3), so "3 months ago" never outweighs a stated 91 days.
  - A rehab course the notes never count raises `conflicting_evidence:rehab_visits_unquantified`
    (`unstated_flag`, ADR 0009).
- **0.9.0** (holistic review against the PDF, top to bottom; see `pdf_crosswalk.md`):
  - New gate `G3_low_back_pain`: the PDF frames every criterion as "Low Back pain complicated by any
    one of the following", so a red flag without documented back pain needs info (decision needed).
  - C1(a) no longer repeats its rules under each parameter combination: the sessions (ADR 0004)
    and the program (ADR 0006) are two independent switches; with the named-program reading off,
    any program counts (`constant` node).
  - Stale descriptions brought up to date (onset precision, the visit-count method, the discharge
    summary note); current chemotherapy flagged as an interpretation.
- **0.8.0** (independent review of the engine, on realistic extractor output the dev fixtures lack):
  - C3: a suspicion of cancer is no longer also its supporting history (`cancer_history` vetoes
    suspicion words).
  - C1(a): a `rehab_discharge_summary` fact counts by its type ("d/c from PT"); only a
    `rehab_course` fact must say discharged (`terms_apply_to`); "d/c" and "dc summary" added.
  - Orderer gate: the credential is classified (`orderer`: M.D. or D.O., also within "MD, PhD" or
    written "M.D."; another named credential; or unstated, which needs info) instead of compared
    exactly.
  - Symptom course: negated improvement ("no significant improvement", "not much better") is
    unchanged (`terms_negated_any`); negation scope in every term test (semantics 3.4).
  - Treatment facts tagged historical count when they state a date (a stopped trial); an undated
    historical fact (a prior episode) never does.
  - C2 conflicts are per side, with a sideless or bilateral report in every side's group; other
    `each` tests do not group.
- **0.7.0** (the engine on the 16 dev cases, `tests/test_engine_oracle.py`): with the facts a correct
  extractor would emit, every decision, gate, criterion, C1 part and conflict flag matches the answer
  key. Fixed on the way: responses to different drugs were compared as one conflict (C1(c) now
  groups responses by drug, `group_by`); flags are the plain `conflict_flag` names, with the
  details in the engine's `conflicts` list.
- **0.6.1**: four windowed C1 leaves (the trial, chiropractic care and two lenient discharge-summary
  leaves) lacked `since` the onset, so a prescription from before the episode counted as a trial;
  found by the engine's tests. A test now requires `since` on every windowed C1 leaf.
- **0.6.0**: derived evidence names its function (`span_to_request_date`, `visit_count_by_source`,
  `percent_change`), so the engine (`agent/criteria/engine.py`) needs no policy-specific code.
- **0.5.0** (dev coverage check and cross-check with the extractor):
  - A dev-only check fed every red-flag quote from the 16 dev cases' notes through the matcher:
    48/53 at 0.4.0, now 53/53. Fixed: saddle anesthesia by any name for the region (groin,
    perineum) with a sensory word; urinary symptoms read from red-flag facts only, so a bare
    "retention" there counts and "fluid retention" does not; a focal lesion on a bone scan;
    "pagetic". A post-op complication now needs a complication word ("stopped her post-op walking
    program" no longer counts).
  - Cross-check with the extractor: evidence types accept the fact types its evaluator accepts (see
    "Aligned with the extractor" above); radiologic findings have two routes, the imaging report
    itself or a mention that names the imaging (`*_mentioned`); a PT or self-care outcome is not a
    medication response; `detail` added to the extractor's value fields.
  - Following the extractor's rule, word lists and test rows use general clinical wording, never
    phrases copied from dev notes.
- **0.4.0** (independent review of 0.3.0):
  - Engine rules written down in `docs/design/policy-semantics.md`: dates and duration units,
    missing attributes under each `select`, ties, derived facts' dates, `excluded_by` in both
    directions over a condition's active span, the request date, case-insensitive strings, side-aware
    conflicts and the gate-then-criteria decision.
  - Onset resolution names its care (`evaluation.episode_care`): rehab visits, and evaluations and
    medication trials from notes only, so a base-record prescription cannot drop a real onset.
  - `rehab_visit_count`: one FHIR value and one notes value; the discharge summary's count settles a
    lower count in another note (spec guide 5a); a running count takes the largest.
  - C1 counts only this episode's care (`temporality` current, `since` the onset); aspirin is off the
    drug list.
  - Conflict flags named for the answer key (`conflict_flag`); competing medication responses are
    flagged.
  - Word lists: a negation vetoes only its own clause, so "Severe stenosis at L4-L5. No significant
    stenosis elsewhere." is stenosis; symptom course tests improving before unchanged; fixes for
    bilateral reflexes, PT clinics named "orthopedic", walking aids, Paget's of the nipple, note
    temperatures read as weights, and resolved UTIs (ADR 0008).
  - ESR is a high lab flag or words saying it is elevated; surgery dates from notes are derived.
  - Proofreader: misspelt match filters, values outside an attribute's list, ordering on text,
    derived evidence without a window, look-alikes nothing enforces, and conflict flags without
    `select each` are refused.

- **0.3.0** (review of 0.2.0):
  - C1(c): a medication trial must be a drug used for the pain (analgesic, NSAID, muscle relaxant,
    neuropathic agent, opioid, oral steroid). The structured chart lists every recent prescription,
    so a blood-pressure pill counted as a trial and stretched the 6-week treatment span.
  - C2: urinary symptoms need a urinary or bladder word ("fluid retention" no longer counts) and
    "bladder and bowel incontinence" counts for both urinary and fecal; asymmetric reflexes no
    longer drop "absent on the left, normal on the right"; pathologic reflexes leave negatives to the
    extractor's present flag ("upgoing on the left, downgoing on the right" counts); the weakness
    grade is read only from documented, not denied, weakness.
  - C4: "HIV test negative", "hair transplant" and "lupus anticoagulant" no longer count.
  - C5: "back of the head" is not a back injury.
  - C6: "injects insulin" is not IV drug use.
  - `source.pages` (3); the proofreader now checks every `source_ref` page and refuses a leaf that
    would count a denied finding as present.
  - `tests/test_policy_terms.py`: phrase-level checks of the word lists through
    `agent/criteria/match.py`, the engine's fact matcher.
- **0.2.0** (review of 0.1.0):
  - C1: the most recent symptom course decides (mixed course notes are not a conflict);
    evaluations match on the visit's words as well as its specialty.
  - C2: synonyms for the exam wording the chart uses (incontinence of feces, dermatomal sensory loss,
    unequal or brisk reflexes, upper motor neuron sign, numbness of the saddle area); weakness no
    longer matches "upper motor neuron"; a Romberg sign or wide-based stance no longer meets the C2
    gait leaf; a suspicion of cauda equina is not the syndrome.
  - C3: the malignancy suspicion needs a suspicion word.
  - C4: chemotherapy counts only while current (`current_chemotherapy`).
  - C5: an injury naming only another body part (a wrist fracture) is not lumbar trauma.
  - C6: the suspected infection must be in the spine; recent spinal surgery is any level
    (`spinal_surgery`); C7 stays lumbar and also excludes thoracic surgery.
  - C10: a cyst or mass must be in or beside the spine (no Baker's or kidney cysts).
- **0.1.0**: first draft.
