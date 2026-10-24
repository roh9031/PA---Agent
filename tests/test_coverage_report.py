import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

from scripts import coverage_report as cr
from scripts import new_spec as ns

ROOT = pathlib.Path(__file__).resolve().parent.parent
REQ = json.loads(cr.REQUIREMENTS.read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))


def load(case_id: str) -> dict:
    return json.loads((ROOT / "data" / "scenarios" / f"{case_id}.json").read_text(encoding="utf-8"))


def test_committed_specs_have_no_tag_errors():
    assert [e for s in cr.load_specs() for e in cr.tag_errors(s, REQ)] == []


@pytest.mark.parametrize("tags, ok", [
    (["pathway:C1", "outcome:APPROVED"], True),
    (["pathway:C10", "outcome:DENIED", "boundary:trauma_90_days", "trap:negation", "source:both"], True),
    (["pathway:C11", "outcome:APPROVED"], False),
    (["pathway:C1", "outcome:approved"], False),
    (["gate:payer", "outcome:DENIED"], False),
    (["source:hl7", "outcome:DENIED"], False),
    (["outcome:DENIED"], False),  # minItems 2: an outcome plus what is tested
])
def test_tag_syntax(tags, ok):
    s = load("mri-0001") | {"tags": tags}
    assert (not list(Draft202012Validator(SCHEMA).iter_errors(s))) is ok


def test_outcome_tag_must_match_answer_key():
    s = load("mri-0001") | {"tags": ["pathway:C1", "outcome:DENIED"]}
    assert any("answer key says APPROVED" in e for e in cr.tag_errors(s, REQ))


def test_pathway_tag_must_match_criterion_result():
    s = load("mri-0004") | {"tags": ["pathway:C1", "outcome:APPROVED"]}  # approved via C2, not C1
    assert any("pathway:C1 on a APPROVED spec, but C1 is NOT_MET" in e for e in cr.tag_errors(s, REQ))


def test_gate_tag_must_match_denial_reason():
    s = load("mri-0002") | {"tags": ["gate:orderer", "outcome:DENIED"]}  # denied on criteria
    assert any("denial reason is criteria_not_met" in e for e in cr.tag_errors(s, REQ))


def test_gate_decided_spec_does_not_judge_pathway_tag():
    s = load("mri-0005") | {"tags": ["gate:orderer", "pathway:C1", "outcome:DENIED"]}
    assert cr.tag_errors(s, REQ) == []  # C1 is MET, but the orderer gate decided the outcome


def test_unknown_boundary_and_trap_names():
    s = load("mri-0002") | {"tags": ["pathway:C1", "outcome:DENIED", "boundary:duration_7_weeks",
                                     "trap:sarcasm"]}
    errors = cr.tag_errors(s, REQ)
    assert any("unknown boundary 'duration_7_weeks'" in e for e in errors)
    assert any("unknown trap 'sarcasm'" in e for e in errors)


def _unassigned(case_id: str, tags: list[str], lo: int = 40, hi: int = 55) -> dict:
    s = {k: v for k, v in load(case_id).items() if k != "expected"} | {"tags": tags,
                                                                         "mri_request_date": None}
    s["base_patient"] = s["base_patient"] | {"age_range": {"min": lo, "max": hi},
                                             "age_at_request": None, "patient_file": None}
    return s


def test_unassigned_spec_checked_against_preview():
    assert cr.tag_errors(_unassigned("mri-0001", ["pathway:C1", "outcome:APPROVED"]), REQ) == []
    wrong = _unassigned("mri-0001", ["pathway:C1", "outcome:DENIED"])
    assert any("answer key says APPROVED" in e for e in cr.tag_errors(wrong, REQ))


def test_unassigned_spec_with_unpreviewable_age_range():
    s = _unassigned("mri-0001", ["pathway:C1", "outcome:APPROVED"], lo=12, hi=20)
    assert any("cannot preview the answer key" in e for e in cr.tag_errors(s, REQ))


def _spec(case_id, tags, split="test"):
    return {"case_id": case_id, "split": split, "tags": tags}


def test_boundary_needs_both_sides():
    one_side = [_spec("a", ["boundary:trauma_90_days", "outcome:APPROVED"])]
    assert "boundary:trauma_90_days on both sides (only APPROVED)" in cr.coverage(one_side, REQ)["gaps"]
    both = one_side + [_spec("b", ["boundary:trauma_90_days", "outcome:DENIED"])]
    assert not any(g.startswith("boundary:trauma_90_days") for g in cr.coverage(both, REQ)["gaps"])


def test_pathway_cells_and_needs_info_only_where_allowed():
    cov = cr.coverage([_spec("a", ["pathway:C2", "outcome:APPROVED"])], REQ)
    assert "pathway:C2 x outcome:DENIED" in cov["gaps"]
    assert "pathway:C2 x outcome:NEEDS_INFO" not in cov["gaps"]  # not a required cell
    assert "pathway:C1 x outcome:NEEDS_INFO" in cov["gaps"]


def test_dev_share_gap():
    specs = [_spec(f"s{i}", ["pathway:C1", "outcome:APPROVED"], "dev" if i < 2 else "test")
             for i in range(10)]
    assert not any(g.startswith("dev share") for g in cr.coverage(specs, REQ)["gaps"])  # 20%
    assert "dev share 100% outside 15%-25%" in cr.coverage(specs[:2], REQ)["gaps"]


def test_report_runs_on_committed_specs(capsys):
    assert cr.main([]) == 0
    out = capsys.readouterr().out
    assert "Required combinations with zero specs" in out and "Tag errors" in out


# --- new_spec.py ---------------------------------------------------------------------------------

def test_new_spec_resets_inherited_fields():
    spec = ns.new_spec(load("mri-0001"), "mri-1001", "test")
    assert spec["case_id"] == "mri-1001" and spec["seed"] == 1001 and spec["split"] == "test"
    assert "expected" not in spec and spec["tags"] == [] and spec["mri_request_date"] is None
    assert spec["base_patient"]["patient_file"] is None
    assert spec["base_patient"]["age_at_request"] is None
    assert spec["episode"] == load("mri-0001")["episode"]  # the story itself is kept


def test_new_spec_cli(tmp_path):
    (tmp_path / "mri-0001.json").write_text(json.dumps(load("mri-0001")), encoding="utf-8")
    assert ns.main(["mri-0001", "mri-1001", "--dev", "--scenarios", str(tmp_path)]) == 0
    created = json.loads((tmp_path / "mri-1001.json").read_text(encoding="utf-8"))
    assert created["split"] == "dev"
    with pytest.raises(SystemExit, match="already exists"):
        ns.main(["mri-0001", "mri-1001", "--scenarios", str(tmp_path)])
    with pytest.raises(SystemExit, match="not a case ID"):
        ns.main(["mri-0001", "1001", "--scenarios", str(tmp_path)])


def test_age_gate_not_required_in_v1():
    assert "age" not in REQ["gate_outcomes"] and "age_13" not in REQ["boundaries"]
    cov = cr.coverage([], REQ)
    assert not any("age" in g for g in cov["gaps"])
