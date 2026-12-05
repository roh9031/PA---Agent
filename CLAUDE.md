# CLAUDE.md

Project context and conventions for AI assistants and teammates working in this repo.

## What this is
A prior-authorization (PA) agent for NU Launch Labs. Given an order, it gathers evidence from a synthetic
EHR (HAPI FHIR), checks it against structured payer criteria, drafts a cited PA packet, verifies it
(deterministic code + a second LLM from a different family), and routes it to a nurse before submitting to a
**mock** payer. Synthetic data only, no real PHI. It is administrative decision support, not clinical decision-making.

Core rule: **the LLM never invents facts.** It extracts quotes with character offsets, and code verifies every
quote, date, lab value, drug, and code. `INSUFFICIENT_EVIDENCE` is always a valid answer.

Background docs: `README.md`, `docs/scope.md`, `docs/architecture.md`, `docs/data-generation.md`,
`docs/timeline.md`, `docs/decisions/`. Project deck: `project_plan/PA_Agent_Presentation.pptx` (gitignored).

## Use case A: outpatient lumbar spine MRI (built first)
- CPT **72148** (w/o contrast), **72149** (with contrast), **72158** (w/o then with).
- Policy: Capital Health Plan, *Precertification of Outpatient Lumbar Spine MRI*, Commercial, last UMWG
  approval 12/11/25. Source PDF: `policies/mri_lumbar/MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf`.
  The live agent only reads the reviewed JSON encoding in `policies/`, never the PDF.
- **Gates (apply before the criteria):** member age >= 13; MRI ordered by an **M.D. or D.O.** who is managing
  the patient (a chiropractor cannot order it).
- **Criteria:** low back pain complicated by ANY ONE of criteria 1-10.
  1. Persistent LBP and/or radicular pain > 6 weeks, AND in the last 6 months symptoms failed to improve
     despite 6 weeks of conservative treatment including ALL of:
     (a) PT or chiropractic-directed care, >= 3 visits and/or a discharge summary;
     (b) evaluation by PCP, rheumatology, ortho, pain management, neurology, or neurosurgery;
     (c) trial of analgesics/other meds **with documented response**;
     (d) interference with ADLs and/or activity modification.
  2. Objective neuro deficit: bladder symptoms, fecal incontinence, spasticity, severe/persistent/progressive
     sensory loss, objective muscle weakness **<= 3** (confirmed against the PDF), asymmetric reflexes, clonus,
     pathologic reflexes, gait abnormality, cauda equina, saddle anesthesia. **Antalgic gait (limping from
     pain) is not a C2 gait abnormality** (ADR 0007); specs encode it as `antalgic_gait`, which maps to no
     criterion, and `gait_abnormality` must name a neurological gait in `detail`. **Urinary symptoms with
     a documented non-neurological cause (e.g. a known UTI) do not count either** (ADR 0008): encode them
     as `urinary_symptoms_non_neurologic`, which maps to no criterion.
     For criterion 3, **weight loss with a documented cause (an intentional diet, an exercise program) is not
     "unexplained"** (ADR 0010): `weight_loss_explained` (detail required, must be in a note), no
     criterion; a >= 5% `body_weight` drop that day backs it instead of `unexplained_weight_loss`.
  3. Suspected malignancy + localized lumbar pain + (cancer history/diagnosis, unexplained weight loss, or
     positive bone scan/suspicious lesion).
  4. Immunosuppression, suspected inflammatory process, or demyelinating process (immunosuppressants, RA,
     lupus, MS, ALS, HIV/AIDS, ankylosing spondylitis).
  5. Significant lumbar trauma within the last 3 months (read as **90 days inclusive** before the request,
     ADR 0011: an interpretation; calendar months would vary 89-92 days with the request date).
  6. Suspected spinal infection + (fever, elevated ESR, recent spinal surgery, positive bone scan, IV drug use,
     other infection source, or recent invasive procedure).
  7. Prior lumbar surgery + (surgery 6-12 months ago with significant new symptoms, post-op complication
     interfering with ADLs, or hardware failure concern).
  8. Radiologic spondylolysis/spondylolisthesis + (pain >= 5/10 or neurogenic claudication).
  9. Radiologic spinal stenosis + progressive/debilitating neurogenic claudication with (pain worse with standing
     or extension, or wide-based gait/abnormal Romberg).
  10. Evaluation of spinal cyst/mass (e.g. syrinx), Schmorl's node follow-up, or Paget's disease.
- **Criterion 1(a) ambiguity, decided (ADR 0004):** the body says "at least 3 visits **and/or** a discharge
  summary"; the footnote requires >= 3 sessions in the past 6 months that **includes** one. We use the strict
  footnote reading via `require_discharge_summary` (default `true`). Specs record visits and discharge-summary
  presence separately so labels can be recomputed under either reading.
- **Criterion 1(a) named PT programs, decided (ADR 0006):** the COSPT Back and Neck / TMH Outpatient Rehab
  names are treated as **examples only** by default (`require_named_pt_facility`, default `false`), because the
  chiropractic alternative names no facility. Specs may record `rehab_courses[].facility`.
- **Conflicting documentation (ADR 0009):** `documentation.conflicts` records facts the notes disagree on
  (onset, a course's visit count, unquantified visits, a trial's response, a C2 finding's presence).
  Ground truth re-evaluates only that fact's own step per value; differing results make it
  `INSUFFICIENT_EVIDENCE`, and every conflict adds an `expected.flags` entry
  (`conflicting_evidence:...`) even when nothing changes. Not yet for C3-C10. **A conflict trap is fair
  only if a careful human could not resolve it from the rest of the chart** (ground truth 1.5): an onset
  value that postdates documented care (an evaluation, medication start or rehab visit) is resolvable,
  so it is dropped (flag kept), and the spec's own onset may never postdate care. mri-0007 (PT onset
  after the PT start) is therefore APPROVED with the flag; mri-0008 (FHIR 6 PT visits, every note 2;
  `sources: ["fhir", "notes"]`, `notes` = every note) is P7's unresolvable NEEDS_INFO starting spec.
- **Decision rule (ADR 0005):** gates first; a met criterion never overrides a failed gate. DC/NP/PA orderer ->
  `DENIED` / `administrative_orderer_not_eligible`; age < 13 -> `DENIED` / `administrative_age_not_eligible`.
  Then any criterion `MET` -> `APPROVED`; else any `INSUFFICIENT_EVIDENCE` -> `NEEDS_INFO`; else `DENIED` /
  `criteria_not_met`. **`DENIED` is the agent's recommendation ("criteria not met, route to physician
  reviewer"), not a final determination.**
- **Policy encoding:** `policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json` (`schemas/policy.schema.json`):
  gates (age, orderer, the back-pain frame), then C1-C10 as `all` / `any` trees of leaves over the
  policy's own evidence types, three-valued; `policies/mri_lumbar/pdf_crosswalk.md` maps every PDF
  requirement to its rule for sign-off.
  Each evidence type says how the engine finds it in the extractor's facts (fact types, `terms_any` /
  `terms_none` word lists, attribute filters): the extractor reports what the chart says, the policy
  decides what it means. ADR readings are parameters (0004, 0006), look-alikes that never count (0007,
  0008, 0010) or windows (0011); every rule has a `source_ref`, every open interpretation a
  `review_note`. `mcp_servers/payer_policy/integrity.py` checks cross-references; `scripts/validate_schemas.py`
  runs it on every policy. **`docs/design/policy-semantics.md` is normative for what each construct
  means at run time**; the policy engine `agent/criteria/engine.py` (`evaluate(...)`) implements it,
  `tests/test_policy_engine.py` checks each rule, `tests/test_engine_oracle.py` checks it against the
  answer key on the dev cases (local fixtures in the gitignored `data/engine_oracle/`, built with
  `scripts/build_engine_oracle.py`, dev only; the test skips without them, as in CI), and
  `tests/test_policy_terms.py` checks the word lists against real phrasing (add a row with every
  list change). Draft until reviewed against the PDF; bump `version` on every change; tune term lists
  on dev cases only.
- **Background conditions matter:** Synthea history can independently satisfy criteria 3, 4, 6, or 7 (cancer,
  RA, lupus, MS, HIV, immunosuppressants, spinal surgery). Base-patient selection must account for this or the
  ground truth is wrong.

## Synthetic data approach
Synthea has no lumbar workup or MRI pathway (it only records *Chronic low back pain* as a finding), so
Synthea patients are **realistic background records only**. All lumbar-specific FHIR resources and clinical notes are injected from
a **scenario spec**, so every test case has a known ground truth. The spec is the truth; gold labels are
computed from it, never hand-labeled.

Pipeline (see `docs/data-generation.md`): scenario spec -> select base patient -> fhir_builder (inject) ->
note_writer (LLM) -> noise_injector -> auto_check -> human spot-review (~25%) -> dev/test split.

### Scenario specs and ground truth
- **`docs/teammate-quickstart.md`** is the step-by-step path for a new author (setup, one spec from
  branch to merged PR, per-pack rules and a verified worked example each, troubleshooting). Its
  worked examples are checked specs: keep them passing schema, `scripts/check_build.py`, preview and
  tags when the schema or answer key changes.
- **`scripts/check_build.py`** dry-runs the builder on unassigned specs with a test-fixture patient
  (no pool needed), so notes_count, the 14-day order rule, exam findings without a visit and
  unverified drugs fail before a PR rather than at batch time.
- **`docs/spec-writing-guide.md` is the source of truth for writing specs** (workflow, the 8 rules, the 8
  packs with ID ranges and scenario lists, encoding rules). Start new specs with
  `python scripts/new_spec.py <source> <new_id>`, never by hand-copying (a copy keeps a locked patient).
- Every spec has required `tags` (`pathway:`, `outcome:`, `gate:`, `boundary:`, `trap:`, `source:`).
  `python scripts/coverage_report.py` counts them, lists required combinations with zero specs (from
  `data/scenarios/coverage_requirements.json`) and reports tags that disagree with the computed answer;
  tag errors must be zero. `scripts/validate_schemas.py` also validates every spec.
- Schema: `schemas/scenario_spec.schema.json` (v2). Specs live in `data/scenarios/mri-NNNN.json`.
- Specs describe chart facts (episode, evaluations, medication trials, rehab courses, findings); they never name
  criteria. `data/generators/ground_truth.py` maps facts to criteria and computes `expected`.
- **`ground_truth.py` must stay independent of the agent's policy engine** (`agent/`, `mcp_servers/`,
  `policies/` JSON): no imports either way. Otherwise evaluation is circular. A test enforces this.
- Never hand-edit `expected`. Regenerate: `python -m data.generators.ground_truth --write data/scenarios/*.json`.
  A test fails if a stored `expected` differs from the computed one.
- `mri_request_date`, `base_patient.patient_file` and `base_patient.age_at_request` are `null` until the
  selector assigns them; `ground_truth.py` refuses to label a spec without an assigned age.
  `ground_truth --preview` computes labels for an unassigned spec from `age_range` (refusing a range that
  crosses 13); previews are marked `preview` and never written. Authors run it before opening a PR.
  `order.diagnosis_codes` (optional) puts specific ICD-10-CM codes on the MRI order, e.g. the retired,
  non-billable M54.5 for the `retired_code` trap; every code must be in `verified_codes.json`, whose
  ICD-10-CM entries carry a `billable` flag checked against the CMS order file. The selector
  sets `mri_request_date` at or after the patient's `max_clinical_date` (from the index). Base resources are
  **never truncated**: the builder must fail with a clear error if any non-administrative base resource is
  dated after `mri_request_date`. `Claim`, `ExplanationOfBenefit` and `Provenance` are excluded from this check:
  EOB `billablePeriod.end` runs a year past the encounter and `Provenance.recorded` is the generation date.
- Findings take an optional `detail` from a per-finding vocabulary in the schema (e.g. `pathologic_reflexes`:
  babinski, chaddock, ...). It is clinical texture for the note writer only; `ground_truth.py` ignores it.
- **`documentation.mentions`** (family_history / resolved_history, with a `topic` from the
  note lexicon and free-text `detail`): conditions the notes name that are not the patient's
  current problem (a mother's breast cancer, cauda equina 2015 resolved). The note writer charts
  them with the history; auto_check allows the topic only in a clause with the cue (a relative;
  resolved / a year / hx of); `ground_truth.py` ignores them, so resolved_history takes only
  topics a past occurrence cannot satisfy (`note_facts.RESOLVED_HISTORY_TOPICS`: C2 deficits,
  antalgic, extension pain; schema and `validate_schemas.py` refuse cancer, spine surgery, C4
  conditions and the rest: encode those as findings). Doc style `misspelled_findings`
  has finding words misspelled and declared as typos; auto_check reads a quote through its
  declared typos and fails a finding with no quote whose typo is in the finding's own words. An imaging `impression` permits what
  it states (not negates) from the report date on. A non-billable `order.diagnosis_codes`
  entry (the retired M54.5) adds the flag `nonbillable_order_code:<code>` (ground truth 1.6;
  the decision is unchanged).
- If a spec allows a Synthea confounder (e.g. cancer history), it must also list the matching finding so the
  ground truth sees it.
- **Lupus, MS, spinal surgery and IV drug use do not exist usably in the pool**, so the builder injects them
  into clean patients. Synthea's "Dependent drug abuse" / "Opioid abuse" / "Misuses drugs" are only a proxy
  for IV drug use; specs built on those patients must still inject IV use and the suspected infection.

- **Known item for the note writer:** base Synthea encounters often fall inside a case's episode window
  (e.g. mri-0002's general exam 17 days after onset; mri-0001's ED visit on 2026-01-18, which was a
  wellness-type screening, not an injury). Their existing notes won't mention back pain. That is realistic (patients often don't
  raise new back pain at an unrelated visit), so leave those notes as they are; the injected notes should
  not contradict them.

### Base-patient index and curation
- `data/generators/build_patient_index.py` -> `data/synthea/index/patients.jsonl` (one row per bundle) and
  `support_bundles.jsonl` (hospital/practitioner bundles). Rebuild only when the pool changes (~4 min).
- `data/generators/curate_patients.py` + `data/generators/config/confounders.yaml` ->
  `data/synthea/index/curated.txt` (TSV: category, file, age, gender, size, max_clinical_date, flags).
  Clean = alive, 18-70, >= 5 encounters, one in the last 2 years, no confounder group. Curated confounder
  patients match exactly one category. `flags` (e.g. `seizure_or_concussion_history`) never exclude; the
  selector can use them to avoid patients for specific cases.
- `data/synthea/pool/` (gitignored) holds the curated bundles the builder reads from.
- `data/generators/select_base_patients.py` assigns `patient_file` + `mri_request_date` to every spec:
  - Patient split: `sha256(filename) % 100 < 20` -> dev, else test (recorded in `data/synthea/index/splits.tsv`).
    A patient is never in both splits, and a spec only draws from its own split.
  - Match on sex and confounder category (clean unless `allowed_confounders`); dev specs avoid flagged patients;
    no patient serves two specs.
  - Authors set `base_patient.age_range` (`{"min", "max"}`, inclusive; `min == max` for an exact age, e.g.
    gate-boundary cases). `mri_request_date` falls in `[max_clinical_date, max_clinical_date + 30 d]` with
    the patient's age on that date inside the range; the selector writes that age to `age_at_request`
    (null until assigned), which `ground_truth.py` uses for the age gate. No fit -> the spec is reported
    and left unassigned; never relax the rule.
  - **Assignments are locked.** A spec with `patient_file` set keeps its patient and date; the selector
    re-checks it and reports problems but never changes it. Re-pick deliberately with
    `--reassign CASE_ID ...`. Locked patients are never given to another spec: the selector always
    loads every spec in `data/scenarios/` (even when given one path) and reports two locked specs that
    share a patient.
  - New picks are deterministic per `--seed`, spec `seed` and `case_id`. Rerun `ground_truth --write`
    after selecting.

### FHIR builder
- `data/generators/fhir_builder.py [CASE_ID ...] [--summary]` reads each assigned spec's base bundle from
  `data/synthea/pool/` and writes `data/synthea/built/<case_id>.json` (gitignored). See its docstring
  for the injected resources. Nothing is loaded into HAPI by the builder.
- Practitioners, PractitionerRoles and Organizations are conditional creates (`ifNoneExist` on a
  `urn:pa-agent:*` identifier). The orderer does their own specialty's evaluation and, for a chiropractor
  orderer, the chiropractic care. PT visits: 97162 on the first visit, then 97110; chiropractic: 98940.
- **Standard codes come only from `data/generators/config/verified_codes.json`**, each verified online
  (RxNav for RxNorm; tx.fhir.org / terminology.hl7.org for SNOMED, LOINC, ICD-10-CM, CPT and HL7 codes).
  Never type a code from memory: add new ones to the table only after checking them, and re-check the
  whole table with `python -m data.generators.verify_codes`. A medication with no verified code fails the
  build. Where no standard code exists (DC/PT credentials, clinical findings) use a `urn:pa-agent:*`
  local system.
- Every built bundle is validated offline before it is written: unique fullUrls, a request block on
  every entry, every reference resolving in the bundle (including `#contained`) or a conditional
  reference, injected resources tagged with their case_id and dated on or before `mri_request_date`.
- The MRI ServiceRequest is authored at, and linked to, the orderer's latest in-person visit;
  `mri_request_date` stays the PA submission date.
- Every pain score belongs to an encounter: a score on a day with no visit gets a short PCP telephone
  follow-up encounter that day (spec dates are never moved). A FHIR-recorded exam finding needs an
  in-person visit (evaluation, rehab or ED) that day, or the build fails. A medication trial that starts
  before any evaluation is patient-reported (`reportedBoolean`, requester = patient).
- **Exam Observations never show the spec's finding names** (the answer key's categories, e.g.
  "pain worse standing or extension"): `chart_data.EXAM_RECORD` gives clinical wording per finding
  and detail ("Babinski sign positive (extensor plantar response)") with a verified SNOMED code
  where one fits, else text only. `fhir_builder.validate` fails any bundle whose display / text
  carries a multi-word finding name (`chart_data.finding_name_leaks`; an exact SNOMED display such
  as "Antalgic gait" is allowed). Urinary symptoms are recorded the same whether or not their cause
  is neurological; the cause is other chart evidence (ADR 0008).
- **chart_data** (`data/generators/chart_data.py`; guide section 5b): labs, vitals, imaging, history,
  procedures, injuries and background_meds become real FHIR evidence (lab/vital Observations,
  ImagingStudy + DiagnosticReport, problem-list Conditions, surgical/ED Encounters with Procedures or
  Conditions, immunosuppressant MedicationRequests: ongoing, or `completed` with an end date, which the
  note writer briefs as a past course), with radiology-report, operative/procedure
  and ED note slots. **Link rule, both ways:** every chart-class finding documented in FHIR needs a
  chart_data item showing it (same day; inside the span for history and background meds), and every item
  that shows a finding needs that finding with `"fhir"`; notes-only findings (suspicions, claudication,
  post-op symptoms) can never be in FHIR. `link_problems` is pure, so `scripts/validate_schemas.py` runs
  it on every spec; the builder also refuses chart dates before birth and weight series without a base
  baseline weight. `ground_truth.py` ignores chart_data. `history.from_base` (cancer, RA, HIV,
  immunosuppressant) points at the base patient's own Synthea Condition instead (confounders.yaml
  patterns; needs the category in `allowed_confounders`; the build fails if none matches, and the
  selector only picks patients with a matching Condition).
- **No real-history cancer cases in v1:** the curated cancer patients are almost all Medicare / Dual
  Eligible and fail the payer rule, so C3 specs inject cancer history; `from_base` is used for RA and
  immunosuppressant (transplant) cases. Exemplars mri-0101..0108 (one approval per C3-C10, dev) are the
  templates for packs P4-P6.
- Note slots: `documentation.notes_count` (3-15) DocumentReferences, each with a planned type (verified LOINC),
  date, author and encounter, chosen in priority order: orderer's visit, rehab discharge summaries (only
  if `discharge_summary: true`), rehab initial evaluations, evaluation visits, telephone follow-ups,
  rehab progress notes spread across the course, then ED triage/nursing and outpatient nursing notes.
  The build fails if the spec's visits cannot supply `notes_count` notes.
- **HAPI loader: `scripts/load_hapi.py`** (`make seed`). Refuses any bundle that still has empty
  DocumentReferences (`fhir_builder.empty_note_slots`; the note writer fills them first), loads run
  1792640124438's hospital and practitioner bundles from `data/synthea/pool/` first, then one
  transaction per built case. Re-runnable without duplicates: plain POSTs are sent as `PUT
  <Type>/<id>` (every entry already has a stable id); `ifNoneExist` conditional creates are kept.
  Verifies each case by querying HAPI back (every resource by id, each conditional create matching
  exactly one resource, the case-tagged injected counts, note texts) and the support bundles (no
  duplicates). HAPI is pinned by digest in `docker-compose.yml` (8.12.0); its data lives in the
  container, so `docker compose down` empties it. `data-v1` (16 cases with notes) was verified 16/16.
- **Payers (`data/generators/payers.py`):** the injected Capital Health Plan coverage runs from Jan 1 of
  the year before `mri_request_date` to the request date. The selector only accepts patients whose base
  Claims/EOBs in that window all name one private insurer (allowlist: Aetna, Anthem, Blue Cross Blue
  Shield, Cigna Health, Humana, UnitedHealthcare; never Medicare, Medicaid, Dual Eligible or
  NO_INSURANCE). The builder relabels the payer on those base Claims/EOBs to Capital Health Plan, in the
  payer fields only, tagged `urn:pa-agent:tag|payer-relabelled`. The selector reads
  `data/synthea/index/payers.jsonl` (gitignored); rebuild it with `python -m data.generators.payers`.
- **Practitioners come from `data/generators/config/practitioner_roster.json`:** fixed fictional people,
  each with one credential and one specialty, reused across cases (identifier = roster id, so HAPI
  dedupes them). Never give a name a second credential or specialty; add a new person instead.
- **The MRI-ordering visit must be at most 14 days before `mri_request_date`** (`ORDER_MAX_DAYS`), or the
  build fails. Reassigning the request date cannot fix a violation (all dates are offsets from it); the
  spec's visits must change.
- When writing more specs, include findings recorded in FHIR (`documented_in: ["fhir", ...]`) as well as
  notes-only ones (the exemplars mri-0101..0108 do both).

### LLM client, note writer and auto-check
- **Every LLM step uses `agent/llm/client.py`** (`LLMClient.for_step("<step>")`): provider and model per
  step from `.env` (`NOTE_WRITER_PROVIDER` / `NOTE_WRITER_MODEL`, likewise `EXTRACTOR_`, `DRAFTER_`,
  `VERIFIER_`); providers `gemini` (GEMINI_API_KEY), `ollama` (OLLAMA_HOST, local), `anthropic`
  (ANTHROPIC_API_KEY) and `nvidia` (NVIDIA_API_KEY; OpenAI-compatible integrate.api.nvidia.com,
  structured output via `response_format` json_schema, not NIM's `nvext.guided_json`, which the hosted
  API rejects; `/v1/models` lists the whole catalogue, not what the key can call, so probe a model
  first; an HTTP 402 means credits are exhausted), plain HTTPS with the standard library. Structured JSON output only, retry with
  backoff on 429 / 5xx (a 429 for an exhausted daily quota stops at once; a 503 / 529 overload
  waits 30 s doubling to 300 s), provider / model / tokens
  recorded per call. Keys are only sent in headers, never printed or logged. **Tests use
  `FakeProvider`; `tests/conftest.py` blocks the client's HTTP function in every test.**
- Note writer default: **`gemini-3.8-flash`** (free tier; Google publishes free-tier limits only in AI
  Studio, and developers report about 20 requests/day for it, so a full dataset needs several days or
  a paid tier; `gemini-3.5-flash-lite` has a much larger free quota but writes weaker notes).
- `data/generators/note_facts.py` derives, per note slot, the facts known on its date (MUST / MAY), the
  criterion-topic lexicon (`TOPICS`) and which topics a spec permits. `note_writer.py` prompts with it;
  `auto_check.py` checks against it, so the two cannot drift apart.
- `python -m data.generators.note_writer <case_id>` fills a built bundle's slots: each draft must pass
  `auto_check.check_note` (else it is sent back with the problems, up to `--max-attempts`, and rejected
  drafts go to the gitignored `data/notes/.rejected/`). Accepted notes are saved and **committed** as
  `data/notes/<case_id>/note-N.txt` + `note-N.evidence.json` (slot, patient context, facts, evidence
  `{fact, quote, start, end}`, provider / model / prompt version / prompt hash / usage). **Notes are not
  reproducible: an existing note is never regenerated without `--force`;** rerunning without it only
  re-embeds the saved text (needed after every rebuild, which empties the slots).
- **Writing notes in a Claude Code session (no API quota):** `note_writer <case> --force --drafts-dir DIR
  [--print-prompts]` reads `DIR/<case>/note-N.json` (`{note_text, evidence, typos}`; attempt k is
  `note-N.<k>.json`) instead of calling the API. A missing draft writes the exact prompt the API would
  get to `note-N[.k].prompt.txt` and exits 3; write the draft from that prompt and rerun (drafts are
  files, so earlier slots are re-checked at no cost). Everything else is shared: auto-check, retry
  feedback, saving, provenance (provider `claude-code-session`, `--session-model`), embedding. Keep
  drafts out of the repo (scratchpad); only the accepted notes are committed. mri-0001..0008 and
  mri-0101..0108 were written this way (prompt `note-writer-5`, except mri-0001 notes 0-2 and 4:
  `note-writer-4`; prompt `note-writer-6` adds that a finding's category name, e.g. "suspected
  malignancy", is never charted verbatim, only the clinician's phrasing; auto_check fails a
  note from prompt 6 on that has one of `note_facts.CATEGORY_NAMES`, the prompt's own list;
  existing notes keep their version and are not checked for it). A
  review fix to some notes: `--force --slots N ...` rewrites only those slots and keeps the rest.
- `python -m data.generators.auto_check <case_id>`: the note names its author; evidence quotes verbatim and stating their fact;
  numbers, doses, drugs, dates, durations and visit counts match the spec; no forbidden or FHIR-only
  content; no note negates a spec finding; discharge summaries and conflicts as specified; no pasted
  briefing wording ("(91 days)", "on it since", "ADLs:", "->", lists of every visit date, CPT /
  billing lines); declared typos real and never in a drug name or number; no texture that changes a
  treatment response or the symptom course (`response_drift`: "sleeping better" on a drug that gave
  no relief, "a bit better since PT", improving pain when the course is unchanged; each improvement
  word is attributed to the nearest treatment named before it). Warnings: a note over 800
  characters with no typos, and (without copy_forward) a long sentence repeated from an earlier note.
  `tests/test_note_writer.py` runs it on every committed case in `data/notes/`.
- The 16 starting cases were written one case at a time with review in between (mri-0001, then
  mri-0002..0007, then mri-0101..0108 and mri-0008). **Notes for new (sprint) cases are written in
  batches by pack**, after the batch run on `main`. **The repo owner reviews dev-case notes.**
  **Test-split notes are spot-checked by a teammate who is not on the LLM pipeline, so never show
  the repo owner the full text of a test-split note** (not in replies, summaries, diffs or review
  files): report test cases only by case ID, slot, auto-check result and problem types.
- A `rehab_visit_count` conflict with source `notes` puts the other count in every note; a note then
  never numbers a visit past its own count ("visit #6" of "2 visits"), and auto_check allows only that
  count (plus the rehab plan of care).
- **Onset conflicts later than the start of care** (resolvable, ADR 0009; mri-0007: the PT value, 28 days, postdates the PT
  start) can only be a charting error, so the note writer is briefed to put that value in the note's
  templated onset-date field with no narrated duration and no comment; it never reaches a note dated
  before it (the PT initial evaluation then states no onset).

#### Evidence extractor (`agent/extraction/`, design: `docs/design/extractor.md`)
- Reads one FHIR bundle only (stand-in for the EHR MCP), strips `urn:pa-agent:*` tags and
  identifiers, shows the model opaque note ids; **never reads `data/scenarios/` or `data/notes/`**
  (an AST test enforces it). Structured resources become facts in code; notes inside the evidence
  window get one LLM call each; quotes are located by code and span-checked
  (`agent/verification/deterministic/spans.py`), never fuzzy-matched. Output:
  `schemas/extraction_result.schema.json` (facts; found / not_found / incomplete coverage per
  required kind; `documents` with `text_sha256`). **Every model value is checked by code
  against its quote** (`agent/extraction/values.py`; unsupported fields go to `value_dropped`).
  The window runs from 365 days before the order to `as_of` (the PA submission date, else the
  latest clinical date). Facts cite real `Type/id`; `historical` = finished or past as of the
  note, placed by `date`, `quote_dates` or `date_of_note` (design doc s10, v0.2). v0.3: notes with
  neither back-pain nor criterion 2-10 wording (cancer, HIV, immunosuppressants, fever, weight
  loss, neuro deficits, surgery, ...; 0.3.1) are not sent to the model (`run.notes_filtered`), so
  `not_found` stays sound for history and red flags; every call goes through the de-id gateway; a
  PT / chiro initial evaluation yields one `rehab_visit` unless the model already gave one from
  that note; PMH-line history is marked `section: pmh` (scored as background, not made up).
  Held-out numbers for v0.3 are final (nothing is tuned toward them).
- Evaluation: `python -m eval.extraction.run <dev cases> [--dry-run] [--max-calls N]`, **dev cases
  only** (`eval/extraction/cases.py` refuses test-split cases), responses cached in the gitignored
  `eval/runs/cache/`; `report.json` is saved after every case and `progress.json` after every
  real call. Iterate on mri-0001 and mri-0104; all 16 dev cases only for a milestone. Prompt
  fixes are general rules, never wording from dev notes (a test checks the prompt quotes no
  examples). Real output for P3 / P6 to build against: `tests/fixtures/extraction/` (dev only).

## Synthea pool facts
- Location: `data/synthea/raw_synthea/fhir/` (~5,900 patient bundles, ~24 GB) plus
  `hospitalInformation*.json` and `practitionerInformation*.json`. Regeneration settings and the exact command
  are in `data/synthea/README.md`.
- Two runs (seeds `1792638146059`, 120 patients; `1792640124438`, 5,000 patients), Massachusetts,
  referenceTime/endTime **2026-10-22**, 10 years of history, all modules, Synthea build `bd8a52b`.
- **Use only the 5,000-patient run (`1792640124438`).** 146 practitioner NPIs name different people in the two
  runs, so loading both would mis-resolve references. Curate only patients consistent with that run and load
  only `hospitalInformation1792640124438.json` and `practitionerInformation1792640124438.json` into HAPI.
- Synthea does generate *Chronic low back pain* (SNOMED 278860009, 1,055 patients); those patients are
  excluded from the clean pool because their existing back pain would conflict with injected onset dates.
- Patient bundles are **transaction** bundles. Hospital/practitioner bundles are **batch** bundles and must be
  loaded into HAPI first, because patient resources use conditional references
  (`Practitioner?identifier=http://hl7.org/fhir/sid/us-npi|...`, `Location?identifier=...`).
- Synthea Practitioners carry no qualification (MD/DO/DC/PT). Ordering/treating practitioners needed for the
  policy gates must be injected with explicit qualifications.
- Bundles are large (avg ~4 MB). Don't load the whole pool into memory; build an index once and select from it.
- Never commit `raw_synthea/`, the Synthea jar, `data/synthea/pool/`, `data/synthea/built/`, the
  index `*.jsonl` files or `data/releases/` (all gitignored).
- **Sharing the data:** `scripts/package_release.py <name>` zips the curated pool, index files and built
  bundles into `data/releases/<name>.zip` with a manifest (git commit, per-file SHA-256, spec decisions,
  built-bundle validation and empty note slots) and a `.sha256` file; teammates restore it with
  `scripts/unpack_release.py <zip>`, which verifies every file and refuses unlisted or out-of-tree paths.
  A local file that differs from the release only in line endings is kept as it is, never a clash: the
  committed index files are tracked text, so a release packaged on Windows has them with CRLF and a
  macOS / Linux checkout with LF.
  A full release is about 100 MB.

## Submission MCP and mock payer
- **Nothing reaches a payer without a nurse's approval of the exact letter being sent.**
  `mcp_servers/submission/service.py` refuses a request unless `approval.nurse_approved` is `true`,
  names the nurse, and `approval.letter_sha256` is the SHA-256 of `letter.text`; a letter edited after
  approval must be reviewed again. The approval block is written by the nurse review step only, never
  by an LLM step. The gate is in the service, so the MCP tools (`server.py`: `submit_prior_auth`,
  `get_submission_status`) and the nurse API go through the same check. A refusal is a normal result
  (`submitted: false`, `refused`, `problems`), never an exception.
- **The request's approval block is only a claim; the review record decides.** A caller (the agent
  included) can write `nurse_approved: true` and hash its own letter, so `SubmissionService` cannot
  be built without `approvals`, a lookup of the nurse review step's record for a case
  (`{approved_by, approved_at, letter_sha256}` or None). It submits only if that record exists, is
  for this letter and equals the request's block. The nurse API passes its store; the MCP server
  asks the nurse API (`approvals.py`, `NURSE_API_URL`); an unreadable record is a refusal.
- `case_id` is `mri-NNNN` and a `submission_id` must be a plain id before it goes into a payer URL;
  patterns are applied with `fullmatch` (`$` allows a trailing newline).
- Contract: `schemas/submission_request.schema.json` (checked in code by
  `pas_bundle.request_problems`; a test keeps the two in agreement). `pas_bundle.build_request_bundle`
  is pure and deterministic (uuid5 of case id + key; `Bundle.identifier` carries the letter hash), so
  a retried submission is recognised by the payer.
- **Da Vinci PAS shape** (identifiers checked against hl7.org/fhir/us/davinci-pas v2.2.1, never typed
  from memory): request = `collection` Bundle, Claim first, `Claim.use` preauthorization; response =
  Bundle with the ClaimResponse first. **The decision is each item's review action** (X12 306: `A1`
  certified in total, `A3` not certified, `A4` pended), not `ClaimResponse.outcome`, which is only
  `complete` / `partial` (pended) / `error`; PAS does not use `queued`.
- `mock_payer/` (FastAPI, `uvicorn mock_payer.app:app --port 8090`): `POST /Claim/$submit`,
  `GET /ClaimResponse/{id}`. Its rules are administrative only and it must never read the criteria,
  the specs or the answer key (a test checks): malformed -> HTTP 400; no covered CPT or a non-billable
  diagnosis code (the retired M54.5) -> `error`; no supporting document -> `A3`; otherwise `A4`, then
  `A1` after `MOCK_PAYER_PEND_READS` status reads. `X-Mock-Payer-Outcome` forces an outcome (tests and
  demos only). State is in memory.
- Audit events (`SubmissionService(audit=...)`) carry ids, the approver, hashes and outcomes, never
  note text or the letter.
- Service packages (`fastapi`, `uvicorn`, `httpx`, `mcp>=2,<3`: `MCPServer`, not the 1.x `FastMCP`) are
  the `services` extra in `pyproject.toml` and are installed in CI. Their tests
  `pytest.importorskip` them, so a spec author's plain install still passes.

## Nurse review API
- `api/` (FastAPI, `uvicorn api.app:app --port 8000`; rules in `api/review.py`, pure). The
  orchestrator delivers a **review packet** (`schemas/review_packet.schema.json`: order,
  recommendation, letter with `[F#]` tags, facts, source documents with `text_sha256`, the
  extractor's coverage records as `evidence_coverage`) with `PUT /cases/{id}/packet`;
  the nurse decides with `POST /cases/{id}/review` (`approve`, `return`, `request_info`, `escalate`);
  `POST /cases/{id}/submit` sends an approved case through `SubmissionService`, whose approval
  lookup is this API's review record (`GET /cases/{id}/approval` for the MCP server).
- **The API re-runs the span check itself** (`review.integrity`, on delivery and on approval, with
  `agent/verification/deterministic/spans.verify_span`): a letter that cites a missing fact or a
  quote that is not the exact cited span makes the case `blocked`, whatever upstream verifiers said.
  Uncited unverified facts are warnings. A **resource fact** (`source.kind: "resource"`, FHIR-only
  evidence such as a lab) has no span: its quote must equal `agent/extraction/structured.render` of
  its value. The record itself is not in the packet (open point in the design note).
- **A review names the packet `revision` it is about.** Every delivered packet raises the revision;
  a decision on an older one is a 409 `stale_revision`, so a nurse cannot approve a letter she
  never saw. Delivery and review run one at a time (a lock in `create_app`).
- **Citation tags are one fact per tag** (`[F2]`, `[F2][F3]`), as the drafter writes them. Any other
  bracket that names a fact (`[F2, F3]`, `[ F2 ]`, `[f2]`, an unclosed `[F2`) is a malformed
  citation and blocks the letter. `tests/fixtures/citation_tags.json` is the shared case list for
  `review.read_tags` and the UI's `ui/lib/letter.ts`; change both parsers and that file together.
- The packet check type-checks every field a later step reads (a malformed packet is a 422 with the
  reason, never a 500; a test puts a wrong-typed value in every place) and offsets must satisfy
  `0 <= char_start < char_end <= len(text)`.
- Every decision names a reviewer; everything but a plain approval needs a comment, and so does
  approving a packet the agent did not recommend for approval. The approval stores the SHA-256 of
  the letter as approved (the nurse may edit it), which is what the Submission gate checks.
- **The API never reads a scenario spec or the answer key** (a test checks). Demo data comes from
  `scripts/load_demo_cases.py`, which builds `produced_by: demo_fixture` packets from **dev** cases
  only (notes -> documents, gold evidence maps -> facts, computed labels -> recommendation) and PUTs
  them to a running API; it refuses test-split cases. Demo packets are not agent output.
- Cases are in memory (`api/store.py`, four methods; Postgres later); the audit trail is append-only
  and holds no clinical text (`API_AUDIT_LOG` also writes it as JSON lines). No authentication yet.
  Open contract questions for the orchestrator, drafter and verifier: `docs/design/api-ui-submission.md`.

## Nurse review UI
- `ui/` (Next.js 16 App Router, TypeScript, plain CSS; only `next`, `react`, `react-dom`):
  `npm run dev` on port 3000, talking to the nurse API at `NEXT_PUBLIC_API_URL` (default
  `http://localhost:8000`). Queue at `/`, review at `/cases/[id]`.
- **`ui/DESIGN_SYSTEM.md` is the source of truth for how it looks and behaves**: read it before
  adding a screen or component. Tokens are in `ui/app/globals.css`; never write a colour, size or
  spacing value inline. Direction: paper and ink, IBM Plex (Sans for the interface, Serif for the
  letter, Mono for source notes and ids), one accent, status as a word with a colour square, and
  highlighter yellow used only for the quote behind the selected citation. No icon set, no pills,
  no gradients.
- The source note is rendered from the exact document text and cut by fact spans
  (`ui/lib/marks.ts`), so offsets must index the same string everywhere (no whitespace
  normalisation). Pure logic lives in `ui/lib/` with `node --test` tests (`npm test`; Node 24 runs
  TypeScript directly, so there is no test framework). CI runs typecheck, tests and build.
- The review screen sends the packet `revision` with every decision; on `stale_revision` it reloads
  the case, clears the checked count and says so in the decision bar. A resource fact has no note:
  its citation opens a "structured record" block instead. A malformed tag (`[F2, F3]`) is shown as
  typed, never as a chip (`ui/lib/letter.ts`, tested against `tests/fixtures/citation_tags.json`).
- Check UI changes in a real browser at 1440, 768 and 375 px before calling them done.

## Conventions
- **Diagnosis coding for low back pain:** ICD-10-CM **M54.50** (Low back pain, unspecified) plus SNOMED CT
  **279039007** (Low back pain). Never use **M54.5**; it was retired 2021-10-01. Use the ICD-10 system
  `http://hl7.org/fhir/sid/icd-10-cm` and SNOMED system `http://snomed.info/sct`.
- **Injected FHIR entries** go into Synthea transaction bundles, so every injected entry must have:
  - `fullUrl` set to a real `urn:uuid:<uuid4>` (and `resource.id` matching the uuid);
  - a `request` block (`{"method": "POST", "url": "<ResourceType>"}`);
  - internal references (`subject`, `encounter`, etc.) pointing at the `urn:uuid:` fullUrls in the same bundle.
  UUIDs must be deterministic per case (e.g. uuid5 from case_id + local key) so rebuilds are reproducible.
- **Dates:** each scenario spec has one fixed `mri_request_date`. Every other date in the scenario is an integer
  `*days_before_request` offset (0 = request day), converted to absolute dates by code. No free-floating
  absolute dates inside a scenario.
- **`expected_decision`** is one of `APPROVED`, `DENIED`, `NEEDS_INFO`.
- Criterion results use `MET`, `NOT_MET`, `INSUFFICIENT_EVIDENCE`.
- Schema changes require updating `schemas/examples/` and docs (see `CONTRIBUTING.md`).
- Python >= 3.11, ruff line length 100.

## Git workflow
- **Until the spec sprint starts, the repo owner (and Claude on their behalf) commits and pushes
  directly to `main`.** No branches or PRs unless the user asks.
- **From the sprint:** teammates **never push to `main`** (no branch protection on GitHub; a team
  rule): they write specs on their own branches (e.g. `specs/p2-boundaries`) and open PRs with
  **unassigned** specs (checked with `ground_truth --preview` and `scripts/check_build.py`), a
  **required self-check against the policy PDF** (one line per spec in the PR), and **one approval
  from the author's review partner** (P1-P2, P3-P4, P5-P6, P7-P8) plus green tests before merging.
  P3 remains the contact for policy questions. After merge, the repo owner runs the batch
  (`python scripts/run_batch.py`: selector, final labels, build, re-embedding any saved notes into
  the rebuilt bundles without a model call, coverage) and commits the results to
  `main` (the only direct commits). See `CONTRIBUTING.md`, `docs/teammate-quickstart.md` and
  `docs/spec-writing-guide.md`.
- Before every push, run `bash scripts/ci_check.sh`: ruff, schema validation and pytest in a fresh
  clone **without** the gitignored local data, as CI runs them. A test that only passes because the
  Synthea index or pool exists locally must be skipped when the data is absent.
- If a push is rejected, stop and tell the user; never force-push.
- Data releases: `python scripts/package_release.py data-vN`, then tag `data-vN` on `main` (see
  `docs/spec-writing-guide.md`).
- Commits and PRs carry no AI attribution (no `Co-Authored-By` trailer, no "Generated with" line);
  commits are authored by the repo owner's git identity.
- Never commit the Synthea pool, raw output, jar, built bundles or index `*.jsonl` files (all gitignored).
  `.gitignore` only stops untracked files, so check `git status` before every commit.

## Commands
```bash
make up        # postgres, hapi-fhir (http://localhost:8080/fhir); the demo: docker compose --profile demo up --build
make seed      # python scripts/load_hapi.py: load the unpacked release into HAPI and verify it
make schemas   # validate schemas/*.schema.json against schemas/examples/
make test      # pytest -q
make lint      # ruff check .  (ruff pinned to 0.17.2 in pyproject.toml [dev] and CI; keep them in sync)
make migrate   # python scripts/migrate.py: apply db/migrations/*.sql (plain SQL, recorded in schema_migrations)
make icd10cm   # python scripts/load_icd10cm.py: download + checksum-verify + load icd10cm_codes
```
`make` is not installed on the main dev machine: run the underlying commands directly. `.env` (from
`.env.example`, gitignored) holds the Postgres credentials; scripts read it via `scripts/db.py`.

## Reference data
- **ICD-10-CM** (`icd10cm_codes`: code, code_dotted, billable, short_desc, long_desc): loaded from the CMS
  "Code Descriptions in Tabular Order" ZIP by `scripts/load_icd10cm.py` (`--release fy2026` by default;
  `fy2026-april` and `fy2027` are also known). The raw ZIP is cached in `data/reference/icd10cm/raw/`
  (gitignored); its SHA-256 is committed in `data/reference/icd10cm/checksums.json`, and a download that
  doesn't match fails unless `--accept-new-checksum`. Headers are rows with `billable = false` (e.g.
  M54.5). No embeddings / pgvector yet.

## Repo map
`schemas/` JSON contracts (fact, policy, scenario_spec) · `agent/` pipeline (extraction, criteria, drafting,
verification, routing, orchestrator, deid) · `mcp_servers/` EHR, Coding, Payer Policy, Submission ·
`policies/` reviewed criteria JSON + source PDFs · `data/` Synthea pool, scenarios, generators, notes, gold
dev/test · `mock_payer/` · `api/` · `ui/` · `eval/` · `infra/` · `docs/`.
