"""Dry-run build of unassigned specs on a plain checkout (no Synthea pool needed).

Builds each spec into a small test-fixture patient from tests/fixtures/ (never written anywhere), so the
errors the repo owner's batch would hit show up before you open a PR: notes_count larger than the visits
can supply, an MRI-ordering visit more than 14 days before the request, an exam finding with no
in-person visit that day, a medication with no verified code, a chart_data date before birth, and the
bundle validation. It cannot check what depends on the real base patient (age range, sex, payer,
`history.from_base` other than rheumatoid arthritis); the batch checks those.

Usage:
    python scripts/check_build.py                          # every unassigned spec in data/scenarios/
    python scripts/check_build.py data/scenarios/mri-2001.json ...
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from data.generators import fhir_builder as fb

FIXTURES = ROOT / "tests" / "fixtures" / "synthea" / "fhir"
# a man with a clean history, a woman with rheumatoid arthritis, a woman with a clean history
MALE, RA, FEMALE = "Alan10_Clean20_aaaa.json", "Beth20_Rheum30_bbbb.json", "Cara30_Seizure40_cccc.json"


def _latest_base_date(bundle: dict) -> date:
    return max(date.fromisoformat(d[:10]) for _, d in fb.base_dates_after(bundle, date(1900, 1, 1)))


def _with_baseline_weight(spec: dict, base: dict, request: date) -> dict:
    """The fixtures record no body weight; a real pool patient does. Give the fixture one a month
    before the spec's first weight reading, so a weight series can be built."""
    weights = [v["days_before_request"] for v in (spec.get("chart_data") or {}).get("vitals", [])
               if v["vital"] == "body_weight"]
    if not weights:
        return base
    when = date.fromordinal(request.toordinal() - max(weights) - 30)
    patient = next(e for e in base["entry"] if e["resource"]["resourceType"] == "Patient")
    uid = "00000000-0000-4000-8000-00000000beef"
    base["entry"].append({"fullUrl": f"urn:uuid:{uid}", "resource": {
        "resourceType": "Observation", "id": uid, "status": "final",
        "code": {"coding": [{"system": "http://loinc.org", "code": "29463-7"}]},
        "subject": {"reference": patient["fullUrl"]},
        "effectiveDateTime": f"{when.isoformat()}T10:00:00+00:00",
        "valueQuantity": {"value": 80.0, "unit": "kg"}},
        "request": {"method": "POST", "url": "Observation"}})
    return base


def check(spec: dict, codes: dict) -> str | None:
    """None if the spec builds and validates on a fixture patient, else the problem."""
    from_base = {h["from_base"] for h in (spec.get("chart_data") or {}).get("history", [])
                 if "from_base" in h}
    sex = spec["base_patient"]["sex"]
    if from_base - {"rheumatoid_arthritis"} or (from_base and sex == "male"):
        return None  # no fixture has that history; the batch checks it on the real patient
    fixture = RA if from_base else FEMALE if sex == "female" else MALE
    base = json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))
    s = copy.deepcopy(spec)
    request = _latest_base_date(base)
    base = _with_baseline_weight(spec, base, request)
    s["mri_request_date"] = request.isoformat()
    s["base_patient"] |= {"patient_file": fixture,
                          "age_at_request": s["base_patient"]["age_range"]["min"]}
    try:
        built = fb.Builder(s, base, codes).build()
    except fb.BuildError as exc:
        return str(exc).removeprefix(f"{spec['case_id']}: ")
    problems = fb.validate(built, s["case_id"], request)
    return f"{len(problems)} validation problem(s): {problems[:5]}" if problems else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("specs", nargs="*", type=Path,
                    help="spec files (default: every unassigned spec in data/scenarios/)")
    args = ap.parse_args(argv)
    paths = args.specs or [p for p in sorted((ROOT / "data" / "scenarios").glob("mri-*.json"))
                           if not json.loads(p.read_text("utf-8"))["base_patient"]["patient_file"]]
    if not paths:
        print("no unassigned specs to check")
        return 0
    codes = fb.load_codes()
    failed = 0
    for p in paths:
        spec = json.loads(p.read_text(encoding="utf-8"))
        problem = check(spec, codes)
        if problem:
            failed += 1
            print(f"FAIL {spec['case_id']}: {problem}")
        else:
            print(f"ok   {spec['case_id']}: builds")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
