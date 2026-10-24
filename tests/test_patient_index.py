import csv
import json
import pathlib

import pytest

from data.generators import build_patient_index as bpi
from data.generators import curate_patients as cp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"


@pytest.fixture(scope="module")
def index_dir(tmp_path_factory) -> pathlib.Path:
    out = tmp_path_factory.mktemp("index")
    assert bpi.main(["--fhir-dir", str(FIXTURES), "--out-dir", str(out), "--workers", "1"]) == 0
    return out


@pytest.fixture(scope="module")
def rows(index_dir) -> dict[str, dict]:
    lines = (index_dir / "patients.jsonl").read_text(encoding="utf-8").splitlines()
    return {r["file"].split("_")[0]: r for r in map(json.loads, lines)}


def _row(**overrides) -> dict:
    """Minimal eligible index row for matching / eligibility unit tests."""
    base = {"alive": True, "age_at_reference": 40, "consistent_runs": ["222"], "encounter_count": 5,
            "last_encounter": "2026-05-10", "conditions": [], "medications": [], "procedures": []}
    return base | overrides


def _item(display: str, **kw) -> dict:
    return {"code": "x", "display": display, "active": True} | kw


# --- build_patient_index ------------------------------------------------------------------------

def test_index_row_basics(rows):
    alan = rows["Alan10"]
    assert (alan["gender"], alan["age_at_reference"], alan["alive"]) == ("male", 30, True)
    assert alan["encounter_count"] == 5
    assert (alan["first_encounter"], alan["last_encounter"]) == ("2026-01-10", "2026-05-10")
    assert alan["size_bytes"] == (FIXTURES / alan["file"]).stat().st_size
    assert alan["resource_count"] == sum(alan["resource_counts"].values())


def test_max_clinical_date_excludes_admin_resources(rows):
    alan = rows["Alan10"]
    assert alan["max_clinical_date"] == "2026-05-10"
    assert alan["max_resource_date"] == "2027-05-10"  # EOB billablePeriod.end
    assert alan["max_resource_type"] == "ExplanationOfBenefit"


def test_conditions_deduplicated_with_status(rows):
    conds = {c["code"]: c for c in rows["Alan10"]["conditions"]}
    pharyngitis = conds["195662009"]
    assert (pharyngitis["count"], pharyngitis["active"]) == (2, False)
    assert pharyngitis["last_abatement"] == "2025-03-10"
    assert conds["73595000"]["active"] is True


def test_medication_reference_resolved(rows):
    meds = rows["Alan10"]["medications"]
    assert [(m["code"], m["active"]) for m in meds] == [("313782", True)]


def test_practitioner_display_not_overwritten_by_eob(rows):
    assert rows["Alan10"]["practitioner_refs"] == {"9000000002": "cat3 day3"}


def test_runs_matched_by_npi_and_name(rows):
    # Cara's NPI 9000000001 exists in both runs, but only run 222 has it as "Bob2 Kim2".
    assert {k: r["consistent_runs"] for k, r in rows.items()} == {
        "Alan10": ["222"], "Beth20": ["222"], "Cara30": ["222"]}


def test_consistent_runs_unit():
    names = {"111": {"1": "ann lee"}, "222": {"1": "bob kim", "2": "cat day"}}
    assert bpi.consistent_runs({"1": "ann lee"}, names) == ["111"]
    assert bpi.consistent_runs({"1": "bob kim", "2": "cat day"}, names) == ["222"]
    assert bpi.consistent_runs({"1": "someone else"}, names) == []
    assert bpi.consistent_runs({}, names) == ["111", "222"]


def test_support_bundles_indexed_separately(index_dir):
    lines = (index_dir / "support_bundles.jsonl").read_text(encoding="utf-8").splitlines()
    support = sorted((r["kind"], r["run_seed"], r["bundle_type"], r["conditional_create"])
                     for r in map(json.loads, lines))
    assert support == [("hospital", "111", "batch", True), ("hospital", "222", "batch", True),
                       ("practitioner", "111", "batch", True), ("practitioner", "222", "batch", True)]


# --- curate_patients ----------------------------------------------------------------------------

def test_curate_end_to_end(index_dir, capsys):
    assert cp.main(["--index-dir", str(index_dir), "--run", "222", "--clean", "8"]) == 0
    lines = [ln for ln in (index_dir / "curated.txt").read_text(encoding="utf-8").splitlines()
             if not ln.startswith("#")]
    picked = {r["file"].split("_")[0]: (r["category"], r["flags"])
              for r in csv.DictReader(lines, delimiter="\t")}
    assert picked == {
        "Alan10": ("clean", "-"),
        "Cara30": ("clean", "seizure_or_concussion_history"),  # eligible as clean, but flagged
        "Beth20": ("rheumatoid_arthritis", "-"),
    }
    assert (index_dir / "confounder_matches.txt").exists()
    assert "Random clean patients" in capsys.readouterr().out


def test_old_immunosuppressant_outside_window(rows):
    groups, _ = cp.load_config()
    # Beth's methotrexate was last prescribed in 2020, outside the 730-day window.
    assert set(cp.match_groups(rows["Beth20"], groups)) == {"rheumatoid_arthritis"}


@pytest.mark.parametrize("row, reason", [
    (_row(alive=False), "deceased"),
    (_row(age_at_reference=17), "age outside 18-70"),
    (_row(age_at_reference=71), "age outside 18-70"),
    (_row(consistent_runs=["111"]), "not consistent with run 222"),
    (_row(encounter_count=4), "fewer than 5 encounters"),
    (_row(last_encounter="2024-10-01"), "no encounter in the last 2 years"),
    (_row(), None),
])
def test_eligibility(row, reason):
    assert cp.eligible(row, "222") == reason


@pytest.mark.parametrize("row, expected", [
    (_row(conditions=[_item("Awaiting transplantation of kidney (situation)")]), set()),
    (_row(conditions=[_item("History of renal transplant (situation)")]), {"immunosuppressant"}),
    (_row(procedures=[_item("Transplant of lung (procedure)", last_date="2010-01-01")]),
     {"immunosuppressant"}),
    (_row(procedures=[_item("Referral to spinal surgery service (procedure)")]), {"existing_spine"}),
    (_row(procedures=[_item("Plain X-ray of spine and pelvis (procedure)")]), {"existing_spine"}),
    (_row(conditions=[_item("Chronic low back pain (finding)")]), {"existing_spine"}),
    (_row(conditions=[_item("Concussion with no loss of consciousness (disorder)")]), set()),
    (_row(medications=[_item("predniSONE 5 MG Oral Tablet", active=False,
                             last_authored="2026-01-01")]), {"systemic_steroid"}),
    (_row(medications=[_item("predniSONE 5 MG Oral Tablet", active=False,
                             last_authored="2024-01-01")]), set()),
])
def test_confounder_matching(row, expected):
    groups, _ = cp.load_config()
    assert set(cp.match_groups(row, groups)) == expected


def test_concussion_is_flagged_not_excluded():
    groups, flags = cp.load_config()
    row = _row(conditions=[_item("Concussion injury of brain (disorder)")])
    assert not cp.match_groups(row, groups)
    assert set(cp.match_groups(row, flags)) == {"seizure_or_concussion_history"}
