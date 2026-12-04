# Spec-writing guide (MRI lumbar)

The source of truth for the spec-writing sprint: 8 people, about 15 specs each. Everything you need is
here; you don't need the slides. Background on the pipeline is in `CLAUDE.md` and `docs/data-generation.md`;
the policy is `policies/mri_lumbar/MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf`.

A **scenario spec** is one JSON file (`data/scenarios/mri-NNNN.json`) describing one patient's back-pain
story as chart facts: symptom onset, visits, PT or chiropractic care, medications, pain scores, exam
findings. Every date is a number of days before the MRI request (`*_days_before_request`, 0 = request day).
The answer key (`data/generators/ground_truth.py`) reads the spec and computes the correct decision; the
builder turns the spec into FHIR resources inside a real Synthea patient's chart; the note writer turns it
into clinical notes. **The spec is the truth.** Nobody ever types an answer.

---

## 1. How to write a spec

**Team rule: never push to `main`.** GitHub has no branch protection on this repo, so nothing stops a
push; the rule is ours to keep. Every change, spec or code, goes through a pull request.

**During the sprint**, each author writes specs on their own branch and opens a pull request with
**unassigned** specs. **Each spec PR needs one approval from the author's review partner** (pairs below)
and green tests before it merges. **P3 remains the contact for policy questions** (what the PDF means,
a label you think is wrong). After merge, **the repo owner runs the batch** (base patients, final labels,
build) and commits the results. That split keeps two authors on different branches from locking the
same patient, and authors need no Synthea data: steps 1-10 run on a plain checkout. Step-by-step
commands for a first-time author: `docs/teammate-quickstart.md`.

| Review pair | |
|---|---|
| P1 and P2 | each approves the other's spec PRs |
| P3 and P4 | |
| P5 and P6 | |
| P7 and P8 | |

1. **Branch from `main`:** `git switch main && git pull && git switch -c specs/p2-boundaries`.
2. **Copy your pack's starting spec** (see section 4) to the next free ID in your range:
   ```bash
   python scripts/new_spec.py mri-0001 mri-2001          # add --dev for one of your ~3 dev specs
   ```
   This resets what a new spec must not inherit: the patient assignment, `mri_request_date`,
   `age_at_request`, the computed `expected`, the tags and the description. Never copy a spec by hand:
   a copy that keeps its source's `patient_file` would share a locked patient (the selector reports it).
3. **Change the story, keep the structure.** Edit only what your scenario needs, and set
   `base_patient.age_range` (it must not cross 13). For a boundary pair, the two specs differ in exactly
   one value.
4. **Write the description** (one sentence: exactly what this spec tests) **and the tags** (section 3).
5. **Validate:** `python scripts/validate_schemas.py` (checks every spec against the schema), then
   `python scripts/check_build.py` (dry-runs the builder on a test patient: notes_count, the 14-day
   order rule, exam findings without a visit, unverified drugs).
6. **Preview the answer key:** `python -m data.generators.ground_truth --preview data/scenarios/mri-2001.json`,
   then **read the explanation it prints**. It uses `age_range` because no patient is assigned yet, is
   marked PREVIEW, and never writes to the file. If the decision is not what you intended, fix the story
   (never `expected`), or raise it with P3 if you think the answer key is wrong.
7. **Check tags:** `python scripts/coverage_report.py` must show **0 tag errors** (for an unassigned spec
   it checks your tags against the preview).
8. **Mark about 20% as dev** (about 3 of your 15) with `"split": "dev"`; the rest are `"test"` and stay
   blind until evaluation.
9. **Self-check against the policy PDF (required, before every PR).** Open
   `policies/mri_lumbar/MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf` at the criterion your spec
   tests and, for each spec, confirm: (a) every line of the preview explanation that decides the answer
   matches the PDF's wording and threshold ("> 6 weeks", "at least 3 visits", "<= 3", "within the last
   3 months"...); (b) the finding names you used mean what the PDF means (a limp is not a gait
   abnormality, ADR 0007); (c) for a boundary or decoy, the deciding value is on the side of the line
   you intended; (d) for a conflict trap, it is fair (section 5a). Write one line per spec in the PR
   description, e.g. `mri-2001: C1 duration, PDF criterion 1 "> 6 weeks", 43 d -> MET, checked`. If
   the PDF and the answer key seem to disagree, stop and ask P3 before opening the PR.
10. **Open a PR into `main`** with your unassigned specs (no `expected`, no `patient_file`), run the
   tests (`pytest -q`), and request **your review partner** as reviewer. Merge only after their
   approval and green tests, then delete the branch.
11. **After merge, the repo owner runs the batch:** `python scripts/run_batch.py` assigns and locks a base
    patient for every unassigned spec, writes the final labels, builds every spec and runs the coverage
    report, then lists any spec whose final decision differs from its preview (it shouldn't) and any build
    failure. The repo owner commits the results to `main` (the only direct commits; see `CONTRIBUTING.md`),
    or sends a spec back to its author.

---

## 2. The eight rules

1. **Start from your pack's starting spec.** Change the story, keep the structure.
2. **One intent per spec.** The description says exactly what it tests.
3. **Tag it:** pathway, outcome, boundary, trap, source (section 3).
4. **Never write `expected`.** Run the answer key and read its explanation.
5. **Isolate the test. Decoy and red-flag cases keep Pathway 1 unmet** (e.g. a short duration), so the
   red flag, history or decoy alone decides the answer. Exception: the explicit multi-pathway rows.
6. **Back every FHIR finding, and list everything the chart shows.** A lab, imaging, history, surgery
   or trauma finding with `documented_in` containing `"fhir"` needs a `chart_data` item showing it, and
   every `chart_data` item that shows a finding (a high ESR, a fever, a stenosis on CT, a cancer
   history...) needs that finding with `"fhir"`; otherwise `validate_schemas.py` and the build fail
   (section 5b). Exam findings need an in-person visit that day instead.
7. **The spec matches the notes. If the notes will hide or blur a fact, the spec must say so too**
   (e.g. `discharge_summary: false`). The answer key reads the spec, not the notes: if the notes leave
   out a fact the spec contains, the agent is graded wrong for being right.
8. **About 3 dev, the rest test.** Self-check every spec against the PDF, then get one approval from
   your review partner before merging. Never push to `main`.

---

## 3. Tags

Every spec has a `tags` array (required; at least an outcome tag plus what is tested).
`scripts/coverage_report.py` counts them and checks them against the computed answer.

| Tag | Values | Meaning |
|---|---|---|
| `outcome:` | `APPROVED`, `DENIED`, `NEEDS_INFO` | Exactly one; must equal the computed `expected_decision`. |
| `pathway:` | `C1` … `C10` | The pathway the spec tests. On an APPROVED spec it must be MET; on a DENIED (decoy/boundary) spec NOT_MET; on NEEDS_INFO, INSUFFICIENT_EVIDENCE. Not checked when a gate decided the outcome. |
| `gate:` | `orderer`, `age` | A gate test. A DENIED spec must be denied for that gate. |
| `boundary:` | names below | A threshold test. Each boundary needs specs on both sides (two different outcomes). |
| `trap:` | names below | A documentation trap. Each must appear at least once. |
| `source:` | `fhir`, `notes`, `both` | Where the deciding evidence is documented. |

Boundary and trap names are fixed in `data/scenarios/coverage_requirements.json` (unknown names are tag
errors). Boundaries: `duration_6_weeks`, `treatment_span_6_weeks`, `rehab_visits_3`, `lookback_6_months`,
`trauma_90_days`, `pain_score_5`, `weakness_grade_3`. (There is no `age_13` and no `gate:age` coverage
in v1; see section 6.) Traps: `negation`, `negated_history`,
`family_history`, `copy_forward`, `abbreviations`, `onset_conflict`, `source_conflict`, `retired_code`,
`notes_only_evidence`, `fhir_only_evidence`, `vague_notes`, `historical_finding`, `misspellings`,
`needle_in_haystack`, `conflicting_response`, `antalgic_gait`.

Examples: `["pathway:C1", "outcome:APPROVED", "source:both"]`;
`["pathway:C1", "outcome:DENIED", "boundary:duration_6_weeks", "source:both"]`;
`["gate:orderer", "outcome:DENIED", "source:both"]`;
`["pathway:C2", "outcome:DENIED", "trap:antalgic_gait", "source:notes"]`.

---

## 4. The eight packs

| Pack | Owner (workstream) | Pathways | Starting spec | Spec IDs | Starts |
|---|---|---|---|---|---|
| P1 | Data pipeline lead | C1 approvals with variety | mri-0001 | mri-1001…1015 | **Now** |
| P2 | EHR MCP | C1 boundaries | mri-0001, mri-0002 | mri-2001…2015 | **Now** |
| P3 | Policy MCP + engine | NEEDS_INFO and gates | mri-0003, mri-0005 | mri-3001…3015 | **Now** |
| P4 | Coding MCP + pgvector | C3, C4 and decoys | mri-0101 (C3), mri-0102 (C4) | mri-4001…4015 | **Now** |
| P5 | Evidence extractor | C5, C6, C7 and decoys | mri-0103 (C5), mri-0104 (C6), mri-0105 (C7) | mri-5001…5015 | **Now** |
| P6 | Drafter + verifiers | C8, C9, C10 and multi-pathway | mri-0106 (C8), mri-0107 (C9), mri-0108 (C10) | mri-6001…6015 | **Now** |
| P7 | Orchestrator + evaluation | Documentation traps (any) | mri-0006, mri-0007 (resolvable conflict), mri-0008 (unresolvable conflict) | mri-7001…7015 | **Now** |
| P8 | API, nurse UI, submission | C2 red flags | mri-0004 | mri-8001…8015 | **Now** |

**All eight packs can start.** P4, P5 and P6 start from the Pathway 3-10 exemplars below: one approval
per pathway, dev split, each keeping Pathway 1 unmet (episode under 6 weeks) so the target pathway alone
decides, and together using every `chart_data` kind (section 5b). **FHIR-only evidence is P7's trap
(`trap:fhir_only_evidence`, P7 #10), not something other packs build in:** it must be evidence that
naturally has no note (a lab result), never a visit whose own notes would describe it. They are built,
labelled and have notes.

| Exemplar | Pathway | Story | chart_data used |
|---|---|---|---|
| mri-0101 | C3 | Axial LBP with night pain, lung cancer in remission, bone scan with a suspicious L2 lesion, suspected metastasis (notes only) | history (injected), imaging |
| mri-0102 | C4 | RA from the **real Synthea record** (`allowed_confounders` + `history.from_base`) on ongoing methotrexate; inflammatory spine involvement suspected | history (from_base), background_meds, labs |
| mri-0103 | C5 | Fall from a ladder 20 days ago: ED visit, lumbar fracture, X-ray; trauma in FHIR and the ED / orthopedic notes | injuries, imaging |
| mri-0104 | C6 | IV drug use history, febrile in the ED with high ESR / CRP / WBC, spinal infection suspected (notes only) | history, vitals, labs |
| mri-0105 | C7 | New radicular symptoms about 8 months after an L4-L5 laminectomy | procedures |
| mri-0106 | C8 | X-ray grade 1 L5-S1 spondylolisthesis with pars defects; latest pain 7/10 | imaging |
| mri-0107 | C9 | CT severe L4-L5 stenosis + neurogenic claudication (notes) + pain worse on standing/extension (exam, FHIR) | imaging |
| mri-0108 | C10 | Known Paget's disease, X-ray showing Pagetic L3, high alkaline phosphatase | history, imaging, labs |

The trap pack is P7's, not P5's or P6's: the people building the LLM steps shouldn't write the cases
designed to trick them.

The tables below are the full scenario lists. "Deck" is the deck's prediction (A approved, D denied,
N needs info, ? check): **predictions, not labels; the computed answer always wins.** Where the answer key
would disagree, the last column says so; raise surprises with P3.

### P1: Pathway 1 approvals with variety (mostly approvals by design; P2 and P3 supply C1 denials and NEEDS_INFO)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | Classic: 10 weeks of pain, NSAID + muscle relaxant, 6 PT visits + summary | Baseline | A | |
| 2 | Chiropractic course, 5 visits + discharge summary; DO orders | Chiropractic route | A | |
| 3 | Same story with CPT 72149 (with contrast) | CPT variant | A | |
| 4 | Same story with CPT 72158 | CPT variant | A | |
| 5 | Axial pain only, no leg symptoms | Pain type | A | |
| 6 | Radicular pain; neurology evaluation | Evaluator type | A | |
| 7 | Pain-management evaluation; gabapentin trial | Evaluator + medication | A | |
| 8 | Rheumatology evaluation, no inflammatory disease found | Evaluator, not Pathway 4 | A | Add no C4 finding. |
| 9 | Two PT courses; only the second is complete | Multiple courses | A | The best course counts. |
| 10 | PT at COSPT, a program named in the policy | Facility field | A | `facility: "cospt_back_neck"`. |
| 11 | Long Synthea chart; evidence spread over 6 notes | Long chart | A | `notes_count` is 3-15. |
| 12 | Medication stopped for intolerance (stomach upset) | Response = intolerant | A | |
| 13 | Activity modification only, no ADL statement | 1(d) "and/or" | A | |
| 14 | Over-the-counter ibuprofen first, then a prescription | Patient-reported meds | A | A trial starting before any evaluation is built as patient-reported. |
| 15 | Worsening course, pain 8-9 out of 10 | Worsening | A | |

### P2: Pathway 1 boundaries (each pair differs in one value only)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | Pain for 43 days, everything else met | Above 6 weeks | A | `boundary:duration_6_weeks` |
| 2 | Pain for exactly 42 days | At 6 weeks (not beyond) | D | `boundary:duration_6_weeks` |
| 3 | Treatment span of exactly 42 days | At the 6-week threshold | A | `boundary:treatment_span_6_weeks` |
| 4 | Treatment span of 41 days | Below the threshold | D | `boundary:treatment_span_6_weeks` |
| 5 | 3 PT visits + discharge summary | At 3 visits | A | `boundary:rehab_visits_3` |
| 6 | 2 PT visits + discharge summary | Below 3 visits | D | D under the default strict 1(a) reading; A if `require_discharge_summary` is switched off. |
| 7 | 3 chiropractic visits + discharge summary | Chiropractic threshold | A | |
| 8 | All PT ended about 7 months ago | 6-month lookback | D | `boundary:lookback_6_months`; lookback is 183 days. |
| 9 | PT straddles the 6-month line, 3+ visits inside it | Lookback counting | ? | **A** if at least 3 visits are within 183 days (and a discharge summary); D with only 2 inside. |
| 10 | Symptoms improving on treatment | Failed to improve | D | `symptom_course: "improving"` |
| 11 | Only evaluation is by physiatry | Ineligible evaluator (ADR) | D | |
| 12 | Only evaluation is in the ED | Ineligible evaluator | D | |
| 13 | 8 weeks of pain, all treatment in the last 3 weeks | Span vs duration | D | |

### P3: NEEDS_INFO and gates (age-gate rows are skipped in v1; see section 6)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | 5 PT visits, no discharge summary | Missing summary | N | |
| 2 | Chiropractic course, no discharge summary | Missing summary (chiro) | N | Needs 3+ visits; fewer is D. |
| 3 | Medication tried, response not documented | Missing response | N | Every trial `outcome: "undocumented"`; one documented trial makes 1(c) MET. |
| 4 | No ADL or activity impact documented | Missing 1(d) | ? | **D**: a missing 1(d) is NOT_MET, not INSUFFICIENT_EVIDENCE. |
| 5 | No eligible evaluation documented | Missing 1(b) | ? | **D**: a missing 1(b) is NOT_MET. |
| 6 | Two items missing at once | Multiple gaps | N | N only if both gaps are documentation gaps (discharge summary, medication response); if either is 1(b) or 1(d), D. |
| 7 | Missing summary, and only 2 visits | Not met outranks missing | D | |
| 8 | Ordered by a chiropractor (DC) | Orderer gate | D | `gate:orderer` |
| 9 | Ordered by a nurse practitioner (NP) | Orderer gate | D | The roster has NP/PA orderers only in primary care. |
| 10 | Ordered by a physician assistant (PA) | Orderer gate | D | As above. |
| 11 | Age 12, everything else met | Age gate | D | **Skipped in v1** (no teenage patients); the age gate is covered by ground-truth unit tests. |
| 12 | Age 13, everything else met | Age gate boundary | A | **Skipped in v1**, as above. |
| 13 | Missing summary, but a Pathway 2 red flag present | Met beats missing | A | |
| 14 | DC orders; cauda equina symptoms present | Gate beats red flag | D | |
| 15 | PT at a non-named clinic (default config) | Facility flag off | A | `facility: "other_pt_clinic"` |

### P4: Pathways 3-4 and decoys (keep Pathway 1 unmet in every case)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | Breast cancer history; concern for metastasis documented | Cancer history | A | C3 also needs localized lumbar pain: `pain_type` `axial` or `axial_and_radicular` (radicular-only gives **D**). |
| 2 | Prostate cancer history; concern documented | Cancer history | A | Same. |
| 3 | Lung cancer history; concern documented | Cancer history | A | Same. |
| 4 | Unexplained weight loss over 3 months; concern documented | Weight loss | A | |
| 5 | Suspicious lesion on a prior X-ray; concern documented | Imaging | A | |
| 6 | Cancer history, but no concern for malignancy documented | Decoy: needs concern | D | |
| 7 | Benign growth only | Decoy: benign | D | No cancer finding. |
| 8 | Weight loss from an intentional diet | Decoy: explained | D | **ADR 0010**: encode it as `weight_loss_explained` (detail `intentional_diet`, `documented_in` including `"note"`), which maps to no criterion, so **D**. A `body_weight` drop >= 5% that day backs it. Never as `unexplained_weight_loss`. |
| 9 | Rheumatoid arthritis | Inflammatory | A | |
| 10 | HIV | Immunosuppression | A | |
| 11 | Kidney transplant on tacrolimus | Immunosuppression | A | |
| 12 | Lupus (injected) | Inflammatory | A | |
| 13 | Multiple sclerosis (injected) | Demyelinating | A | |
| 14 | Suspected ankylosing spondylitis | Inflammatory | A | |
| 15 | One finished course of prednisone years ago | Decoy: not current | D | **C4 has no recency window**: encoding the old course as `immunosuppression` gives **A**. Leave it out of `findings`; for FHIR evidence add a `background_meds` prednisone item with `end_days_before_request` (the notes are briefed that it is a past, completed course). |

### P5: Pathways 5-7 and decoys (keep Pathway 1 unmet; Pathway 6 always needs the suspicion AND a supporting finding)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | Fall with an ED visit 30 days ago | Trauma | A | |
| 2 | Car accident exactly 90 days ago | Trauma boundary | A | `boundary:trauma_90_days` |
| 3 | Car accident 91 days ago | Trauma boundary | D | `boundary:trauma_90_days` |
| 4 | Lifting strain, no significant trauma | Decoy: not significant | D | No `lumbar_trauma` finding (any `lumbar_trauma` counts as significant). |
| 5 | Suspected disc-space infection + fever | Infection + fever | A | |
| 6 | Suspected epidural abscess + high ESR | Infection + ESR | A | |
| 7 | Suspected infection after recent spine surgery | Infection + surgery | A | |
| 8 | Suspected infection + IV drug use | Infection + IVDU | A | |
| 9 | Suspected infection + urinary tract infection | Other source | A | |
| 10 | Fever and high ESR, but no suspicion documented | Decoy: needs suspicion | D | |
| 11 | Suspected infection, no supporting finding | Needs one support | D | |
| 12 | Laminectomy 8 months ago, significant new symptoms | Surgery within a year | A | "Within the past 6 months to 1 year" is read as within 365 days (ADR 0005). |
| 13 | Fusion 2 years ago, hardware loosening on X-ray | Hardware failure | A | |
| 14 | Older surgery; complication limiting walking | Post-op complication | A | |
| 15 | Surgery 5 years ago, ordinary back pain | Decoy: old surgery | D | |

### P6: Pathways 8-10 and multi-pathway (keep Pathway 1 unmet except in the multi-pathway rows)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | Spondylolisthesis on X-ray, pain 6 out of 10 | Imaging + pain >= 5 | A | C8 uses the **most recent** pain score: the latest score must be >= 5. |
| 2 | Spondylolisthesis, pain 4, no claudication | Pain boundary | D | `boundary:pain_score_5` |
| 3 | Spondylolysis on bone scan, pain exactly 5 | Pain boundary | A | `boundary:pain_score_5` |
| 4 | Spondylolysis on CT, neurogenic claudication | Imaging + claudication | A | |
| 5 | Stenosis on CT, pain worse when standing | Stenosis + symptom | A | C9 needs `neurogenic_claudication` **as well**; without it, **D**. |
| 6 | Stenosis, wide-based gait | Stenosis + exam | A | Needs `neurogenic_claudication` and `wide_based_gait_or_abnormal_romberg`. Encoding it as `gait_abnormality` approves via C2 instead (a tag error). |
| 7 | Stenosis on imaging, no claudication | Decoy: imaging only | D | |
| 8 | Claudication symptoms, no imaging | Decoy: no imaging | D | |
| 9 | Concern for a syrinx | Cyst or mass | A | |
| 10 | Schmorl's node on X-ray needing follow-up | Schmorl's node | A | |
| 11 | Paget's disease | Paget's | A | |
| 12 | X-ray: mild degenerative changes only | Decoy: nonspecific | D | |
| 13 | Pathways 1 and 2 both met | Multi-pathway | A | |
| 14 | Pathways 8 and 9 both met | Multi-pathway | A | |
| 15 | Pathway 10 met; Pathway 1 missing its summary | Met beats missing | A | |

### P7: Documentation traps (if the notes hide or blur a fact, the spec must say so too)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | "Denies saddle anesthesia, no bladder changes"; 3 weeks | Negation | D | `trap:negation`; no findings in the spec. |
| 2 | "No history of malignancy" | Negated history | D | Keep Pathway 1 unmet. |
| 3 | Family history of cancer, not personal | Not the patient | D | No cancer finding; `documentation.mentions: [{"mention": "family_history", "topic": "cancer", "detail": "mother, breast cancer at 58"}]` makes the notes carry it. |
| 4 | Copy-forward: 2 real PT visits, text repeated in later notes | Duplicate counting | D | The spec lists 2 visits. |
| 5 | Heavy abbreviations ("PT x6, d/c summ rec'd") | Abbreviations | A | |
| 6 | Notes disagree on onset (8 vs 4 weeks) | Conflict flag | A | Start from **mri-0007**: `conflicts: [{"fact": "onset_days_before_request", "values": [56, 28]}]`. Care began 54 days ago, so the 28-day value postdates it and is **resolvable**: duration stays MET -> **A**, with the `conflicting_evidence` flag (ADR 0009, ground truth 1.5). An onset conflict is N only if both values are consistent with the dated care (rarely possible with the rest of Pathway 1 met). `trap:onset_conflict` |
| 7 | FHIR shows 6 PT visits, notes say 2 | Source conflict | N | Start from **mri-0008**: `{"fact": "rehab_visit_count", "course": 0, "values": [6, 2], "sources": ["fhir", "notes"]}` (`"notes"` = every note, the PT discharge summary included) -> 1(a) INSUFFICIENT_EVIDENCE -> **N**. `[6, 4]` is the flagged-only **A** version (both at least 3). `trap:source_conflict` |
| 8 | Retired code M54.5 on the order | Code flag | A | `order.diagnosis_codes: ["M54.5"]` puts the retired, non-billable code on the MRI order while the chart keeps M54.50; the answer key adds the flag `nonbillable_order_code:M54.5` (ground truth 1.6); `trap:retired_code`. |
| 9 | Red flag recorded only in the notes | Notes-only evidence | A | `documented_in: ["note"]` |
| 10 | Red flag recorded only in FHIR | FHIR-only evidence | A | `documented_in: ["fhir"]` with `chart_data` (section 5b). Use evidence that naturally has no note, such as a lab result (e.g. a high ESR), never a finding from a visit whose own notes would describe it (an ED visit's notes say why the patient came in). |
| 11 | Vague notes ("did some PT") | Missing detail | ? | `{"fact": "rehab_visits_unquantified", "course": 0}`: 1(a) INSUFFICIENT_EVIDENCE -> **N**. `trap:vague_notes` |
| 12 | "History of cauda equina, 2015, resolved" | Historical vs current | ? | **C2 has no recency window**: encoded as a finding it gives **A**; left out of `findings` (notes only), **D**. Leave it out, and add `documentation.mentions: [{"mention": "resolved_history", "topic": "cauda_equina", "detail": "cauda equina syndrome 2015, decompressed, fully resolved"}]` so the notes carry it. `resolved_history` is refused on a topic whose past occurrence a criterion still counts (cancer for C3, spine surgery for C7, RA / lupus / MS / HIV / immunosuppressants for C4, trauma, infection and the other C6 supports, radiologic and C10 findings): the answer key ignores mentions, so encode those as findings. Allowed: `note_facts.RESOLVED_HISTORY_TOPICS` (C2 deficits, antalgic gait, extension pain). |
| 13 | Misspellings ("sadle anestesia") | Robustness | A | Add doc style `misspelled_findings`; the misspelled finding must be the one that decides the case (the only met criterion). auto_check needs a declared typo inside the finding's own words in its quote (a typo elsewhere in the sentence does not count). |
| 14 | One key sentence in a long chart | Needle in a haystack | A | `notes_count` up to **15**, plus the Synthea patient's own notes; the injected visits must supply 15 notes. A 40-note chart is not possible. |
| 15 | Clinician and patient disagree on medication response | Conflicting response | ? | `{"fact": "medication_outcome", "trial": 0, "values": ["no_relief", "relief"]}`: a response is documented either way, so 1(c) stays MET -> **A**, flagged. It affects 1(c) only. `trap:conflicting_response` |

### P8: Pathway 2 red flags (keep Pathway 1 unmet, short duration, in every case)

| # | Scenario | Tests | Deck | Answer-key notes |
|---|---|---|---|---|
| 1 | Urinary retention | Bladder | A | |
| 2 | Fecal incontinence | Bowel | A | |
| 3 | Saddle anesthesia | Saddle | A | |
| 4 | Cauda equina syndrome | Cauda equina | A | |
| 5 | Weakness graded 3 out of 5 | At the threshold | A | `boundary:weakness_grade_3` |
| 6 | Weakness graded 4 out of 5 | Above the threshold | D | `boundary:weakness_grade_3` |
| 7 | Asymmetric reflexes | Reflexes | A | |
| 8 | Ankle clonus | Clonus | A | |
| 9 | Positive Babinski sign | Pathologic reflex | A | `detail: "babinski"` |
| 10 | Spasticity | Spasticity | A | |
| 11 | Ataxic gait | Neurological gait | A | `gait_abnormality` with `detail: "ataxic"` |
| 12 | Antalgic gait only | Trap: a limp | D | `antalgic_gait` (ADR 0007); `trap:antalgic_gait` |
| 13 | Severe, progressive sensory loss | Sensory loss | A | |
| 14 | Mild, intermittent numbness | Decoy: not severe | D | No finding (the enum only has severe/persistent/progressive sensory loss). |
| 15 | Urinary frequency explained by a known UTI | Decoy: other cause | D | **ADR 0008**: encode it as `urinary_symptoms_non_neurologic` (detail `frequency`), which maps to no criterion, so **D**. Never as the C2 urinary finding. |

---

## 5. Encoding rules the answer key depends on

- **Pathway 1** (all must hold): onset **> 42** days; course not `improving`; treatment span inside the
  183-day lookback **>= 42** days; a PT/chiropractic course with **>= 3 visits inside 183 days and a
  discharge summary** (default strict reading, ADR 0004); an evaluation by PCP, rheumatology, orthopedics,
  pain management, neurology or neurosurgery inside 183 days (physiatry, ED and others don't count); a
  medication trial with a documented outcome; ADL interference or activity modification.
- **NEEDS_INFO** comes only from documentation gaps: 3+ visits without a discharge summary, every
  medication trial `undocumented`, or a documentation conflict that changes a result (section 5a). A missing 1(b) or 1(d), fewer than 3 visits, or a too-short duration
  is NOT_MET, and NOT_MET outranks INSUFFICIENT_EVIDENCE.
- **Gates first:** age >= 13 and an MD/DO orderer. A met criterion never overrides a failed gate.
- **Red flags have no recency window except** trauma (<= 90 days) and post-op new symptoms (surgery
  <= 365 days). Date each finding on the day the chart shows it, even years back, and let the answer key
  apply the windows: a fracture 900 days ago is `lumbar_trauma` at 900 and does not meet C5; a cancer
  history counts at any age. A resolved historical exam or symptom finding (e.g. cauda equina years ago)
  stays out of `findings` and goes in the notes only.
- **C3** needs `suspected_malignancy` + localized pain (`axial` or `axial_and_radicular`) + one support.
- **C6** needs `suspected_spinal_infection` + one support. **C9** needs stenosis + `neurogenic_claudication`
  + (pain worse standing/extension or wide-based gait/Romberg). **C8** uses the latest pain score.
- **Antalgic gait** is `antalgic_gait`, never `gait_abnormality` (ADR 0007). **Urinary symptoms with a
  documented non-neurological cause** (e.g. a known UTI) are `urinary_symptoms_non_neurologic`, never the
  C2 urinary finding (ADR 0008). **Weight loss with a documented cause** (an intentional diet, an
  exercise program) is `weight_loss_explained` with that `detail`, never `unexplained_weight_loss`
  (ADR 0010); it needs `"note"` in `documented_in`, since the notes must state the cause.
- **Builder limits today:** medications must be one of naproxen 500 mg, cyclobenzaprine 10 mg,
  ibuprofen 400/600 mg, meloxicam 15 mg, gabapentin 300 mg (written like `"naproxen 500 mg PO BID"`);
  others need a verified RxNorm code first. The MRI-ordering visit (the orderer's last in-person visit)
  must be within 14 days of the request. `notes_count` is 3-15 and must be fillable from the visits. An
  exam finding recorded in FHIR needs an in-person visit (evaluation, rehab or ED) that day; labs,
  vitals, imaging, history, surgery and trauma go in `chart_data` (section 5b).
- **Base patients** are chosen by the selector from a clean pool aged 18-70 with one private insurer.
  `allowed_confounders` (P4) uses real Synthea history: `rheumatoid_arthritis`, `hiv`,
  `immunosuppressant`, `spinal_infection_or_ivdu` (not `cancer` in v1; see section 6); such specs must
  also list the matching finding, backed by `history.from_base` when it is documented in FHIR.

### 5b. chart_data: the evidence in the chart (Pathways 3-10)

`findings` is what the answer key reads; `chart_data` is what the builder writes into the chart. Each
finding has one documentation class (`data/generators/chart_data.py`):

| class | findings | in FHIR as |
|---|---|---|
| exam | the C2 deficits, `antalgic_gait`, `urinary_symptoms_non_neurologic`, `wide_based_gait_or_abnormal_romberg`, `pain_worse_standing_or_extension` | exam Observation at that day's in-person visit |
| chart | everything below | its `chart_data` item |
| notes only | `suspected_malignancy`, `suspected_spinal_infection`, `significant_new_postop_symptoms`, `postop_complication_affecting_adls`, `neurogenic_claudication` | never: `documented_in: ["note"]` only |

| chart_data | what the builder injects | shows (needs that finding with `"fhir"`) |
|---|---|---|
| `labs`: `test` (esr, crp, alkaline_phosphatase, wbc), `days_before_request`, `value` | lab Observation with unit, reference range and H/L/N, at that day's evaluation or ED visit, else a nurse visit | `elevated_esr` if the ESR is above range (male 0-15, female 0-20 mm/h; needs a fixed `sex`). CRP, ALP and WBC are texture only. |
| `vitals`: `body_temperature` with `value` (Celsius); `body_weight` with `change_percent` | vital-sign Observation; weight = the base patient's last Synthea weight x (1 + change) | `fever` at >= 38.0; at <= -5% `unexplained_weight_loss`, or `weight_loss_explained` if the spec lists it that day |
| `imaging`: `study` (xray_lumbar, ct_lumbar, mri_lumbar, bone_scan, spect), `impression`, `shows` | radiology Encounter + ImagingStudy + DiagnosticReport (impression as conclusion) + a radiology-report note slot | each `shows` entry: spondylolysis/-listhesis, stenosis, cyst/mass, Schmorl's node, positive bone scan/suspicious lesion, hardware failure, Paget's |
| `history`: `condition`, `onset_days_before_request`, optional `resolved_days_before_request`; **or** `from_base` (`cancer`, `rheumatoid_arthritis`, `hiv`, `immunosuppressant`) alone | problem-list Condition asserted by the right specialist (oncology, rheumatology, neurology, PCP); `from_base` injects nothing and points at the base patient's own Synthea Condition (needs that category in `allowed_confounders`; the build fails if the base record has no such Condition, and the finding must be dated after its onset). `immunosuppressant` means transplant history. | cancers -> `cancer_history`; RA, lupus, AS -> `suspected_inflammatory_process`; MS, ALS -> `suspected_demyelinating_process`; HIV -> `immunosuppression`; Paget's -> `pagets_disease`; UTI, IV drug use -> `iv_drug_use_or_other_infection_source` |
| `procedures`: `procedure`, `days_before_request`, optional `level` | surgical (inpatient: laminectomy/discectomy 1 day, fusion 3 days) or pain-management Encounter + Procedure + operative / procedure note slot | surgeries -> `prior_lumbar_surgery` or `recent_spinal_surgery`; injections -> `recent_invasive_procedure` |
| `injuries`: `injury` (lower_back_injury, lumbar_fracture), `mechanism`, `days_before_request` | ED Encounter (or that day's ED evaluation) + injury Condition + ED note slot | `lumbar_trauma` (significant trauma only; no lifting strains) |
| `background_meds`: `name` (tacrolimus, methotrexate, prednisone), start, optional end, optional `for_condition` | MedicationRequest from the prescribing specialist (`active`, or `completed` with an end date) | `immunosuppression` while still taken on the request date; an ended course shows nothing but can back the finding while it was taken |

**Dates.** A point item (lab, vital, imaging, procedure, injury) shows its finding on its own day; a
history condition from its onset onward (a UTI only until it resolves); a background medication from its
start to its end. Historical items can be years before the request, but not before the patient's birth.
Encounters before the episode's onset carry no low-back-pain reason.

**Normal results are allowed** and show nothing: a normal ESR, an afebrile temperature, stable weight, an
X-ray with `shows: []`. Use them as decoys.

```json
"findings": [{"finding": "elevated_esr", "days_before_request": 7, "documented_in": ["fhir"]},
             {"finding": "radiologic_spinal_stenosis", "days_before_request": 20, "documented_in": ["fhir", "note"]}],
"chart_data": {"labs": [{"test": "esr", "days_before_request": 7, "value": 48}],
               "imaging": [{"study": "ct_lumbar", "days_before_request": 20, "shows": ["radiologic_spinal_stenosis"],
                            "impression": "Severe central canal stenosis at L4-L5."}]}
```

Check the link rule on your branch with `python scripts/validate_schemas.py` (no pool needed).

### 5a. Conflicting documentation (ADR 0009)

When the notes will disagree, the spec must say so (rule 7): add `documentation.conflicts`. The spec's own
field stays the value written to FHIR and must be one of `values`; the note writer puts the others in the
notes.

| fact | extra keys | affects | example |
|---|---|---|---|
| `onset_days_before_request` | `values` (days) | C1 duration | `[56, 28]` |
| `rehab_visit_count` | `course`, `values` (visit counts) | C1(a) | `[6, 4]` |
| `rehab_visits_unquantified` | `course` | C1(a) | "did some PT" |
| `medication_outcome` | `trial`, `values` (outcomes) | C1(c) only | `["no_relief", "relief"]` |
| `finding_present` | `finding` (a C2 finding), `values: [true, false]` | C2 | saddle anesthesia documented, then denied |

The answer key re-evaluates only that step for each value: **different results make it
INSUFFICIENT_EVIDENCE** (usually NEEDS_INFO overall); identical results change nothing. **Every conflict is
flagged** in `expected.flags` either way. Conflicts on C3-C10 findings are not supported yet.

`sources` names where each value is written, in the order of `values`: `fhir` (the spec's own value,
in the structured data), a note source (`pcp_note`, `pt_note`, `chiro_note`, `ortho_note`, `ed_note`,
`nursing_note`, `<specialty>_note`), `notes` (every note) or `patient`.

**When a conflict trap is fair.** Write a NEEDS_INFO conflict only if **a careful human reviewer could
not resolve it from the rest of the chart.** If one value is impossible given other dated facts, a
careful reader treats it as a charting error and decides on the other value; labelling that case
NEEDS_INFO would grade a correct agent as wrong. The answer key applies this to onsets: **an onset
value that postdates documented care** (an evaluation, a medication start or a rehab visit) is
resolvable, so it is dropped before re-evaluation and only flagged (mri-0007). For other facts, check
fairness yourself during the PDF self-check:

| Fair (unresolvable): NEEDS_INFO | Unfair (resolvable): don't label it NEEDS_INFO |
|---|---|
| FHIR has 6 PT encounters, every note says 2, nothing else counts the visits (mri-0008) | The PT discharge summary says 6 visits, one PCP phone note says "PT x2" (the PT's own record settles it) |
| PCP note: onset 8 weeks ago; ortho note: 5 weeks ago; all care began within the last 4 weeks | Onset 4 weeks ago in one note, but the first PCP visit for this pain was 7 weeks ago |
| Saddle anesthesia documented by the ED physician, denied at the next day's ortho exam | A finding "denied" in a note dated before it first appeared (that is onset, not a conflict) |

A resolvable conflict is still worth testing: the answer is then the plausible value's result plus the
flag (an A or D row), never N.

---

## 6. Coverage, release and open decisions

**Done means** (`python scripts/coverage_report.py` shows no empty required cell): every pathway has
approvals and at least one decoy or boundary denial; Pathway 1 also has NEEDS_INFO; every boundary is
tested on both sides; every trap appears at least once; all three outcomes and both gates are covered;
about 20% dev, 80% blind test. The required set lives in `data/scenarios/coverage_requirements.json`.

| | Approved | Denied (decoy or boundary) | Needs info |
|---|---|---|---|
| C1 | P1 | P2 | P3 |
| C2 | P8 | P8 | – |
| C3, C4 | P4 | P4 | – |
| C5, C6, C7 | P5 | P5 | – |
| C8, C9, C10 | P6 | P6 | – |
| Gates | P3 | P3 | – |
| Traps | P7 | P7 | P7 |

**Releases** are git tags `data-v1` through `data-v4` (120+ cases), plus a zip on the shared drive, so
everyone runs on the same data without running Synthea. **`data-v1` holds the 16 cases with notes:**
the starting specs mri-0001..0008 and the exemplars mri-0101..0108 (all dev), loaded into HAPI and
verified with `scripts/load_hapi.py`. Each release: coverage report, partner review of the spec PRs,
build, notes, auto-check, HAPI load and verification, package, tag.

- **The repo owner packages** a release from `main`:
  `python scripts/package_release.py data-v1` writes `data/releases/data-v1.zip` (about 100 MB: the
  curated pool, the index files and the built bundles), `data-v1.zip.sha256` and `data-v1.manifest.json`.
  The manifest lists every file's size and SHA-256, the git commit, each spec's split and decision, and
  each built bundle's validation result and empty note slots. It refuses to run if a curated patient is
  missing or a built bundle fails validation, and never overwrites an existing release. Upload all
  three files, then tag the commit: `git tag data-v1 && git push origin data-v1`.
- **Everyone unpacks** it: `git checkout data-v1`, then
  `python scripts/unpack_release.py /path/to/data-v1.zip`. It checks the zip against its `.sha256`, rejects
  files that are not in the manifest or would land outside `data/synthea/{index,pool,built}/`, verifies
  every file before moving anything into place, and refuses to overwrite local files that differ
  (`--force` to replace them). A local file that differs only in line endings (the committed index
  files, CRLF from a Windows-packaged release against LF on macOS or Linux) is left as it is. It warns if your checkout is not the commit the release was made from.
- **Loading HAPI:** `docker compose up -d hapi-fhir`, then `python scripts/load_hapi.py` (hospital and
  practitioner bundles first, then every built case; re-runnable, and it verifies each case by querying
  HAPI back). See the README's "Getting the data".

**Dev/test split:** patients are split by `sha256(filename)` (about 20% dev), and a spec only gets a
patient from its own split, so a patient is never in both. Build and tune only on dev specs; test specs
and their notes are opened only by the evaluation run.

**Branches and PRs** (`CONTRIBUTING.md`): **never push to `main`; every change goes through a pull
request** (GitHub has no branch protection here, so this is a team rule). Teammates work on their own
branches (`specs/p2-boundaries`, `ehr-mcp/get-documents`), prefix commit messages with the workstream,
pull `main` daily, and open PRs: **spec PRs carry unassigned specs, list the PDF self-check, and need
one approval from the author's review partner** (P1-P2, P3-P4, P5-P6, P7-P8); P3 answers policy
questions. After merge the repo owner runs the batch and commits its results.

**Known limitations in v1:**
- **No age-gate specs.** The clean base pool is 18-70, so there are no 12- or 13-year-old patients; P3
  #11-12 are skipped and `gate:age` / `boundary:age_13` are not required. The age gate (12 denied, 13
  passes) is covered by the ground-truth unit tests (`tests/test_ground_truth.py::test_age_gate_boundary`).
- **Long charts** top out at 15 injected notes (P7 #14).
- **No real-history cancer cases in v1.** The curated cancer patients are almost all on Medicare or
  Dual Eligible coverage (0 of 3 dev and 1 of 22 test pass), so they fail the commercial payer rule. P4
  writes C3 cases with injected cancer history (`chart_data.history`, e.g. mri-0101).
- **P4's dev specs use injected history** (`chart_data.history` / `background_meds`): dev has only 1
  immunosuppressant and 0 HIV real-history patients left (its one RA patient is mri-0102's). **Real
  history (`allowed_confounders` + `history.from_base`) is for P4's test specs:** 3 RA, 3
  immunosuppressant (transplant) and 3 HIV patients pass the payer rule there.
