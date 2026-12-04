import ast
import copy
import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

from data.generators import ground_truth as gt
from data.generators.ground_truth import (
    INSUFFICIENT,
    MET,
    NOT_MET,
    GroundTruthConfig,
    compute_expected,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "data" / "scenarios"
SCHEMA = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
SPEC_FILES = sorted(SCENARIOS.glob("mri-*.json"))


def load(case_id: str) -> dict:
    return json.loads((SCENARIOS / f"{case_id}.json").read_text(encoding="utf-8"))


@pytest.fixture
def approved() -> dict:
    """mri-0001 without its stored labels: a clean C1 approval to mutate in edge-case tests."""
    spec = load("mri-0001")
    spec.pop("expected")
    return spec


# --- sample specs -------------------------------------------------------------------------------

@pytest.mark.parametrize("case_id, decision, reason", [
    ("mri-0001", "APPROVED", None),
    ("mri-0002", "DENIED", "criteria_not_met"),
    ("mri-0003", "NEEDS_INFO", None),
    ("mri-0004", "APPROVED", None),
    ("mri-0005", "DENIED", "administrative_orderer_not_eligible"),
    ("mri-0006", "DENIED", "criteria_not_met"),
    ("mri-0007", "APPROVED", None),
    ("mri-0008", "NEEDS_INFO", None),
])
def test_sample_spec_decisions(case_id, decision, reason):
    exp = compute_expected(load(case_id))
    assert (exp["expected_decision"], exp["denial_reason"]) == (decision, reason)


@pytest.mark.parametrize("path", SPEC_FILES, ids=lambda p: p.stem)
def test_spec_validates_against_schema(path):
    errors = list(Draft202012Validator(SCHEMA).iter_errors(json.loads(path.read_text("utf-8"))))
    assert not errors, [e.message for e in errors]


@pytest.mark.parametrize("path", SPEC_FILES, ids=lambda p: p.stem)
def test_stored_expected_matches_computed(path):
    # Stored labels must never be hand-edited; regenerate with `python -m data.generators.ground_truth --write`.
    # A spec merged from an author's PR is unassigned and has no `expected` until P1 assigns it.
    spec = json.loads(path.read_text("utf-8"))
    assigned = bool(spec["base_patient"]["patient_file"])
    assert ("expected" in spec) == assigned, "assigned specs need expected; unassigned specs must not"
    if assigned:
        assert spec["expected"] == compute_expected(spec)


def test_red_flag_case_reports_c1_not_met_and_c2_met():
    crit = compute_expected(load("mri-0004"))["criteria_results"]
    assert crit["C1"] == NOT_MET and crit["C2"] == MET


# --- gates --------------------------------------------------------------------------------------

@pytest.mark.parametrize("cred", ["DC", "NP", "PA"])
def test_ineligible_orderer_denied_even_when_criteria_met(approved, cred):
    approved["order"]["orderer_credential"] = cred
    exp = compute_expected(approved)
    assert exp["criteria_results"]["C1"] == MET
    assert exp["expected_decision"] == "DENIED"
    assert exp["denial_reason"] == "administrative_orderer_not_eligible"


def test_gate_overrides_red_flag(approved):
    approved["order"]["orderer_credential"] = "NP"
    approved["findings"] = [{"finding": "cauda_equina_syndrome", "days_before_request": 0}]
    exp = compute_expected(approved)
    assert exp["criteria_results"]["C2"] == MET
    assert exp["expected_decision"] == "DENIED"


@pytest.mark.parametrize("cred", ["MD", "DO"])
def test_md_and_do_pass_orderer_gate(approved, cred):
    approved["order"]["orderer_credential"] = cred
    assert compute_expected(approved)["gates"]["orderer"] == MET


def test_unassigned_age_is_rejected(approved):
    approved["base_patient"]["age_at_request"] = None
    with pytest.raises(ValueError, match="run data.generators.select_base_patients"):
        compute_expected(approved)


@pytest.mark.parametrize("age, gate", [(12, NOT_MET), (13, MET)])
def test_age_gate_boundary(approved, age, gate):
    approved["base_patient"]["age_at_request"] = age
    exp = compute_expected(approved)
    assert exp["gates"]["age"] == gate
    if gate == NOT_MET:
        assert exp["denial_reason"] == "administrative_age_not_eligible"


# --- criterion 1 --------------------------------------------------------------------------------

@pytest.mark.parametrize("onset, result", [(42, NOT_MET), (43, MET)])
def test_duration_must_exceed_six_weeks(approved, onset, result):
    approved["episode"]["onset_days_before_request"] = onset
    assert compute_expected(approved)["c1_components"]["duration"] == result


def test_improving_symptoms_fail_c1(approved):
    approved["episode"]["symptom_course"] = "improving"
    exp = compute_expected(approved)
    assert exp["criteria_results"]["C1"] == NOT_MET
    assert exp["expected_decision"] == "DENIED"


def test_treatment_shorter_than_six_weeks_fails(approved):
    approved["medication_trials"] = [{"name": "naproxen", "start_days_before_request": 30,
                                      "end_days_before_request": 5, "outcome": "no_relief"}]
    approved["rehab_courses"][0]["visits_days_before_request"] = [28, 21, 14]
    assert compute_expected(approved)["c1_components"]["treatment_6_weeks"] == NOT_MET


def test_missing_discharge_summary_strict_is_needs_info(approved):
    approved["rehab_courses"][0]["discharge_summary"] = False
    exp = compute_expected(approved)
    assert exp["c1_components"]["1a_rehab"] == INSUFFICIENT
    assert exp["expected_decision"] == "NEEDS_INFO"


def test_missing_discharge_summary_lenient_is_met(approved):
    approved["rehab_courses"][0]["discharge_summary"] = False
    exp = compute_expected(approved, GroundTruthConfig(require_discharge_summary=False))
    assert exp["c1_components"]["1a_rehab"] == MET
    assert exp["config"] == {"require_discharge_summary": False, "require_named_pt_facility": False}


@pytest.mark.parametrize("strict", [True, False])
def test_fewer_than_three_visits_not_met_even_with_discharge_summary(approved, strict):
    approved["rehab_courses"][0]["visits_days_before_request"] = [60, 53]
    exp = compute_expected(approved, GroundTruthConfig(require_discharge_summary=strict))
    # Strict: < 3 sessions fails outright. Lenient: a discharge summary alone satisfies 1(a).
    assert exp["c1_components"]["1a_rehab"] == (NOT_MET if strict else MET)


def test_rehab_visits_older_than_six_months_do_not_count(approved):
    approved["rehab_courses"][0]["visits_days_before_request"] = [200, 195, 190, 60, 53]
    assert compute_expected(approved)["c1_components"]["1a_rehab"] == NOT_MET


def test_no_rehab_course_fails_1a(approved):
    approved["rehab_courses"] = []
    assert compute_expected(approved)["c1_components"]["1a_rehab"] == NOT_MET


NAMED_FACILITY = GroundTruthConfig(require_named_pt_facility=True)


@pytest.mark.parametrize("facility", ["cospt_back_neck", "tmh_outpatient_rehab", "other_pt_clinic", None])
def test_facility_ignored_by_default(approved, facility):
    approved["rehab_courses"][0].pop("facility", None)
    if facility:
        approved["rehab_courses"][0]["facility"] = facility
    exp = compute_expected(approved)
    assert exp["config"]["require_named_pt_facility"] is False
    assert exp["c1_components"]["1a_rehab"] == MET


@pytest.mark.parametrize("facility, result, decision", [
    ("cospt_back_neck", MET, "APPROVED"),
    ("tmh_outpatient_rehab", MET, "APPROVED"),
    ("other_pt_clinic", NOT_MET, "DENIED"),
    (None, INSUFFICIENT, "NEEDS_INFO"),  # facility not documented: fixable gap
])
def test_named_facility_required(approved, facility, result, decision):
    approved["rehab_courses"][0].pop("facility", None)
    if facility:
        approved["rehab_courses"][0]["facility"] = facility
    exp = compute_expected(approved, NAMED_FACILITY)
    assert exp["c1_components"]["1a_rehab"] == result
    assert exp["expected_decision"] == decision


def test_named_facility_flag_does_not_restrict_chiropractic(approved):
    approved["rehab_courses"][0]["kind"] = "chiropractic"
    approved["rehab_courses"][0].pop("facility", None)
    assert compute_expected(approved, NAMED_FACILITY)["c1_components"]["1a_rehab"] == MET


def test_named_facility_any_qualifying_course_counts(approved):
    other = copy.deepcopy(approved["rehab_courses"][0]) | {"facility": "other_pt_clinic"}
    named = copy.deepcopy(other) | {"facility": "cospt_back_neck"}
    approved["rehab_courses"] = [other, named]
    assert compute_expected(approved, NAMED_FACILITY)["c1_components"]["1a_rehab"] == MET


def test_both_flags_strict_non_named_clinic_outranks_missing_summary(approved):
    approved["rehab_courses"][0] |= {"facility": "other_pt_clinic", "discharge_summary": False}
    cfg = GroundTruthConfig(require_discharge_summary=True, require_named_pt_facility=True)
    assert compute_expected(approved, cfg)["c1_components"]["1a_rehab"] == NOT_MET


def test_ineligible_evaluator_fails_1b(approved):
    approved["evaluations"] = [{"specialty": "physiatry", "days_before_request": 30}]
    assert compute_expected(approved)["c1_components"]["1b_evaluation"] == NOT_MET


def test_undocumented_medication_response_is_insufficient(approved):
    for med in approved["medication_trials"]:
        med["outcome"] = "undocumented"
    exp = compute_expected(approved)
    assert exp["c1_components"]["1c_medication"] == INSUFFICIENT
    assert exp["expected_decision"] == "NEEDS_INFO"


def test_no_functional_impact_fails_1d(approved):
    approved["episode"]["adl_interference"] = []
    approved["episode"]["activity_modification"] = []
    assert compute_expected(approved)["c1_components"]["1d_function"] == NOT_MET


def test_not_met_outranks_insufficient_within_c1(approved):
    approved["episode"]["onset_days_before_request"] = 30
    approved["rehab_courses"][0]["discharge_summary"] = False
    exp = compute_expected(approved)
    assert exp["criteria_results"]["C1"] == NOT_MET
    assert exp["expected_decision"] == "DENIED"


# --- criteria 2-10 ------------------------------------------------------------------------------

def _red_flag_only(spec: dict, findings: list[dict], **episode) -> dict:
    spec["episode"]["onset_days_before_request"] = 10  # C1 fails on duration
    spec["episode"].update(episode)
    spec["findings"] = findings
    return compute_expected(spec)


@pytest.mark.parametrize("grade, result", [(2, MET), (3, MET), (4, NOT_MET)])
def test_muscle_weakness_threshold(approved, grade, result):
    exp = _red_flag_only(approved, [{"finding": "muscle_weakness", "days_before_request": 0,
                                     "value": grade}])
    assert exp["criteria_results"]["C2"] == result


def test_antalgic_gait_case_not_approved_via_c2():
    exp = compute_expected(load("mri-0006"))
    assert exp["criteria_results"]["C2"] == NOT_MET
    assert exp["expected_decision"] != "APPROVED"
    assert any("antalgic" in line for line in exp["explanation"])


def test_antalgic_gait_alone_does_not_meet_c2(approved):
    exp = _red_flag_only(approved, [{"finding": "antalgic_gait", "days_before_request": 0}])
    assert exp["criteria_results"]["C2"] == NOT_MET
    assert exp["expected_decision"] == "DENIED"


def test_neurological_gait_meets_c2_even_alongside_antalgic(approved):
    exp = _red_flag_only(approved, [
        {"finding": "antalgic_gait", "days_before_request": 0},
        {"finding": "gait_abnormality", "days_before_request": 0, "detail": "steppage_foot_drop"},
    ])
    assert exp["criteria_results"]["C2"] == MET


def test_detail_is_ignored_by_ground_truth(approved):
    approved["findings"] = [{"finding": "pathologic_reflexes", "days_before_request": 0}]
    without = compute_expected(approved)
    approved["findings"][0]["detail"] = "babinski"
    assert compute_expected(approved) == without


@pytest.mark.parametrize("days, result", [(90, MET), (91, NOT_MET)])
def test_trauma_within_three_months(approved, days, result):
    exp = _red_flag_only(approved, [{"finding": "lumbar_trauma", "days_before_request": days}])
    assert exp["criteria_results"]["C5"] == result


def test_malignancy_needs_concern_and_support(approved):
    support = {"finding": "cancer_history", "days_before_request": 0}
    concern = {"finding": "suspected_malignancy", "days_before_request": 0}
    assert _red_flag_only(approved, [support])["criteria_results"]["C3"] == NOT_MET
    assert _red_flag_only(approved, [concern])["criteria_results"]["C3"] == NOT_MET
    assert _red_flag_only(approved, [concern, support])["criteria_results"]["C3"] == MET


def test_infection_needs_suspicion_and_support(approved):
    fever = {"finding": "fever", "days_before_request": 0}
    suspicion = {"finding": "suspected_spinal_infection", "days_before_request": 0}
    assert _red_flag_only(approved, [fever])["criteria_results"]["C6"] == NOT_MET
    assert _red_flag_only(approved, [suspicion, fever])["criteria_results"]["C6"] == MET


@pytest.mark.parametrize("surgery_days, result", [(300, MET), (400, NOT_MET)])
def test_postop_new_symptoms_window(approved, surgery_days, result):
    exp = _red_flag_only(approved, [
        {"finding": "prior_lumbar_surgery", "days_before_request": surgery_days},
        {"finding": "significant_new_postop_symptoms", "days_before_request": 5},
    ])
    assert exp["criteria_results"]["C7"] == result


@pytest.mark.parametrize("score, result", [(4, NOT_MET), (5, MET)])
def test_spondylolisthesis_pain_threshold_uses_latest_score(approved, score, result):
    exp = _red_flag_only(
        approved,
        [{"finding": "radiologic_spondylolysis_or_spondylolisthesis", "days_before_request": 20}],
        pain_scores=[{"days_before_request": 30, "score": 9},
                     {"days_before_request": 1, "score": score}],
    )
    assert exp["criteria_results"]["C8"] == result


def test_stenosis_needs_claudication_and_one_feature(approved):
    stenosis = {"finding": "radiologic_spinal_stenosis", "days_before_request": 20}
    claud = {"finding": "neurogenic_claudication", "days_before_request": 5}
    romberg = {"finding": "wide_based_gait_or_abnormal_romberg", "days_before_request": 5}
    assert _red_flag_only(approved, [stenosis, claud])["criteria_results"]["C9"] == NOT_MET
    assert _red_flag_only(approved, [stenosis, claud, romberg])["criteria_results"]["C9"] == MET


@pytest.mark.parametrize("finding, cid", [
    ("immunosuppression", "C4"),
    ("pagets_disease", "C10"),
])
def test_single_finding_criteria(approved, finding, cid):
    exp = _red_flag_only(approved, [{"finding": finding, "days_before_request": 0}])
    assert exp["criteria_results"][cid] == MET
    assert exp["expected_decision"] == "APPROVED"


# --- finding detail schema ----------------------------------------------------------------------

def _schema_errors(spec: dict, finding: dict) -> list[str]:
    spec["findings"] = [finding]
    return [e.message for e in Draft202012Validator(SCHEMA).iter_errors(spec)]


@pytest.mark.parametrize("finding", [
    {"finding": "pathologic_reflexes", "days_before_request": 0, "detail": "hoffmann"},
    {"finding": "pathologic_reflexes", "days_before_request": 0},  # detail is optional
    {"finding": "gait_abnormality", "days_before_request": 0, "detail": "ataxic"},
    {"finding": "muscle_weakness", "days_before_request": 0, "value": 3,
     "detail": "ankle_dorsiflexion"},
    {"finding": "antalgic_gait", "days_before_request": 0},
])
def test_schema_accepts_valid_detail(approved, finding):
    assert not _schema_errors(approved, finding)


@pytest.mark.parametrize("finding", [
    {"finding": "gait_abnormality", "days_before_request": 0, "detail": "antalgic"},
    {"finding": "gait_abnormality", "days_before_request": 0},  # must name a neurological gait
    {"finding": "pathologic_reflexes", "days_before_request": 0, "detail": "ataxic"},
    {"finding": "clonus", "days_before_request": 0, "detail": "ankle"},  # no vocabulary
    {"finding": "antalgic_gait", "days_before_request": 0, "detail": "left"},
])
def test_schema_rejects_invalid_detail(approved, finding):
    assert _schema_errors(approved, finding)


@pytest.mark.parametrize("kind, facility, valid", [
    ("physical_therapy", "cospt_back_neck", True),
    ("physical_therapy", "other_pt_clinic", True),
    ("physical_therapy", "some_gym", False),
    ("chiropractic", "other_pt_clinic", False),  # facility is PT-only
])
def test_schema_rehab_facility(approved, kind, facility, valid):
    approved["rehab_courses"][0] |= {"kind": kind, "facility": facility}
    errors = list(Draft202012Validator(SCHEMA).iter_errors(approved))
    assert (not errors) == valid


# --- integrity ----------------------------------------------------------------------------------

def test_medication_ending_before_start_is_rejected(approved):
    approved["medication_trials"][0]["end_days_before_request"] = 200
    with pytest.raises(ValueError):
        compute_expected(approved)


def test_compute_expected_does_not_mutate_spec(approved):
    before = copy.deepcopy(approved)
    compute_expected(approved)
    assert approved == before


def _imported_modules(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_ground_truth_is_independent_of_agent_policy_engine():
    """The answer key must not share code with what it grades (see module docstring)."""
    gt_imports = _imported_modules(ROOT / "data" / "generators" / "ground_truth.py")
    assert not {m for m in gt_imports if m.split(".")[0] in {"agent", "mcp_servers", "policies"}}
    for pkg in ("agent", "mcp_servers"):
        for py in (ROOT / pkg).rglob("*.py"):
            assert not any("ground_truth" in m for m in _imported_modules(py)), py


# --- ADR 0008: non-neurological urinary symptoms -------------------------------------------------

def test_uti_explained_urinary_symptoms_do_not_meet_c2(approved):
    exp = _red_flag_only(approved, [{"finding": "urinary_symptoms_non_neurologic",
                                     "days_before_request": 0, "detail": "frequency"}])
    assert exp["criteria_results"]["C2"] == NOT_MET
    assert exp["expected_decision"] == "DENIED"
    assert any("ADR 0008" in line for line in exp["explanation"])


def test_neurological_urinary_finding_still_meets_c2(approved):
    exp = _red_flag_only(approved, [
        {"finding": "urinary_symptoms_non_neurologic", "days_before_request": 5},
        {"finding": "urinary_urgency_frequency_retention_or_overflow", "days_before_request": 0,
         "detail": "retention"},
    ])
    assert exp["criteria_results"]["C2"] == MET


# --- ADR 0010: explained weight loss -------------------------------------------------------------

def test_explained_weight_loss_does_not_meet_c3(approved):
    suspicion = {"finding": "suspected_malignancy", "days_before_request": 0}
    exp = _red_flag_only(approved, [suspicion, {"finding": "weight_loss_explained",
                                                "days_before_request": 0,
                                                "detail": "intentional_diet"}], pain_type="axial")
    assert exp["criteria_results"]["C3"] == NOT_MET
    assert exp["expected_decision"] == "DENIED"
    assert any("ADR 0010" in line for line in exp["explanation"])
    exp = _red_flag_only(approved, [suspicion, {"finding": "unexplained_weight_loss",
                                                "days_before_request": 0}], pain_type="axial")
    assert exp["criteria_results"]["C3"] == MET


# --- preview mode --------------------------------------------------------------------------------

def _unassigned(spec: dict, lo: int, hi: int) -> dict:
    s = copy.deepcopy(spec)
    s["base_patient"] |= {"age_range": {"min": lo, "max": hi}, "age_at_request": None,
                          "patient_file": None}
    s["mri_request_date"] = None
    return s


def test_preview_matches_assigned_labels(approved):
    preview = gt.preview_expected(_unassigned(approved, 40, 55))
    assigned = gt.compute_expected(approved)
    assert preview["preview"] is True
    for key in ("gates", "criteria_results", "c1_components", "expected_decision", "denial_reason"):
        assert preview[key] == assigned[key]
    assert preview["explanation"][0].startswith("Gate age: range 40-55 y, patient not assigned yet")


def test_preview_refuses_range_crossing_13(approved):
    with pytest.raises(ValueError, match="crosses 13"):
        gt.preview_expected(_unassigned(approved, 12, 14))


def test_preview_range_wholly_below_13_fails_age_gate(approved):
    exp = gt.preview_expected(_unassigned(approved, 10, 12))
    assert exp["denial_reason"] == "administrative_age_not_eligible"


def test_preview_is_never_written_and_is_exclusive_with_write(approved, tmp_path):
    path = tmp_path / "mri-1001.json"
    text = json.dumps(_unassigned(approved, 40, 55) | {"case_id": "mri-1001"})
    path.write_text(text, encoding="utf-8")
    assert gt.main(["--preview", str(path)]) == 0
    assert path.read_text(encoding="utf-8") == text
    with pytest.raises(SystemExit):
        gt.main(["--preview", "--write", str(path)])
    assert gt.main([str(path)]) == 1  # normal mode refuses an unassigned spec


def test_normal_mode_still_refuses_unassigned(approved, tmp_path):
    with pytest.raises(ValueError, match="age_at_request is unassigned"):
        gt.compute_expected(_unassigned(approved, 40, 55))


def test_preview_key_rejected_by_schema(approved):
    s = copy.deepcopy(approved)
    s["expected"] = gt.preview_expected(s)
    assert list(Draft202012Validator(SCHEMA).iter_errors(s))


# --- ADR 0009: conflicting documentation ---------------------------------------------------------

def _with_conflict(spec: dict, **conflict) -> dict:
    s = copy.deepcopy(spec)
    s["documentation"]["conflicts"] = s["documentation"].get("conflicts", []) + [conflict]
    return s


def _care_from_day_42(spec: dict) -> dict:
    """The approved spec with all care inside the last 42 days (span exactly 42, C1 still met)."""
    s = copy.deepcopy(spec)
    s["evaluations"][0]["days_before_request"] = 42
    s["medication_trials"][0].update(start_days_before_request=42, end_days_before_request=0)
    s["medication_trials"][1].update(start_days_before_request=30, end_days_before_request=10)
    s["rehab_courses"][0]["visits_days_before_request"] = [40, 34, 27, 20, 13, 6]
    return s


def test_onset_conflict_across_threshold_is_insufficient(approved):
    # 42 d does not postdate care (which starts 42 d before the request), so it is plausible
    s = _with_conflict(_care_from_day_42(approved), fact="onset_days_before_request",
                       values=[98, 42])
    exp = compute_expected(s)
    assert exp["c1_components"]["duration"] == INSUFFICIENT
    assert exp["criteria_results"]["C1"] == INSUFFICIENT
    assert exp["expected_decision"] == "NEEDS_INFO"
    assert exp["flags"] == ["conflicting_evidence:onset_days_before_request"]


def test_onset_after_documented_care_is_resolvable(approved):
    # care starts 95 d before the request, so an onset 28 d ago is a charting error (ADR 0009)
    exp = compute_expected(_with_conflict(approved, fact="onset_days_before_request",
                                          values=[98, 28]))
    assert exp["c1_components"]["duration"] == MET
    assert exp["expected_decision"] == "APPROVED"
    assert exp["flags"] == ["conflicting_evidence:onset_days_before_request"]
    assert any("28 postdates documented care from 95 d" in line for line in exp["explanation"])


@pytest.mark.parametrize("kind", ["evaluation", "medication", "rehab"])
def test_each_kind_of_care_rules_out_a_later_onset(approved, kind):
    s = _care_from_day_42(approved)
    if kind == "evaluation":
        s["evaluations"].append({"specialty": "pcp", "days_before_request": 60})
    elif kind == "medication":
        s["medication_trials"][1]["start_days_before_request"] = 60
    else:
        s["rehab_courses"][0]["visits_days_before_request"].insert(0, 60)
    exp = compute_expected(_with_conflict(s, fact="onset_days_before_request", values=[98, 42]))
    assert exp["c1_components"]["duration"] == MET


def test_spec_onset_after_care_is_rejected(approved):
    s = _with_conflict(approved, fact="onset_days_before_request", values=[98, 28])
    s["episode"]["onset_days_before_request"] = 28
    with pytest.raises(ValueError, match="postdates documented care"):
        compute_expected(s)


def test_conflict_with_same_result_is_flagged_only(approved):
    s = _with_conflict(approved, fact="onset_days_before_request", values=[98, 60])
    exp = compute_expected(s)
    assert exp["expected_decision"] == "APPROVED" and exp["c1_components"]["duration"] == MET
    assert exp["flags"] == ["conflicting_evidence:onset_days_before_request"]
    assert any("flagged only" in line for line in exp["explanation"])


@pytest.mark.parametrize("values, result", [([6, 4], MET), ([6, 2], INSUFFICIENT)])
def test_visit_count_conflict(approved, values, result):
    exp = compute_expected(_with_conflict(approved, fact="rehab_visit_count", course=0,
                                          values=values))
    assert exp["c1_components"]["1a_rehab"] == result
    assert exp["flags"] == ["conflicting_evidence:rehab_visit_count:0"]


def test_unquantified_visits_are_insufficient(approved):
    exp = compute_expected(_with_conflict(approved, fact="rehab_visits_unquantified", course=0))
    assert exp["c1_components"]["1a_rehab"] == INSUFFICIENT
    assert exp["expected_decision"] == "NEEDS_INFO"
    assert exp["flags"] == ["conflicting_evidence:rehab_visits_unquantified:0"]


def test_medication_conflict_affects_1c_only(approved):
    for m in approved["medication_trials"][1:]:
        m["outcome"] = "undocumented"  # only trial 0 documents a response
    exp = compute_expected(_with_conflict(approved, fact="medication_outcome", trial=0,
                                          values=["partial", "undocumented"]))
    assert exp["c1_components"]["1c_medication"] == INSUFFICIENT
    assert exp["c1_components"]["failed_to_improve"] == MET  # not touched
    relief = compute_expected(_with_conflict(approved, fact="medication_outcome", trial=0,
                                             values=["partial", "relief"]))
    assert relief["c1_components"]["1c_medication"] == MET  # documented either way
    assert relief["expected_decision"] == "APPROVED"
    assert relief["flags"] == ["conflicting_evidence:medication_outcome:0"]


def test_c2_finding_conflict_is_insufficient(approved):
    s = copy.deepcopy(approved)
    s["episode"]["onset_days_before_request"] = 10  # C1 fails on duration
    s["findings"] = [{"finding": "saddle_anesthesia", "days_before_request": 0}]
    exp = compute_expected(_with_conflict(s, fact="finding_present", finding="saddle_anesthesia",
                                          values=[True, False]))
    assert exp["criteria_results"]["C2"] == INSUFFICIENT
    assert exp["expected_decision"] == "NEEDS_INFO"
    assert exp["flags"] == ["conflicting_evidence:finding_present:saddle_anesthesia"]


def test_c2_conflict_does_not_override_another_met_finding(approved):
    s = copy.deepcopy(approved)
    s["episode"]["onset_days_before_request"] = 10
    s["findings"] = [{"finding": "saddle_anesthesia", "days_before_request": 0},
                     {"finding": "clonus", "days_before_request": 0}]
    exp = compute_expected(_with_conflict(s, fact="finding_present", finding="saddle_anesthesia",
                                          values=[True, False]))
    assert exp["criteria_results"]["C2"] == MET  # clonus meets C2 either way: flagged only


@pytest.mark.parametrize("conflict, message", [
    ({"fact": "onset_days_before_request", "values": [50, 28]}, "must be one of"),
    ({"fact": "rehab_visit_count", "course": 3, "values": [6, 4]}, "does not exist"),
    ({"fact": "medication_outcome", "trial": 9, "values": ["relief", "partial"]}, "does not exist"),
    ({"fact": "finding_present", "finding": "radiologic_spinal_stenosis", "values": [True, False]},
     "only C2 findings"),
])
def test_invalid_conflicts_rejected(approved, conflict, message):
    with pytest.raises(ValueError, match=message):
        compute_expected(_with_conflict(approved, **conflict))


def test_conflicts_never_change_unaffected_specs():
    for p in SPEC_FILES:
        s = json.loads(p.read_text("utf-8"))
        if "expected" in s and not s["documentation"].get("conflicts"):
            # other flags (a non-billable order code, ground truth 1.6) are not conflicts
            assert not [f for f in s["expected"]["flags"]
                        if f.startswith("conflicting_evidence:")], s["case_id"]


def test_mri_0007_onset_conflict_is_resolvable_and_flagged():
    exp = gt.preview_expected(load("mri-0007"))
    assert exp["expected_decision"] == "APPROVED"
    assert exp["c1_components"]["duration"] == MET
    assert exp["flags"] == ["conflicting_evidence:onset_days_before_request"]


def test_mri_0008_visit_count_conflict_needs_info():
    exp = gt.preview_expected(load("mri-0008"))
    assert exp["expected_decision"] == "NEEDS_INFO"
    assert exp["c1_components"]["1a_rehab"] == INSUFFICIENT
    assert exp["flags"] == ["conflicting_evidence:rehab_visit_count:0"]


def test_a_nonbillable_order_code_is_flagged_without_changing_the_decision():
    spec = load("mri-0001")
    before = gt.compute_expected(spec)
    spec["order"]["diagnosis_codes"] = ["M54.5"]
    after = gt.compute_expected(spec)
    assert "nonbillable_order_code:M54.5" in after["flags"]
    assert after["expected_decision"] == before["expected_decision"]
    spec["order"]["diagnosis_codes"] = ["M54.50"]
    assert not any(f.startswith("nonbillable") for f in gt.compute_expected(spec)["flags"])


def test_mentions_do_not_change_the_answer_key():
    spec = load("mri-0001")
    before = gt.compute_expected(spec)
    spec["documentation"]["mentions"] = [{"mention": "family_history", "topic": "cancer",
                                          "detail": "mother, breast cancer"}]
    assert gt.compute_expected(spec) == before
