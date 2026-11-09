import json
import pathlib

from data.generators import fhir_builder as fb
from scripts import check_build as cbs

ROOT = pathlib.Path(__file__).resolve().parent.parent


def spec_of(case_id: str) -> dict:
    return json.loads((ROOT / "data" / "scenarios" / f"{case_id}.json").read_text(encoding="utf-8"))


def test_check_build_dry_runs_unassigned_specs_on_a_fixture_patient():
    codes = fb.load_codes()
    for cid in ("mri-0008", "mri-0101", "mri-0102"):  # clean, injected history, from_base RA
        s = spec_of(cid)
        s["base_patient"] |= {"patient_file": None, "age_at_request": None}
        s["mri_request_date"] = None
        assert cbs.check(s, codes) is None, cid
    s = spec_of("mri-0004")
    s["documentation"]["notes_count"] = 9
    assert "notes_count is 9" in cbs.check(s, codes)


def test_check_build_gives_the_fixture_a_baseline_weight():
    # the fixtures record no body weight; a weight-loss spec (P4 rows 4 and 8) must still build
    s = spec_of("mri-0101")
    s["base_patient"] |= {"patient_file": None, "age_at_request": None}
    s["mri_request_date"] = None
    day = next(f["days_before_request"] for f in s["findings"]
               if f["finding"] == "suspected_malignancy")
    s["findings"].append({"finding": "weight_loss_explained", "days_before_request": day,
                          "detail": "intentional_diet", "documented_in": ["fhir", "note"]})
    s["chart_data"]["vitals"] = [{"vital": "body_weight", "days_before_request": day,
                                  "change_percent": -8}]
    assert cbs.check(s, fb.load_codes()) is None
