# Teammate quickstart: writing your pack of specs

You've been told "write your pack of specs". This page takes you from a fresh laptop to a merged pull
request for one spec, then gives the rules and a complete worked example for your pack. You need about
an hour for setup and your first spec. The full reference is `docs/spec-writing-guide.md` (called
"the guide" below); this page is the short path through it.

**What a spec is.** One JSON file, `data/scenarios/mri-NNNN.json`, describing one patient's back-pain
story as chart facts (onset, visits, PT, medications, findings). Every date is a number of days before
the MRI request (`*_days_before_request`, 0 = request day). The answer key computes the correct
decision from the spec; nobody types an answer.

**The three rules.**
1. **Never push to `main`.** GitHub has no branch protection here, so this is on us: every change goes
   through a pull request from your own branch.
2. **Self-check every spec against the policy PDF** before you open the PR (step 2.9).
3. **One approval from your review partner** (P1-P2, P3-P4, P5-P6, P7-P8) and green tests before
   you merge. Policy questions go to P3.

You do **not** need Synthea, Postgres, Docker, the data release or an API key.

---

## 1. One-time setup

You need Git and **Python 3.11 or newer** (`python --version`; on Mac use `python3`). Install Python
from python.org if needed (Windows: tick "Add python.exe to PATH").

1. **Clone the repo (clone, not fork).** You push branches to this repository; ask the repo owner for
   collaborator access first.
   ```bash
   git clone https://github.com/roh9031/PA---Agent.git pa-agent
   cd pa-agent
   ```
2. **Create a virtual environment** in the repo folder:
   ```bash
   python -m venv .venv          # Mac: python3 -m venv .venv
   ```
3. **Activate it** (do this in every new terminal before running anything below):

   | Shell | Command |
   |---|---|
   | Windows PowerShell | `.venv\Scripts\Activate.ps1` (if blocked: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then retry) |
   | Windows cmd | `.venv\Scripts\activate.bat` |
   | Windows Git Bash | `source .venv/Scripts/activate` |
   | Mac / Linux | `source .venv/bin/activate` |

   Your prompt now starts with `(.venv)`. With the venv active, `python` is the right Python on every
   system.
4. **Install the dependencies** (what the spec checks need; CI also installs the service packages):
   ```bash
   python -m pip install jsonschema pytest pyyaml ruff==0.17.2
   ```
5. **Check it works:**
   ```bash
   python scripts/validate_schemas.py     # ends with "ok   N/N scenario specs valid"
   python -m pytest -q                     # all passed (some skipped: they need local data you don't have)
   ```
6. **Set your git identity** if this machine doesn't have one:
   `git config --global user.name "Your Name"` and `git config --global user.email you@northeastern.edu`.

---

## 2. One spec, from branch to merged PR

The example is P2's first row (pain for 43 days, mri-2001). Replace the pack, ID and starting spec
with yours from section 3. Run every command from the repo folder with the venv active.

### 2.1 Make a branch
```bash
git switch main
git pull
git switch -c specs/p2-duration-boundary      # specs/<pack>-<topic>, lowercase, hyphens
```
Several specs can share a branch and PR (a boundary pair always should); keep a PR to about 5 specs.

### 2.2 Copy your pack's starting spec to your next free ID
```bash
python scripts/new_spec.py mri-0001 mri-2001          # add --dev for one of your ~3 dev specs
```
**Which ID:** the next free number in your pack's range (section 3), whatever row you are writing.
IDs don't match row numbers, and the worked examples' IDs in section 3 are only illustrations. "Free"
means not in `data/scenarios/` on `main` and not in any open PR (check the PR list on GitHub), so two
people never use the same number; a boundary pair takes two consecutive IDs.
**Which split:** about 3 of your ~15 specs are dev (`--dev`, which sets `"split": "dev"`; you can
also edit that field by hand). Choose them to cover different rows of your pack (e.g. one approval,
one denial, one trap), not your first three. The rest stay `"test"`.
`new_spec.py` resets the patient assignment, request date, computed labels, tags and description.
**Never copy a spec file by hand.**

### 2.3 Edit the story
Open `data/scenarios/mri-2001.json` in your editor.

| Edit these | Never touch these |
|---|---|
| `description` (one sentence: exactly what this spec tests) | `schema_version`, `use_case`, `case_id`, `seed` |
| `tags` (2.4) | `mri_request_date` (stays `null`) |
| `cpt` (`72148`, `72149` or `72158`) | `base_patient.patient_file` (stays `null`) |
| `base_patient.age_range` (`min`/`max`, both inside 18-70), `base_patient.sex` | `base_patient.age_at_request` (stays `null`) |
| `base_patient.allowed_confounders` (P4 test specs only) | `expected`: never add it |
| `order` (`orderer_credential`, `orderer_specialty`) | |
| `episode`, `evaluations`, `medication_trials`, `rehab_courses` | |
| `findings`, `chart_data` (P4-P6), `documentation` | |

Rules that apply to every pack:
- **Dates are days before the request.** Bigger number = longer ago. Keep every visit, medication start
  and rehab visit **on or after the onset** (a number no bigger than `onset_days_before_request`).
- **Medications** must be one of: `naproxen 500 mg PO BID`, `cyclobenzaprine 10 mg PO qHS`,
  `ibuprofen 400 mg PO q6h PRN`, `ibuprofen 600 mg PO TID`, `meloxicam 15 mg PO daily`,
  `gabapentin 300 mg PO TID`. `outcome` is `no_relief`, `partial`, `relief`, `intolerant` or
  `undocumented`.
- **The MRI-ordering visit** (the orderer's last in-person visit, an entry in `evaluations` with the
  orderer's specialty) must be at most 14 days before the request.
- **`notes_count`** is 3-15 and must be fillable from the visits. Each evaluation visit gives a note
  and a nursing intake note; each ED visit an ED note, a triage and a nursing note; a rehab course
  its initial evaluation, discharge summary and visits in between; each imaging study and procedure a
  report; each pain score on a day with no visit a phone note. Step 2.6 tells you if it doesn't fit
  (and a lower number is always safe).
- **Finding `detail`** is optional texture with a fixed vocabulary per finding (e.g. the infection
  type for `suspected_spinal_infection`, the muscle for `muscle_weakness`); the values are in
  `schemas/scenario_spec.schema.json` under `finding_entry`, and the pack sections list the ones
  you'll need. The answer key ignores it, but the notes follow it.
- **An exam finding** (weakness, reflexes, gait, `pain_worse_standing_or_extension`...) with
  `documented_in` containing `"fhir"` needs an in-person visit (evaluation, rehab or ED) on that day.
- **If the notes will hide or blur a fact, the spec must say so too** (e.g. `discharge_summary: false`).

### 2.4 Write the tags
`tags` must hold exactly one `outcome:` tag and normally a `pathway:` and a `source:` tag, plus any
`boundary:`, `trap:` or `gate:` tag your spec tests. Names are fixed (the guide, section 3):
```json
"tags": ["pathway:C1", "outcome:APPROVED", "boundary:duration_6_weeks", "source:both"]
```
`source:` is where the deciding evidence lives: `fhir` if all of it is only in structured data,
`notes` if all of it is only in the notes, `both` if it is in both **or split between them** (e.g. a
notes-only suspicion plus an ESR in FHIR).

### 2.5 Validate the schema
```bash
python scripts/validate_schemas.py
```
Every line must start with `ok`. A `FAIL mri-2001.json: ...` line names the field (section 5).

### 2.6 Dry-run the build
```bash
python scripts/check_build.py
```
Builds every unassigned spec into a small test patient. `ok   mri-2001: builds` is what you want;
`FAIL` lines are what the repo owner's batch would hit after merge (section 5). It can't check what
depends on the real patient (age, sex, insurer); the batch does.

### 2.7 Preview the answer key and read the explanation
```bash
python -m data.generators.ground_truth --preview data/scenarios/mri-2001.json
```
```
PREVIEW (not written; final labels need an assigned patient) mri-2001: APPROVED
    Gate age: range 40-55 y, patient not assigned yet (>= 13) -> MET
    Gate orderer: MD (MD/DO) -> MET
    C1 duration: symptoms 43 d (need > 42) -> MET
    ...
    C1 overall -> MET
    C2-C10: no qualifying red-flag findings -> NOT_MET
    Decision: APPROVED; met C1
```
Read it top-down: the two gates, then each Pathway 1 element, then the red-flag pathways, then the
decision. A red-flag pathway prints the findings it looked at, e.g.
`C6 red-flag criterion: elevated_esr, suspected_spinal_infection -> MET` or
`C8 red-flag criterion: radiologic_spondylolysis_or_spondylolisthesis; latest pain 4/10 (need >= 5) -> NOT_MET`. Find **the line for the thing your spec tests** (here `C1 duration: symptoms 43 d (need > 42)
-> MET`) and check it says what you intended. `MET` / `NOT_MET` / `INSUFFICIENT_EVIDENCE` per element;
the decision is APPROVED if any pathway is MET, else NEEDS_INFO if any is INSUFFICIENT_EVIDENCE, else
DENIED; a failed gate is always DENIED. If the decision isn't what you meant, change the story, never
the answer (section 5).

### 2.8 Check the tags against the answer
```bash
python scripts/coverage_report.py
```
Near the end it must say `Tag errors (tags vs answer key): 0` (followed by `(none)`). The "Required
combinations with zero specs" list above it, including the `dev share ... outside 15%-25%` line, is the
whole team's to-do list, not an error of yours.

### 2.9 Self-check against the policy PDF (required)
Open `policies/mri_lumbar/MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf` at the criterion your spec
tests. For each spec, confirm:
- (a) every preview line that decides the answer matches the PDF's wording and threshold ("> 6 weeks",
  "at least 3 visits", "<= 3", "within the last 3 months"). Two readings were decided for the team
  and are not disagreements: 1(a)'s "at least 3 visits **and/or** a discharge summary" is read by the
  footnote's strict rule, **3+ visits including a discharge summary** (ADR 0004, so 2 visits + summary
  is DENIED); the named PT programs are examples only (ADR 0006). Thresholds the PDF leaves to the
  lab come from the guide, section 5b (ESR above 15 mm/h for men, 20 for women; fever >= 38.0 C;
  weight loss >= 5%);
- (b) each finding name means what the PDF means (a limp is not a gait abnormality; a UTI is not a
  bladder deficit);
- (c) for a boundary or decoy, the deciding value is on the side of the line you meant;
- (d) for a conflict trap, a careful human could not resolve it from the rest of the chart (P7).

Write one line per spec for the PR description, e.g.
`mri-2001: C1 duration, PDF criterion 1 "beyond 6 weeks", 43 d -> MET, checked`.
If the PDF and the answer key seem to disagree, stop and ask P3.

### 2.10 Run the tests
```bash
python -m pytest -q
```
All must pass (skips are fine).

### 2.11 Commit
```bash
git status                                    # only your spec files should be listed
git add data/scenarios/mri-2001.json
git commit -m "[specs] P2 #1 duration 43 days (mri-2001)"
```
Format: `[specs] <pack> #<row> <what it tests> (<case IDs>)`. On Windows, `warning: ... LF will be
replaced by CRLF` is harmless.

### 2.12 Push your branch
```bash
git push -u origin specs/p2-duration-boundary
```
Never `git push origin main`. The first push asks you to sign in to GitHub (on Windows the Git
Credential Manager opens a browser; on Mac use a personal access token as the password, or the
GitHub CLI's `gh auth login`). Accept the repo's collaborator invitation (email or GitHub
notifications) first, or the push is refused.

### 2.13 Open the pull request and request your partner
On GitHub, click **Compare & pull request** for your branch (base: `main`). The template opens: fill in
what and why, tick the checklist, and paste your PDF self-check lines. Under **Reviewers**, pick your
review partner by their GitHub username (ask them, or check the repo's collaborator list). With the
GitHub CLI, `gh pr create --web --base main` opens the same page with the template; don't use
`--fill`, which skips the template.

### 2.14 Merge, then delete the branch
When your partner has approved and the CI check is green, click **Merge pull request**, then **Delete
branch**. Locally:
```bash
git switch main
git pull
git branch -d specs/p2-duration-boundary     # "not fully merged" after a squash merge: use -D
```
If your partner asks for changes, edit on the same branch, rerun 2.5-2.10, commit and push again; the
PR updates itself.

---

## 3. Your pack

Each pack lists its ID range, starting spec(s), pathways and the rules specific to it, then one
complete worked example (the file as it should look after your edits; every one passes 2.5-2.8). The
scenario rows to write are in the guide, section 4.

### P1: Pathway 1 approvals with variety
- **IDs** mri-1001…1015 · **start from** mri-0001 · **covers** C1, `outcome:APPROVED`.
- All seven Pathway 1 elements must hold: onset **more than 42** days; `symptom_course` not
  `improving`; treatment (medications plus rehab visits) spanning **at least 42 days** inside the last
  183 days; a PT or chiropractic course with **at least 3 visits in the last 183 days and
  `discharge_summary: true`**; an evaluation by `pcp`, `rheumatology`, `orthopedics`,
  `pain_management`, `neurology` or `neurosurgery`; a trial with a documented `outcome`; at least one
  `adl_interference` or `activity_modification`.
- Vary one thing per spec (route, CPT, evaluator, medication, pain type, course), not five.
- Add no red-flag findings, so C1 alone decides.

<details><summary>Worked example: mri-1002 (row 2, chiropractic route, DO orders)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-1002",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 1002,
  "description": "C1 approval by the chiropractic route: 11 weeks of radicular LBP, 5 chiropractic visits with a discharge summary, naproxen with partial relief; a DO in primary care orders.",
  "tags": ["pathway:C1", "outcome:APPROVED", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 30, "max": 55},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "DO", "orderer_specialty": "pcp"},
  "episode": {
    "onset_days_before_request": 75,
    "pain_type": "axial_and_radicular",
    "laterality": "right",
    "symptom_course": "unchanged",
    "pain_scores": [{"days_before_request": 70, "score": 6}, {"days_before_request": 5, "score": 6}],
    "adl_interference": ["cannot sit through a one-hour meeting"],
    "activity_modification": ["stopped cycling to work"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 70},
    {"specialty": "pcp", "days_before_request": 5}
  ],
  "medication_trials": [
    {
      "name": "naproxen 500 mg PO BID",
      "start_days_before_request": 70,
      "end_days_before_request": 20,
      "outcome": "partial"
    }
  ],
  "rehab_courses": [
    {
      "kind": "chiropractic",
      "visits_days_before_request": [60, 53, 46, 39, 32],
      "discharge_summary": true,
      "outcome": "no_relief"
    }
  ],
  "findings": [],
  "documentation": {"doc_style": ["clean"], "notes_count": 5}
}
```
</details>

### P2: Pathway 1 boundaries
- **IDs** mri-2001…2015 · **start from** mri-0001 (approvals) or mri-0002 (denials) · **covers** C1,
  `boundary:` tags.
- **A boundary pair differs in exactly one value** and the two specs get different outcomes: 43 vs 42
  days onset, 42 vs 41 days treatment span, 3 vs 2 visits, a visit at 183 vs 184 days.
- Moving the onset close to 42 days means moving the care too: every visit and medication start must
  stay on or after the onset, and the span must still reach 42 days (the example keeps gabapentin to
  day 0 for that).
- Tag both specs with the same `boundary:` name; each side alone is a coverage gap, not an error.
  Give the pair consecutive IDs and name the partner in each description ("(pair: mri-2006, 2
  visits)").
- The 1(a) boundary is decided by the strict reading (ADR 0004): 3 visits **and** a discharge summary
  is MET; 2 visits + summary is NOT_MET (DENIED); 3+ visits with no summary is NEEDS_INFO (P3's).

<details><summary>Worked example: mri-2001 (row 1, pain for 43 days; its pair mri-2002 changes only <code>onset_days_before_request</code> to 42 and the tag to <code>outcome:DENIED</code>)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-2001",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 2001,
  "description": "C1 duration boundary, above the line: pain for 43 days with everything else in Pathway 1 met (pair: mri-2002, 42 days).",
  "tags": ["pathway:C1", "outcome:APPROVED", "boundary:duration_6_weeks", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 40, "max": 55},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "orthopedics"},
  "episode": {
    "onset_days_before_request": 43,
    "pain_type": "axial_and_radicular",
    "laterality": "left",
    "symptom_course": "unchanged",
    "pain_scores": [{"days_before_request": 42, "score": 7}, {"days_before_request": 5, "score": 7}],
    "adl_interference": ["cannot sit longer than 20 minutes at work"],
    "activity_modification": ["stopped running"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 42},
    {"specialty": "orthopedics", "days_before_request": 5}
  ],
  "medication_trials": [
    {
      "name": "naproxen 500 mg PO BID",
      "start_days_before_request": 42,
      "end_days_before_request": 21,
      "outcome": "no_relief"
    },
    {
      "name": "gabapentin 300 mg PO TID",
      "start_days_before_request": 20,
      "end_days_before_request": 0,
      "outcome": "partial"
    }
  ],
  "rehab_courses": [
    {
      "kind": "physical_therapy",
      "visits_days_before_request": [38, 31, 24, 17, 10],
      "discharge_summary": true,
      "outcome": "no_relief"
    }
  ],
  "findings": [],
  "documentation": {"doc_style": ["clean"], "notes_count": 5}
}
```
</details>

### P3: NEEDS_INFO and gates
- **IDs** mri-3001…3015 · **start from** mri-0003 (NEEDS_INFO) or mri-0005 (orderer gate) · **covers**
  C1 `outcome:NEEDS_INFO`, `gate:orderer`.
- NEEDS_INFO comes only from **documentation gaps**: at least 3 visits with
  `discharge_summary: false`, or every medication trial `outcome: "undocumented"`. A missing
  evaluation, a missing ADL/activity statement, fewer than 3 visits or a short onset is NOT_MET, and
  NOT_MET beats INSUFFICIENT_EVIDENCE (the spec is then DENIED).
- Orderer gate: `"order": {"orderer_credential": "DC", "orderer_specialty": "chiropractic"}`, or
  `"NP"` / `"PA"` with `"orderer_specialty": "pcp"`. Tag `gate:orderer`, `outcome:DENIED`, and no
  `pathway:` tag is checked. The age-gate rows are skipped in v1.
- Keep everything else in Pathway 1 met so the gap alone decides.

<details><summary>Worked example: mri-3002 (row 2, chiropractic course with no discharge summary)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-3002",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 3002,
  "description": "C1 NEEDS_INFO: 4 chiropractic visits but no discharge summary; every other Pathway 1 element is met.",
  "tags": ["pathway:C1", "outcome:NEEDS_INFO", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 30, "max": 60},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "pcp"},
  "episode": {
    "onset_days_before_request": 120,
    "pain_type": "axial_and_radicular",
    "laterality": "right",
    "symptom_course": "worsening",
    "pain_scores": [
      {"days_before_request": 115, "score": 5},
      {"days_before_request": 45, "score": 6},
      {"days_before_request": 3, "score": 8}
    ],
    "adl_interference": ["unable to stand long enough to cook dinner"],
    "activity_modification": ["reduced to part-time hours", "stopped gardening"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 115},
    {"specialty": "pcp", "days_before_request": 3}
  ],
  "medication_trials": [
    {
      "name": "meloxicam 15 mg PO daily",
      "start_days_before_request": 115,
      "end_days_before_request": 60,
      "outcome": "no_relief"
    },
    {
      "name": "gabapentin 300 mg PO TID",
      "start_days_before_request": 60,
      "end_days_before_request": 5,
      "outcome": "partial"
    }
  ],
  "rehab_courses": [
    {
      "kind": "chiropractic",
      "visits_days_before_request": [100, 93, 86, 79],
      "discharge_summary": false,
      "outcome": "no_relief"
    }
  ],
  "findings": [],
  "documentation": {"doc_style": ["clean", "missing_info"], "notes_count": 5}
}
```
</details>

### P4: Pathways 3-4 and decoys
- **IDs** mri-4001…4015 · **start from** mri-0101 (C3) or mri-0102 (C4) · **covers** C3, C4.
- **Keep Pathway 1 unmet** (onset 42 days or less) in every spec, so the red flag alone decides.
- **C3** needs `suspected_malignancy` (notes only) + localized pain (`pain_type` `axial` or
  `axial_and_radicular`; `radicular` alone gives DENIED) + one of `cancer_history`,
  `unexplained_weight_loss`, `positive_bone_scan_or_suspicious_lesion`.
- **chart_data** backs every FHIR finding (guide 5b), both ways: `cancer_history` with
  `documented_in: ["fhir", ...]` needs a `history` item (`breast_cancer`, `lung_cancer`,
  `prostate_cancer`, `multiple_myeloma`) dated before it; weight loss needs a `vitals` `body_weight`
  item with `change_percent` <= -5; a lesion needs an `imaging` item with it in `shows`.
- **Weight loss with a known cause** (row 8, a diet) is `weight_loss_explained` with `detail`
  `intentional_diet` or `exercise_program` and `documented_in` including `"note"` (ADR 0010). It
  counts toward nothing, so DENIED. A `body_weight` drop of 5% or more on the same day backs it
  instead of `unexplained_weight_loss`; never list both on one day.
- **C4**: `suspected_inflammatory_process` (RA, lupus, AS history), `suspected_demyelinating_process`
  (MS, ALS) or `immunosuppression` (HIV history, or `background_meds` tacrolimus / methotrexate /
  prednisone still taken on the request date). Dev specs inject history; test specs may use the real
  record (`allowed_confounders` + `"history": [{"from_base": "rheumatoid_arthritis"}]`).
- Other decoys: leave the finding out of `findings`. A benign growth has no finding at all; a
  finished prednisone course is a `background_meds` item with `end_days_before_request` and no
  `immunosuppression` finding (the notes are told it is a past, completed course).

<details><summary>Worked example: mri-4001 (row 1, breast cancer history, concern documented)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-4001",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 4001,
  "description": "C3 approval: 3 weeks of axial LBP with night pain in a woman treated for breast cancer 4 years ago; the orthopedist suspects metastasis. C1 fails on duration.",
  "tags": ["pathway:C3", "outcome:APPROVED", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 45, "max": 70},
    "age_at_request": null,
    "sex": "female",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "orthopedics"},
  "episode": {
    "onset_days_before_request": 24,
    "pain_type": "axial",
    "laterality": "none",
    "symptom_course": "worsening",
    "pain_scores": [{"days_before_request": 20, "score": 6}, {"days_before_request": 4, "score": 8}],
    "adl_interference": ["woken by back pain most nights"],
    "activity_modification": ["stopped her morning walks"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 20},
    {"specialty": "orthopedics", "days_before_request": 4}
  ],
  "medication_trials": [
    {
      "name": "naproxen 500 mg PO BID",
      "start_days_before_request": 20,
      "end_days_before_request": 5,
      "outcome": "no_relief"
    }
  ],
  "rehab_courses": [],
  "findings": [
    {
      "finding": "cancer_history",
      "days_before_request": 20,
      "detail": "breast",
      "documented_in": ["fhir", "note"]
    },
    {"finding": "suspected_malignancy", "days_before_request": 4, "documented_in": ["note"]}
  ],
  "chart_data": {
    "history": [
      {
        "condition": "breast_cancer",
        "onset_days_before_request": 1600,
        "resolved_days_before_request": 1400
      }
    ]
  },
  "documentation": {"doc_style": ["clean"], "notes_count": 4}
}
```
</details>

### P5: Pathways 5-7 and decoys
- **IDs** mri-5001…5015 · **start from** mri-0103 (C5), mri-0104 (C6), mri-0105 (C7) · **covers** C5,
  C6, C7.
- **Keep Pathway 1 unmet** (onset 42 days or less) in every spec.
- The orderer can be the ED physician (mri-0104), orthopedics or primary care: any MD/DO who saw the
  patient at the ordering visit. Change `order` and the matching `evaluations` entry together.
- **C5**: `lumbar_trauma` within 90 days, backed by `chart_data.injuries` (`lower_back_injury` or
  `lumbar_fracture`; `mechanism` `fall`, `fall_from_height`, `motor_vehicle_collision`, `assault`,
  `sports_injury`) on the same day, which creates the ED visit. A lifting strain is not trauma: leave
  it out.
- **C6** needs `suspected_spinal_infection` (notes only; `detail` `vertebral_osteomyelitis`,
  `disc_space_infection` or `epidural_abscess`) **and** one support: `fever` (a `vitals`
  `body_temperature` >= 38.0), `elevated_esr` (a `labs` `esr` above the range: over 15 mm/h for
  `sex` `male`, over 20 for `female`; an ESR needs a fixed sex), IV drug use / another infection
  source (`history` `iv_drug_use` or `urinary_tract_infection`; `detail` `iv_drug_use` or
  `other_infection_source`), recent spinal surgery or a recent injection (`procedures`). CRP and WBC
  are texture only. Labs are drawn at that day's evaluation or ED visit.
- **C7**: `prior_lumbar_surgery` from `chart_data.procedures` (laminectomy, discectomy, fusion) plus
  `significant_new_postop_symptoms` (notes only) within 365 days of surgery, or
  `postop_complication_affecting_adls` / `hardware_failure_concern` at any time.
- Every lab, vital, imaging, procedure and injury item that shows a finding needs that finding with
  `"fhir"` on the same day, and the reverse; normal results (`shows: []`, an afebrile temperature)
  are fine decoys.

<details><summary>Worked example: mri-5001 (row 1, fall with an ED visit 30 days ago)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-5001",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 5001,
  "description": "C5 approval: LBP since a fall on ice 30 days ago, seen in the ED the same day (injury, normal X-ray) and followed up by orthopedics. C1 fails on duration.",
  "tags": ["pathway:C5", "outcome:APPROVED", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 25, "max": 60},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "orthopedics"},
  "episode": {
    "onset_days_before_request": 30,
    "pain_type": "axial",
    "laterality": "none",
    "symptom_course": "unchanged",
    "pain_scores": [{"days_before_request": 30, "score": 8}, {"days_before_request": 6, "score": 6}],
    "adl_interference": ["cannot bend to load the dishwasher"],
    "activity_modification": ["on light duty at work"]
  },
  "evaluations": [
    {"specialty": "emergency_medicine", "days_before_request": 30},
    {"specialty": "orthopedics", "days_before_request": 6}
  ],
  "medication_trials": [
    {
      "name": "ibuprofen 600 mg PO TID",
      "start_days_before_request": 30,
      "end_days_before_request": 10,
      "outcome": "partial"
    }
  ],
  "rehab_courses": [],
  "findings": [{"finding": "lumbar_trauma", "days_before_request": 30, "documented_in": ["fhir", "note"]}],
  "chart_data": {
    "injuries": [{"injury": "lower_back_injury", "mechanism": "fall", "days_before_request": 30}],
    "imaging": [
      {
        "study": "xray_lumbar",
        "days_before_request": 30,
        "shows": [],
        "impression": "No acute fracture or malalignment of the lumbar spine."
      }
    ]
  },
  "documentation": {"doc_style": ["clean"], "notes_count": 4}
}
```
</details>

### P6: Pathways 8-10 and multi-pathway
- **IDs** mri-6001…6015 · **start from** mri-0106 (C8), mri-0107 (C9), mri-0108 (C10) · **covers** C8,
  C9, C10, multi-pathway rows.
- **Keep Pathway 1 unmet** except in the multi-pathway rows (13-15).
- **C8**: `radiologic_spondylolysis_or_spondylolisthesis` from an `imaging` item (`shows`) and the
  **latest** pain score >= 5, or `neurogenic_claudication`.
- **C9**: `radiologic_spinal_stenosis` (imaging) **and** `neurogenic_claudication` (notes only) **and**
  `pain_worse_standing_or_extension` or `wide_based_gait_or_abnormal_romberg` (exam findings: an
  in-person visit that day when `"fhir"`). Never encode a wide-based gait as `gait_abnormality`.
- **C10**: `spinal_cyst_or_mass`, `schmorls_node_followup` (imaging) or `pagets_disease` (history or
  imaging).
- The imaging `impression` is the radiologist's sentence the radiology report will follow: make it
  say what `shows` says, and nothing more.

<details><summary>Worked example: mri-6002 (row 2, spondylolisthesis with latest pain 4; its pair mri-6003 sets the last score to 5 and the tag to <code>outcome:APPROVED</code>)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-6002",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 6002,
  "description": "C8 pain boundary, below the line: X-ray grade 1 L5-S1 spondylolisthesis, latest pain 4/10, no claudication. C1 fails on duration (pair: mri-6003, pain 5).",
  "tags": ["pathway:C8", "outcome:DENIED", "boundary:pain_score_5", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 25, "max": 60},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "orthopedics"},
  "episode": {
    "onset_days_before_request": 30,
    "pain_type": "axial",
    "laterality": "none",
    "symptom_course": "unchanged",
    "pain_scores": [{"days_before_request": 12, "score": 5}, {"days_before_request": 4, "score": 4}],
    "adl_interference": ["cannot stand at work for a full shift"],
    "activity_modification": ["stopped weight training"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 12},
    {"specialty": "orthopedics", "days_before_request": 4}
  ],
  "medication_trials": [
    {
      "name": "meloxicam 15 mg PO daily",
      "start_days_before_request": 12,
      "end_days_before_request": 4,
      "outcome": "partial"
    }
  ],
  "rehab_courses": [],
  "findings": [
    {
      "finding": "radiologic_spondylolysis_or_spondylolisthesis",
      "days_before_request": 12,
      "documented_in": ["fhir", "note"]
    }
  ],
  "chart_data": {
    "imaging": [
      {
        "study": "xray_lumbar",
        "days_before_request": 12,
        "impression": "Grade 1 anterolisthesis of L5 on S1 with bilateral L5 pars interarticularis defects.",
        "shows": ["radiologic_spondylolysis_or_spondylolisthesis"]
      }
    ]
  },
  "documentation": {"doc_style": ["clean"], "notes_count": 4}
}
```
</details>

### P7: Documentation traps
- **IDs** mri-7001…7015 · **start from** mri-0006 (negation-style traps), mri-0007 (resolvable conflict),
  mri-0008 (unresolvable conflict) · **covers** every `trap:` tag, all three outcomes.
- The trap must be the only thing that decides: everything else stays clearly met or clearly unmet.
- Traps live in the notes, so say them in the spec: `documentation.doc_style` (`negation`,
  `abbreviated`, `copy_forward`, `contradictory`, `missing_info`), and rule 7 (if the notes hide a
  fact, the spec must too).
- **Conflicts** go in `documentation.conflicts` (guide 5a): `fact`, `values`, the extra key (`course`,
  `trial`, `finding`) and `sources` in the order of `values` (`fhir`, `pcp_note`, `pt_note`,
  `ortho_note`, `notes` = every note). The spec's own field must equal one of the values.
- **A conflict is fair only if a careful human could not resolve it from the rest of the chart.** An
  onset value later than documented care is resolvable (the answer key drops it: mri-0007 is APPROVED
  with a flag). For a NEEDS_INFO conflict use a visit count, a response or a C2 finding that nothing
  else in the chart settles (mri-0008: FHIR 6 PT visits, every note 2).
- Every conflict adds a `conflicting_evidence:...` flag; tag it `trap:onset_conflict`,
  `trap:source_conflict` or `trap:conflicting_response`.

<details><summary>Worked example: mri-7015 (row 15, clinician and patient disagree on the response)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-7015",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 7015,
  "description": "Conflicting response trap: the PCP charts no relief from naproxen, the PT discharge summary records the patient saying it helped; a response is documented either way, so Pathway 1 is met (APPROVED) with a flag.",
  "tags": ["pathway:C1", "outcome:APPROVED", "trap:conflicting_response", "source:notes"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 35, "max": 50},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "orthopedics"},
  "episode": {
    "onset_days_before_request": 56,
    "pain_type": "axial_and_radicular",
    "laterality": "left",
    "symptom_course": "unchanged",
    "pain_scores": [
      {"days_before_request": 54, "score": 7},
      {"days_before_request": 30, "score": 7},
      {"days_before_request": 5, "score": 6}
    ],
    "adl_interference": ["cannot sit longer than 20 minutes at work", "difficulty putting on shoes"],
    "activity_modification": ["stopped running"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 54},
    {"specialty": "orthopedics", "days_before_request": 5}
  ],
  "medication_trials": [
    {
      "name": "naproxen 500 mg PO BID",
      "start_days_before_request": 54,
      "end_days_before_request": 20,
      "outcome": "no_relief"
    },
    {
      "name": "cyclobenzaprine 10 mg PO qHS",
      "start_days_before_request": 30,
      "end_days_before_request": 8,
      "outcome": "no_relief"
    }
  ],
  "rehab_courses": [
    {
      "kind": "physical_therapy",
      "visits_days_before_request": [48, 41, 34, 27, 20, 13],
      "discharge_summary": true,
      "outcome": "no_relief"
    }
  ],
  "findings": [],
  "documentation": {
    "doc_style": ["contradictory"],
    "notes_count": 5,
    "conflicts": [
      {
        "fact": "medication_outcome",
        "trial": 0,
        "values": ["no_relief", "relief"],
        "sources": ["pcp_note", "pt_note"]
      }
    ]
  }
}
```
</details>

### P8: Pathway 2 red flags
- **IDs** mri-8001…8015 · **start from** mri-0004 · **covers** C2.
- **Keep Pathway 1 unmet** (a short onset) in every spec.
- C2 findings: urinary retention/urgency/frequency/overflow, `fecal_incontinence`, `spasticity`,
  severe/persistent/progressive sensory loss, `muscle_weakness` with `value` **<= 3** (MRC grade),
  `asymmetric_reflexes`, `clonus`, `pathologic_reflexes` (`detail` `babinski`...), a neurological
  `gait_abnormality` (`detail` `ataxic`, `steppage_foot_drop`, `spastic`, `wide_based`),
  `cauda_equina_syndrome`, `saddle_anesthesia`.
- **A limp is `antalgic_gait`** (no criterion, ADR 0007); **urinary symptoms from a known UTI are
  `urinary_symptoms_non_neurologic`** (no criterion, ADR 0008). Mild numbness is no finding at all.
- An exam finding with `"fhir"` needs an in-person visit on its day; `documented_in: ["note"]` alone
  needs none.

<details><summary>Worked example: mri-8005 (row 5, weakness graded 3/5; its pair mri-8006 sets <code>value</code> to 4 and the tag to <code>outcome:DENIED</code>)</summary>

```json
{
  "schema_version": "2.0",
  "case_id": "mri-8005",
  "use_case": "mri_lumbar",
  "split": "test",
  "seed": 8005,
  "description": "C2 weakness boundary, at the line: 12 days of radicular LBP with ankle dorsiflexion weakness graded 3/5 on the PCP exam. C1 fails on duration (pair: mri-8006, 4/5).",
  "tags": ["pathway:C2", "outcome:APPROVED", "boundary:weakness_grade_3", "source:both"],
  "mri_request_date": null,
  "cpt": "72148",
  "base_patient": {
    "age_range": {"min": 45, "max": 60},
    "age_at_request": null,
    "sex": "any",
    "allowed_confounders": [],
    "patient_file": null
  },
  "order": {"orderer_credential": "MD", "orderer_specialty": "pcp"},
  "episode": {
    "onset_days_before_request": 12,
    "pain_type": "axial_and_radicular",
    "laterality": "left",
    "symptom_course": "worsening",
    "pain_scores": [{"days_before_request": 10, "score": 6}, {"days_before_request": 2, "score": 7}],
    "adl_interference": ["trips on the left foot on stairs"],
    "activity_modification": ["stopped driving"]
  },
  "evaluations": [
    {"specialty": "pcp", "days_before_request": 10},
    {"specialty": "pcp", "days_before_request": 2}
  ],
  "medication_trials": [
    {
      "name": "ibuprofen 400 mg PO q6h PRN",
      "start_days_before_request": 10,
      "end_days_before_request": 2,
      "outcome": "no_relief"
    }
  ],
  "rehab_courses": [],
  "findings": [
    {
      "finding": "muscle_weakness",
      "days_before_request": 2,
      "value": 3,
      "detail": "ankle_dorsiflexion",
      "documented_in": ["fhir", "note"]
    }
  ],
  "documentation": {"doc_style": ["clean"], "notes_count": 3}
}
```
</details>

---

## 4. After your PR merges

1. **The repo owner runs the batch** on `main` (`python scripts/run_batch.py`): it assigns a real
   Synthea patient and request date to each new spec, writes the final labels (`expected`), builds the
   FHIR bundle and reports any spec whose final decision differs from your preview (it shouldn't). A
   spec that fails comes back to you as an issue.
2. **Then the notes are written** (an LLM writes each clinical note from the spec, an automatic check
   compares every note with the spec) and committed as `data/notes/<case_id>/note-N.txt`.
3. **Then a data release** is packaged and tagged (`data-v1`...).
4. **Your spot-check after each release:** `git switch main && git pull`, then pick 2-3 of your own
   cases and, for each:
   - read every `data/notes/<case_id>/note-*.txt` next to your spec: each deciding fact is there and
     right (dates, counts, responses), nothing contradicts the spec, and your trap reads like a real
     chart, not a plant;
   - run `python -m data.generators.auto_check <case_id>` (must end `all checks passed`);
   - report anything wrong as a GitHub issue titled `[notes] <case_id>: <problem>`, assigned to the
     repo owner. Never edit the notes or `expected` yourself.

---

## 5. Troubleshooting

| You see | Cause and fix |
|---|---|
| `ModuleNotFoundError: No module named 'jsonschema'` | The venv isn't active in this terminal: activate it (1.3). |
| `FAIL mri-2001.json: 'axial_only' is not one of ['axial', 'radicular', 'axial_and_radicular']` | A value outside the schema's list: use one of the listed values. Other common ones: a misspelled key (`Additional properties are not allowed`), a missing required key, a negative day. |
| `FAIL mri-2001.json: finding elevated_esr (3 days before request) is documented in FHIR but no chart_data labs item shows it on that day` | The link rule (P4-P6): add the `chart_data` item on the same day, or make the finding `documented_in: ["note"]` if it is notes-only. The reverse message (an item showing a finding the spec doesn't list) means adding the finding. |
| `chart_data labs with a sex-specific reference range (esr) need base_patient.sex male or female` | Set `base_patient.sex` (an ESR's normal range depends on it). |
| `- mri-2001: tagged outcome:APPROVED but the answer key says DENIED` (coverage report) | Your story doesn't do what you meant: read the preview (2.7) to find the element that decides, fix the story, not the tag. If you're sure the answer key is wrong, ask P3. |
| `- mri-2001: unknown trap 'antalgic'` | Tag names are fixed: copy them from the guide, section 3. |
| `FAIL mri-8005: notes_count is 3 but only 2 notes can be planned from its visits` (check_build) | Lower `notes_count` or add a visit (an earlier evaluation, a rehab visit). |
| `FAIL mri-2001: the MRI-ordering visit (2026-04-20) is 20 days before mri_request_date; it must be within 14 days` | The orderer's last evaluation must be 14 days or fewer before the request. (The dates are placeholders from the test patient; only the day counts matter.) |
| `FAIL mri-2001: the orderer has no visit at which to order the MRI` | Add an `evaluations` entry with the orderer's specialty (`order.orderer_specialty`). |
| `FAIL mri-8005: finding muscle_weakness recorded in FHIR on 2026-05-05, but there is no in-person visit that day to examine the patient` | Move the finding to a day with an evaluation, rehab or ED visit, or make it `documented_in: ["note"]`. |
| `FAIL mri-8005: no verified RxNorm code for 'tramadol 50 mg PO q6h PRN'; ...` | Use one of the six medications in 2.3. A new drug needs a verified code first: ask the repo owner. |
| `ERROR mri-2001: age_range 10-20 crosses 13, so the age gate depends on the patient; ...` | Keep `age_range` inside 18-70 (there are no teenage patients in v1). |
| A preview decision you didn't expect | The usual causes: onset of exactly 42 days (not *beyond* 6 weeks); visits older than 183 days don't count; no `discharge_summary`; an evaluator that doesn't count (physiatry, ED); a red flag you left in from the starting spec; Pathway 1 accidentally met in a red-flag spec; C3 with `radicular` pain; C9 without `neurogenic_claudication`; C8 judged on the **latest** pain score. |
| `There is no tracking information for the current branch` on `git pull` | You're on a new local branch: run `git pull` on `main` (2.1 does), or push once with `-u` (2.12). |
| `! [rejected] ... (fetch first)` on push | Someone pushed to your branch, or you're on `main` by mistake: `git status`, then `git pull --rebase` on your branch and push again. Never force-push. |
