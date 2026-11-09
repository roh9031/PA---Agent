# data/synthea

Synthea baseline patients. Synthea has a low back pain finding (SNOMED 278860009, *Chronic low back
pain*), but no lumbar workup or MRI pathway, so base patients are background records only. Lumbar
resources are injected from scenario specs.

## Layout (all gitignored except this README, run_synthea.sh, metadata/)
| Path | What |
|---|---|
| `raw_synthea/fhir/` | Full Synthea output (5,898 patient bundles, ~24.7 GB, two runs) |
| `index/patients.jsonl`, `index/support_bundles.jsonl` | Index built by `data/generators/build_patient_index.py` |
| `index/curated.txt`, `index/confounder_matches.txt` | Curation from `data/generators/curate_patients.py` (committed) |
| `pool/` | Working pool: the curated bundles plus run 1792640124438's hospital/practitioner files |
| `built/` | Bundles with injected scenario resources (fhir_builder output) |
| `metadata/run_1792640124438.json` | Synthea's own metadata for the run we use (committed) |

## The run we use
Only the **5,000-patient run** is used. The pool also contains an earlier 120-patient run
(seed 1792638146059) whose practitioner NPIs collide with this run's: 146 NPIs name different people in the
two runs. Curated patients are therefore all consistent with run 1792640124438, and HAPI loads only that
run's `hospitalInformation1792640124438.json` and `practitionerInformation1792640124438.json`.

| Setting | Value |
|---|---|
| Synthea build | `bd8a52b` (`Build-Version` in the jar manifest; built 2026-10-21T23:14:58Z) |
| Jar | `synthea-with-dependencies.jar`, sha256 `20098ec70c24c715ea874b19140983634711cc4986196105b5b0a9ca72a4b644` |
| Java used for the run | 21.0.12.1 |
| Seed / clinician seed | `1792640124438` / `1792640124438` |
| Reference time / end time | `20261022` / `20261022` |
| Population (`-p`) | 5000 living patients; `generate.only_alive_patients = false`, so 5,767 bundles including deceased |
| State | Massachusetts, all modules (`*`) |
| Config | Jar defaults: `exporter.years_of_history = 10`, `exporter.fhir.export = true`, `exporter.fhir.use_us_core_ig = true`, `exporter.fhir.transaction_bundle = true`, `exporter.hospital.fhir.export = true`, `exporter.practitioner.fhir.export = true` |
| Generator threads | 8 |

The original run was not explicitly seeded: Synthea used the start time in milliseconds as the seed, and
today's date as the reference and end dates. Regenerating it therefore needs all three passed
explicitly, plus the same jar build:

```bash
cd data/synthea && ./run_synthea.sh
# = java -jar synthea-with-dependencies.jar -s 1792640124438 -cs 1792640124438 \
#     -r 20261022 -e 20261022 -p 5000 --exporter.baseDirectory=./raw_synthea/ Massachusetts
```

Not yet verified by an actual regeneration. After regenerating, rebuild the index and confirm that the files in
`index/curated.txt` exist with identical sizes before trusting the result.

## HAPI load order (`python scripts/load_hapi.py` does all of this and verifies it)
1. `hospitalInformation1792640124438.json` (batch, conditional create)
2. `practitionerInformation1792640124438.json` (batch, conditional create)
3. Patient bundles (transaction), which reference the above via `Practitioner?identifier=...` /
   `Organization?identifier=...` / `Location?identifier=...`
