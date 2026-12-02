# PDF crosswalk: MRI lumbar policy v0.13.0

Every requirement in `MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf` (Capital Health Plan,
Commercial, last UMWG approval 12/11/25) beside the rule that encodes it in
`chp_mri_lumbar_outpatient_com.json`. Use it to sign the encoding off against the PDF: read a row,
check the PDF, then confirm or change the reading.

**Reading:** **Literal** = the rule says what the PDF says. **ADR** = a decided reading, with its
decision record. **Interpretation** = a reading the PDF leaves open, recorded as a `review_note` to
confirm. **Decision needed** = an open choice for the policy owner (P3), an ADR candidate.

## Scope and administration (page 1, page 3)

| PDF | Rulebook | Reading |
|---|---|---|
| Outpatient lumbar spine MRI, CPT 72148, 72149 and 72158 | `applies_to.setting` outpatient; `applies_to.services` (the three CPTs, displays checked against `verified_codes.json`) | Literal |
| "Prior authorization is required for this service to be covered" | `applies_to.prior_auth_required: true` | Literal |
| Applies to Commercial members | `applies_to.products: ["Commercial"]` | Literal |
| Members 13 years of age or older | Gate `G1_age`: age on the request date >= 13; else DENIED `administrative_age_not_eligible` | Literal; ADR 0005 (gates first) |
| ALL MRI requests MUST be ordered by an M.D. or D.O. assuming responsibility for the patient (Medicare rules adopted; chiropractors limited to conservative care) | Gate `G2_orderer`: the order's credential classified as M.D./D.O. (also "M.D.", "MD, PhD"); another credential (DC, NP, PA...) DENIED `administrative_orderer_not_eligible`; none documented NEEDS_INFO | Literal; ADR 0005. Interpretation: "assuming responsibility for management" is not tested separately |
| "Low Back pain complicated by any one of the following" | Gate `G3_low_back_pain` (back or radicular pain documented, else NEEDS_INFO) and `decision.criteria_logic`: ANY of C1-C10 | Literal for ANY; **Decision needed** for the back-pain gate (new in 0.9.0; the answer key assumes back pain) |
| Approvals made by: Medical Director, Physician Reviewer, Medical Services Coordinator, Nurse Reviewer, authorized CCD staff | `approvers`; `decision.denied_means`: a DENIED is the agent's recommendation, routed to a physician reviewer | Literal |
| Source document: Medicare rules on chiropractors ordering tests | Recorded here; it is the reason for the orderer gate | Literal |
| Approval history (G&A 2016, 2017; UMWG 2018-2025) | `source.approval_history`, `source.effective_date` 2025-12-11 | Literal |

## Criterion 1: persistent pain after failed conservative treatment (page 1, footnote page 3)

| PDF | Rulebook | Reading |
|---|---|---|
| Persistent low back and/or radicular pain beyond 6 weeks | `C1.duration`: more than 42 days from onset to the request date; competing onsets checked per value | Literal; ADR 0009 (conflicts) |
| In the last 6 months, symptoms failed to improve | `C1.failed_to_improve`: the most recent course in the last 183 days is unchanged or worsening | Interpretation: 6 months = 183 days; the latest course decides; undocumented course = NEEDS_INFO |
| ...despite 6 weeks of documented conservative treatment | `C1.treatment_6_weeks`: at least 42 days from the first to the last documented treatment (since the onset, last 183 days): a visit on its date, a medication trial to its stated end | Interpretation (the answer key's reading): the course's own length, not the time since it began |
| ...that has included ALL of (a)-(d) | `C1.all` | Literal |
| (a) Active participation in PT (COSPT Back and Neck, TMH Outpatient Rehab) or chiropractic-directed care | `C1.a.program`: with `require_named_pt_facility` off (default), any PT program or chiropractor; on, a named program or a chiropractor | ADR 0006 (the names are examples) |
| (a) ...at least 3 visits and/or a discharge summary; footnote: at least 3 sessions in the past 6 months that INCLUDES a discharge summary from the therapist or chiropractor | `C1.a.sessions`: with `require_discharge_summary` on (default) at least 3 visits AND a discharge summary (3+ visits without one = NEEDS_INFO); off, 3 visits OR a summary | ADR 0004 (the footnote's strict reading) |
| (b) Evaluation by PCP, rheumatologist, orthopedist, pain management, neurologist or neurosurgeon | `C1.b` (`eligible_evaluation`, last 183 days) | Literal. Interpretation: physiatry, ED, urgent care and spine surgery are not on the list (**ADR 0012 to write**); a telephone contact (a PCP telephone follow-up) is not an evaluation |
| (c) Trial use of, and documentation of the response to, analgesics and/or other appropriate medications | `C1.c`: a trial of a drug used for the pain, and a documented response (none = NEEDS_INFO); competing responses for one drug are flagged; a finished trial written up in a note inside the window with no trial dates counts there (P3 decision, 0.13.0), but adds nothing to the treatment span | Literal. Interpretation: "other appropriate medications" is a drug list (NSAIDs, muscle relaxants, neuropathic agents, opioids, oral steroids) |
| (d) Interference with ADLs and/or modification of activity | `C1.d`: ADL interference OR activity modification, last 183 days | Literal |

## Criterion 2: objective neurological deficits (pages 1-2), ANY of

Every deficit is checked per side: documented and then denied is a conflict (NEEDS_INFO, flagged,
ADR 0009); a resolved, historical finding does not count.

| PDF | Rulebook | Reading |
|---|---|---|
| Urinary urgency, frequency, retention, or overflow incontinence | `C2.urinary` (`urinary_symptoms`), checked per symptom | Literal; ADR 0008: not when a documented non-neurological cause explains it, a UTI or the others the ADR names (BPH, a diuretic, pregnancy; within 30 days, a first guess); stress incontinence is not on the PDF's list |
| Fecal incontinence | `C2.fecal` | Literal |
| Spasticity | `C2.spasticity` | Literal |
| Sensory loss that is severe, persistent, or progressive | `C2.sensory` | Interpretation: an objective dermatomal or limb deficit counts as severe, persistent or progressive; one written as mild, intermittent, occasional, slight, minimal or transient does not |
| Objective muscle weakness of <= 3 | `C2.weakness`: documented weakness with an MRC grade of 3/5 or lower | Literal (confirmed against the PDF); weakness with no grade = NEEDS_INFO; a normal exam ("strength 5/5", "normal strength") is not weakness, and a grade alone ("EHL 3/5") is |
| Asymmetric hypo or hyperreflexia | `C2.reflexes`: a reflex change on one side (a side or an asymmetry word); bilateral, symmetric or "throughout" changes do not count | Literal |
| Clonus | `C2.clonus` | Literal |
| Pathologic reflexes (e.g., Babinski, Chaddock, Oppenheim, grasp) | `C2.pathologic_reflexes` (also Hoffmann, an upper motor neuron sign) | Literal; the list is "e.g." |
| Gait abnormality (e.g., ataxic) | `C2.gait`: named neurological gaits only (ataxic, spastic, steppage, foot drop, wide-based); a generic "abnormal" or "unsteady" gait does not count | ADR 0007: antalgic gait does not count. **Decision needed**: a wide-based gait counts for C2 too (a Romberg sign or wide-based stance only for C9) |
| Cauda equina syndrome | `C2.cauda_equina` | Interpretation: the syndrome, not a suspicion of it (its signs count through their own bullets) |
| Saddle anesthesia | `C2.saddle` (the saddle region by any name, with a sensory-loss word) | Literal |

## Criteria 3-10 (pages 2-3)

| PDF | Rulebook | Reading |
|---|---|---|
| **3.** Documented concern for / suspected malignancy | `C3.suspicion` (a suspicion word required) | Literal |
| ...with localized lumbar pain | `C3.localized_pain` (undocumented = NEEDS_INFO) | Literal |
| ...and ANY of: personal history or concurrent diagnosis of cancer | `C3.cancer_history` (any time; not a suspicion) | Literal |
| ...unexplained weight loss | `C3.weight_loss_reported`; `C3.weight_loss_measured` (a drop of 5% or more in 6 months) | ADR 0010: diet or exercise explains it, wherever the note says so in that sentence ("weight loss, intentional, from a diet"); an unchanged diet or exercise does not. Interpretation: the 5% / 6 months threshold. **Decision needed**: the measuring period (the synthetic baseline can be 1-3 years old) |
| ...positive bone scan or suspicious lesion found on other imaging | `C3.bone_scan`, `C3.lesion` (in an imaging report, or a mention that names the imaging) | Literal |
| **4.** Immunosuppression, suspected inflammatory process (e.g., ankylosing spondylitis), or demyelinating process (e.g., immunosuppression medications, RA, lupus, MS, ALS, HIV/AIDS) | `C4` ANY of: an immunosuppressant still taken, HIV/AIDS or transplant, current chemotherapy, a known or suspected inflammatory process, a known or suspected demyelinating process | Literal. Interpretation: current chemotherapy is immunosuppression; a short steroid burst for the back pain itself would count (confirm) |
| **5.** Documentation of recent significant lumbar spine trauma within the last 3 months | `C5.trauma`: a spinal injury at most 90 days before the request (inclusive); a rounded "3 months ago" decides only if its whole range does | ADR 0011 (90 days). Interpretation: "significant" by mechanism (a lifting strain is not); "lumbar": an injury must name the back or spine, so one naming another body part or no site (a coded burn or laceration) does not count |
| **6.** Suspected spinal infection (vertebral osteomyelitis, disc space infection, epidural abscess) | `C6.suspicion` (the infection placed in the spine) | Literal |
| ...AND ONE of: fever | `C6.fever_c` / `C6.fever_f` / `C6.fever_reported` | Interpretation: 38.0 C / 100.4 F |
| ...elevated ESR | `C6.esr_flag` (the lab's high flag) / `C6.esr_reported` | Interpretation: the PDF gives no threshold |
| ...recent history of spinal surgery | `C6.surgery` (any spinal level) | Interpretation: "recent" has no window yet (as the answer key) |
| ...positive bone scan | `C6.bone_scan` | Literal |
| ...recent history of IV drug abuse, other source of infection, or recent invasive procedure | `C6.ivdu`, `C6.other_source`, `C6.invasive_procedure` | Interpretation: "recent" has no window yet |
| **7.** Prior lumbar spine surgery | `C7.surgery` (cervical and thoracic excluded; no level stated = lumbar) | Interpretation (confirm the default level) |
| ...AND ONE of: surgery within the past 6 months to 1 year with significant new symptoms | `C7.new_symptoms`: surgery at most 365 days ago and new post-op symptoms | **Decision needed**: within 365 days (the answer key) vs the literal 183-365 days |
| ...concern for post-op complication interfering with functional ADLs (walking, sitting, standing, transfers) | `C7.complication` | Literal |
| ...concern for and/or imaging showing hardware failure | `C7.hardware` | Literal |
| **8.** Radiologic evidence of spondylolysis or spondylolisthesis (x-ray, bone scan, CT, SPECT) | `C8.imaging` (in an imaging report, or a mention that names the imaging) | Literal |
| ...and ONE of: pain at least 5 on the 0-10 scale | `C8.pain` (the latest score) | Interpretation: the latest score decides |
| ...or symptoms of neurogenic claudication or pseudoclaudication | `C8.claudication` | Literal |
| **9.** Radiologic evidence of spinal stenosis | `C9.imaging` | Literal |
| ...with progressive or debilitating neurogenic claudication or pseudoclaudication | `C9.claudication` | **Decision needed**: "progressive or debilitating" is not tested separately (as the answer key) |
| ...including ONE of: pain worse with prolonged standing and activities requiring lumbar extension | `C9.standing_extension` | **Decision needed**: matched as standing OR extension (the answer key's finding) |
| ...wide-based gait or abnormal Romberg test | `C9.gait_romberg` | Literal |
| **10.** Evaluation for, or concern for: a spinal cyst or mass that may not be related to malignancy (e.g., syrinx) | `C10.cyst_mass` (in or beside the spine) | Literal |
| ...further evaluation or follow-up imaging of a Schmorl's node following x-ray detection | `C10.schmorl` | Interpretation: not yet checked that an x-ray found it first |
| ...Paget's disease | `C10.paget` | Literal |

## Readings that apply throughout

| Topic | Reading | Where |
|---|---|---|
| "6 months" | 183 days | every C1 window |
| This episode only | C1 counts treatment on or after the onset, never planned care, and a historical fact only by a date it states | `since`, `temporality`; semantics section 2 |
| Missing documentation | INSUFFICIENT_EVIDENCE (NEEDS_INFO), never a denial, where the PDF requires documentation | `if_absent` on the leaves |
| Conflicting notes | Each value checked; different results = NEEDS_INFO with a flag; an onset after the first care is a charting error | ADR 0009; semantics sections 6.4, 9 |
| A DENIED | The agent's recommendation, routed to a physician reviewer, not a final determination | `decision.denied_means`; ADR 0005 |

## Open decisions (for the policy owner)

1. The back-pain gate (`G3_low_back_pain`).
2. C2 vs C9: does a wide-based gait with no stenosis meet C2?
3. C3: the period for measured weight loss.
4. C7: within 365 days, or only 183-365 days.
5. C9: "progressive or debilitating"; standing AND extension.
6. ADR 0012: physiatry, ED, urgent care and spine surgery are not 1(b) evaluators.
7. Thresholds without a PDF number: fever 38.0 C, ESR the lab's high flag, weight loss 5%.
8. "Recent" in C6 (no window yet); the default level of a surgery; a steroid burst in C4; Schmorl's
   node found first on an x-ray.
