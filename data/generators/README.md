# data/generators

- `ground_truth.py`: computes each scenario spec's `expected` block (gates, C1-C10, decision). It is the answer
  key and must stay independent of the agent's policy engine (see its docstring and ADR 0005).
- `build_patient_index.py`: streams the Synthea pool into `data/synthea/index/patients.jsonl` and
  `support_bundles.jsonl`.
- `curate_patients.py` + `config/confounders.yaml`: proposes the base-patient subset in
  `data/synthea/index/curated.txt` and lists every confounder code it matched in `confounder_matches.txt`.
- `select_base_patients.py`: splits the curated pool into dev/test (`data/synthea/index/splits.tsv`) and assigns
  each spec an exact-age base patient and `mri_request_date`.
- `fhir_builder.py`: injects each assigned spec's lumbar resources into its base bundle and writes
  `data/synthea/built/<case_id>.json`, validated offline. Codes come from `config/verified_codes.json`.
- `verify_codes.py`: re-checks every code in `config/verified_codes.json` against RxNav / tx.fhir.org /
  terminology.hl7.org (needs network; manual, not CI).
- `note_facts.py`: what each note slot may, must and must not say (facts by date, the criterion-topic lexicon),
  shared by the note writer and the auto-check.
- `note_writer.py`: writes each built case's notes with the LLM client (`agent/llm/client.py`, step
  NOTE_WRITER), saves them with their evidence maps to `data/notes/<case_id>/` and embeds them in the built
  bundle. Never regenerates a saved note without `--force`.
- `auto_check.py`: checks saved notes against the spec (evidence verbatim, numbers / dates / drugs, forbidden
  and FHIR-only content, negated findings, discharge summaries, conflicts, response drift).
- Planned: HAPI loading. (The noise injector of docs/data-generation.md is folded into the note writer:
  texture is written in, and the auto-check keeps it from changing facts.)
