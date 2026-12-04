# Extractor output fixtures (dev cases only)

Real output of the evidence extractor (`agent/extraction/`) for four **dev** cases, so the policy
engine (P3) and the drafter (P6) can build against what the extractor actually returns, without
an API key or a HAPI server.

| File | Case | Why this one |
|---|---|---|
| `mri-0001.json` | C1 approval | conservative-treatment history in 11 notes (meds, PT, evaluations, ADLs) |
| `mri-0003.json` | C1 NEEDS_INFO | PT course without a discharge summary (ADR 0004) |
| `mri-0104.json` | C6 approval | FHIR-documented evidence (ESR lab, temperature) next to note facts |
| `mri-0107.json` | C9 approval | imaging finding, neurogenic claudication and exam findings |

- **Source:** the 16-case milestone run of 2026-11-24 (prompt `extractor-5`), rescored by
  extractor 0.2 on 2026-12-02 from the cached replies; model
  `minimaxai/minimax-m3.1-flash` (see `run` in each file and `docs/design/extractor.md` s10).
- **Contract:** `schemas/extraction_result.schema.json`. `tests/test_extraction.py` validates
  every file here and refuses any case that is not in the dev split.
- **Facts:** `F#` ids are stable within one file only. `source.kind` is `resource` (built from a
  FHIR resource in code; `resource_id` is the real `Type/id`) or `note` (an LLM-extracted quote;
  `doc_id` plus `char_start` / `char_end` index the decoded note text, and code has already
  checked that the quote is exactly that span). `value.temporality` can be `current`,
  `historical` or `planned`; a planned fact (a referral, an intention) is never completed
  treatment.
- **Coverage:** one entry per required kind, `found` (with `fact_ids`), `not_found` (with the
  notes and resources `searched`), so "not documented" is an explicit answer, or `incomplete`
  (some in-window note was not read: treat as INSUFFICIENT_EVIDENCE, never NOT_MET).
- **Values:** every value field on a note fact was checked by code against its quote; fields
  that failed are listed in `value_dropped`, not kept. `quote_dates` are dates code read from
  the quote. `documents` lists every note (author, specialty, `text_sha256`, `read`).
- **The order fact** (`type: order`, from the MRI ServiceRequest) carries `diagnosis_codes`
  (ICD-10-CM only), `diagnosis_snomed`, `reason_codes` (codes written on the order itself),
  `cpt`, the orderer's `credential`, `specialty`, `practitioner` and `practitioner_id`.
- **Ids point at the built bundles** (`data/synthea/built/<case>.json`, from a data release).
  The note texts are also committed in `data/notes/<case>/`.
- These are model output, not gold: they contain the extractor's own mistakes. Don't hand-edit
  them; regenerate from a new milestone run when the prompt or the schema changes.
