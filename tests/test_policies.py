"""Policy encodings: schema, cross-reference integrity, and the readings the ADRs fix."""

import copy
import json
import pathlib

import pytest

from agent.criteria.match import match_fact
from mcp_servers.payer_policy.integrity import (
    PolicyError,
    known_decision_refs,
    load_policy,
    policy_files,
    policy_problems,
    schema_problems,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
MRI = ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json"
EXAMPLE = ROOT / "schemas" / "examples" / "policy.example.json"


@pytest.fixture
def mri():
    return json.loads(MRI.read_text(encoding="utf-8"))


@pytest.fixture
def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _nodes(node):
    yield node
    for key in ("all", "any"):
        for child in node.get(key, []):
            yield from _nodes(child)
    for key in ("when_true", "when_false"):
        if key in node:
            yield from _nodes(node[key])


def _node(policy, node_id):
    roots = [g["rule"] for g in policy["gates"]] + [c["rule"] for c in policy["criteria"]]
    found = [n for r in roots for n in _nodes(r) if n.get("id") == node_id]
    assert len(found) == 1, node_id
    return found[0]


# --- every policy file ------------------------------------------------------------------------

def test_policy_files_are_found():
    assert MRI in policy_files()


@pytest.mark.parametrize("path", policy_files(), ids=lambda p: p.name)
def test_policy_is_schema_valid_and_consistent(path):
    policy = json.loads(path.read_text(encoding="utf-8"))
    assert schema_problems(policy) == []
    assert policy_problems(policy, known_decision_refs()) == []
    assert load_policy(path)["policy_id"] == path.stem


def test_example_is_consistent(example):
    assert policy_problems(example, known_decision_refs()) == []


# --- the MRI lumbar encoding against the PDF and the ADRs --------------------------------------

def test_mri_policy_covers_the_pdf(mri):
    assert mri["applies_to"]["products"] == ["Commercial"]
    assert mri["applies_to"]["prior_auth_required"] is True
    assert [s["code"] for s in mri["applies_to"]["services"]] == ["72148", "72149", "72158"]
    assert mri["source"]["effective_date"] == "2025-12-11"
    assert [c["id"] for c in mri["criteria"]] == [f"C{i}" for i in range(1, 11)]
    logic = mri["decision"]["criteria_logic"]
    assert [c["criterion"] for c in logic["any"]] == [f"C{i}" for i in range(1, 11)]


def test_cpt_displays_match_the_verified_code_table(mri):
    table = json.loads((ROOT / "data" / "generators" / "config" / "verified_codes.json")
                       .read_text(encoding="utf-8"))["cpt"]
    verified = {v["code"]: v["display"] for v in table.values()}
    for service in mri["applies_to"]["services"]:
        assert service["system"] == "http://www.ama-assn.org/go/cpt"
        assert verified[service["code"]] == service["display"]


def test_gates_follow_adr_0005(mri):
    gates = {g["id"]: g for g in mri["gates"]}
    assert gates["G1_age"]["rule"]["value"]["test"] == {"gte": 13}
    assert gates["G1_age"]["on_fail"]["reason"] == "administrative_age_not_eligible"
    assert gates["G2_orderer"]["rule"]["value"] == {"attribute": "orderer", "select": "most_recent",
                                                    "test": {"eq": "md_or_do"}}
    assert gates["G2_orderer"]["on_fail"]["reason"] == "administrative_orderer_not_eligible"
    assert mri["decision"]["criteria_not_met_reason"] == "criteria_not_met"
    assert mri["decision"]["gate_insufficient"] == "NEEDS_INFO"


def test_c1a_readings_follow_adr_0004_and_0006(mri):
    params = mri["parameters"]
    assert params["require_discharge_summary"]["default"] is True
    assert params["require_discharge_summary"]["decision_refs"] == ["ADR 0004"]
    assert params["require_named_pt_facility"]["default"] is False
    assert params["require_named_pt_facility"]["decision_refs"] == ["ADR 0006"]
    strict = _node(mri, "C1.a.strict")
    visits, summary = strict["all"]
    assert visits["value"]["test"] == {"gte": 3} and visits["within_days"] == 183
    # 3+ visits without a summary is a documentation gap (NEEDS_INFO), not a denial.
    assert summary["if_absent"] == "INSUFFICIENT_EVIDENCE"
    assert {leaf["evidence"] for leaf in _node(mri, "C1.a.lenient")["any"]} == {
        "rehab_visit_count", "rehab_discharge_summary"}


def test_c1_windows_and_thresholds(mri):
    duration = _node(mri, "C1.duration")
    assert duration["elapsed_days"]["test"] == {"gt": 42}
    for node_id in ("C1.failed_to_improve", "C1.treatment_6_weeks", "C1.b", "C1.c.trial",
                    "C1.c.response"):
        assert _node(mri, node_id)["within_days"] == 183, node_id
    assert _node(mri, "C1.treatment_6_weeks")["value"]["test"] == {"gte": 42}
    assert _node(mri, "C1.c.response")["if_absent"] == "INSUFFICIENT_EVIDENCE"
    # Physiatry, ED and chiropractic visits are not 1(b) evaluations.
    none = set(mri["evidence_types"]["eligible_evaluation"]["match"]["terms_none"])
    assert {"physiatry", "physical medicine", "emergency", "chiropractic"} <= none


def test_c1_counts_only_care_since_the_onset(mri):
    """Every windowed C1 leaf also requires the fact to be on or after the onset (this episode)."""
    windowed = [n for n in _nodes(mri["criteria"][0]["rule"]) if "within_days" in n]
    assert windowed and all(n.get("since") == {"evidence": "symptom_onset", "attribute": "onset_date"}
                            for n in windowed), [n["id"] for n in windowed if "since" not in n]


def test_conflicts_are_evaluated_per_value_adr_0009(mri):
    assert mri["evaluation"]["conflicting_evidence"] == "evaluate_each_value"
    assert mri["evaluation"]["drop_onset_after_first_care"] is True
    assert _node(mri, "C1.duration")["elapsed_days"]["select"] == "each"
    assert _node(mri, "C1.a.strict.visits")["value"]["select"] == "each"
    # ADR 0009 lists no symptom-course conflict: the course over time is read from its latest value.
    assert _node(mri, "C1.failed_to_improve")["value"]["select"] == "most_recent"
    for leaf in _node(mri, "C2.any")["any"]:
        for node in _nodes(leaf):
            if node.get("value", {}).get("attribute") == "present":
                assert node["value"] == {"attribute": "present", "select": "each",
                                         "test": {"eq": True}}
                match = mri["evidence_types"][node["evidence"]]["match"]
                assert match["present"] == [True, False], node["evidence"]


def test_antalgic_gait_never_meets_c2_adr_0007(mri):
    gait = _node(mri, "C2.gait")
    assert [d["evidence"] for d in gait["does_not_qualify"]] == ["antalgic_gait"]
    assert "antalgic" in mri["evidence_types"]["neurological_gait_abnormality"]["match"]["terms_none"]


def test_uti_explained_urinary_symptoms_never_meet_c2_adr_0008(mri):
    urinary = mri["evidence_types"]["urinary_symptoms"]
    # ADR 0008: any documented non-neurological cause; the UTI and the others it names (BPH, ...).
    assert [e["evidence"] for e in urinary["excluded_by"]] == ["urinary_tract_infection",
                                                              "non_neurologic_urinary_cause"]
    assert {"uti", "urinary tract infection"} <= set(urinary["match"]["terms_none"])


def test_explained_weight_loss_never_meets_c3_adr_0010(mri):
    for eid in ("unexplained_weight_loss", "weight_change"):
        excluded = mri["evidence_types"][eid]["excluded_by"]
        assert [e["evidence"] for e in excluded] == ["explained_weight_loss"], eid


def test_trauma_window_is_90_days_inclusive_adr_0011(mri):
    rule = mri["criteria"][4]["rule"]
    assert rule["elapsed_days"] == {"attribute": "event_date", "select": "any", "test": {"lte": 90}}
    trauma = mri["evidence_types"]["lumbar_trauma"]
    assert [e["evidence"] for e in trauma["excluded_by"]] == ["lifting_strain"]  # a strain fact


def test_resolved_findings_do_not_count_for_c2(mri):
    for leaf in _node(mri, "C2.any")["any"]:
        for node in _nodes(leaf):
            if "evidence" in node:
                temporality = mri["evidence_types"][node["evidence"]]["match"]["temporality"]
                assert "historical" not in temporality, node["evidence"]


def test_planned_care_never_counts(mri):
    assert "planned" not in mri["evaluation"]["fact_defaults"]["temporality"]
    for eid, et in mri["evidence_types"].items():
        assert "planned" not in et["match"].get("temporality", []), eid


# --- word matching -----------------------------------------------------------------------------
# agent/criteria/match.py applies the schema's matching rules (more cases in test_policy_terms.py).
# These check vocabulary only; they never compute a criterion or a label.

def _matches(policy, evidence_id, fact_type, text, **value):
    fact = {"type": fact_type, "value": {"text": text, **value}, "quote": text}
    return match_fact(fact, policy["evidence_types"][evidence_id], policy) is not None


# The exam findings a structured chart records, and the evidence type each must be recognized as.
EXAM_EVIDENCE = {
    "urinary_urgency_frequency_retention_or_overflow": "urinary_symptoms",
    "fecal_incontinence": "fecal_incontinence",
    "spasticity": "spasticity",
    "sensory_loss_severe_persistent_or_progressive": "severe_sensory_loss",
    "muscle_weakness": "motor_weakness",
    "asymmetric_reflexes": "asymmetric_reflexes",
    "clonus": "clonus",
    "pathologic_reflexes": "pathologic_reflexes",
    "gait_abnormality": "neurological_gait_abnormality",
    "antalgic_gait": "antalgic_gait",
    "cauda_equina_syndrome": "cauda_equina_syndrome",
    "saddle_anesthesia": "saddle_anesthesia",
    "wide_based_gait_or_abnormal_romberg": "wide_based_gait_or_abnormal_romberg",
    "pain_worse_standing_or_extension": "pain_worse_standing_or_extension",
}


@pytest.mark.parametrize("finding", sorted(EXAM_EVIDENCE))
def test_structured_exam_wording_is_recognized(mri, finding):
    """FHIR-only exam evidence reaches the engine as a red_flag fact with the Observation's clinical
    text; every wording the chart uses must land on its evidence type."""
    from data.generators.chart_data import EXAM_RECORD
    for detail, (_, text) in EXAM_RECORD[finding].items():
        if finding == "gait_abnormality" and detail is None:
            continue  # the spec schema requires a named neurological gait (ADR 0007)
        assert _matches(mri, EXAM_EVIDENCE[finding], "red_flag", text), text


def test_exam_look_alikes_land_on_the_right_leaf(mri):
    romberg = "Romberg sign positive, wide-based stance"
    assert not _matches(mri, "neurological_gait_abnormality", "red_flag", romberg)  # C9 only
    assert not _matches(mri, "neurological_gait_abnormality", "red_flag", "Antalgic gait")
    umn = "Upper motor neuron reflex sign present"
    assert _matches(mri, "pathologic_reflexes", "red_flag", umn)
    assert not _matches(mri, "motor_weakness", "red_flag", umn)
    assert not _matches(mri, "cauda_equina_syndrome", "red_flag", "concern for cauda equina")
    assert not _matches(mri, "cauda_equina_syndrome", "red_flag", "Cauda equina syndrome",
                        temporality="historical")


def test_c3_suspicion_needs_a_suspicion_word(mri):
    assert _matches(mri, "suspected_malignancy", "red_flag", "concern for metastatic disease")
    assert not _matches(mri, "suspected_malignancy", "red_flag", "history of breast cancer")
    assert _matches(mri, "cancer_history", "history", "history of breast cancer",
                    temporality="historical")


def test_c4_chemotherapy_counts_only_while_current(mri):
    assert _matches(mri, "current_chemotherapy", "history", "on chemotherapy", temporality="current")
    assert not _matches(mri, "current_chemotherapy", "history", "chemotherapy 2014",
                        temporality="historical")
    assert _matches(mri, "immunosuppressive_condition", "history", "kidney transplant",
                    temporality="historical")


def test_c5_trauma_must_not_be_elsewhere(mri):
    assert _matches(mri, "lumbar_trauma", "injury", "fell from a ladder onto lower back")
    assert _matches(mri, "lumbar_trauma", "injury", "fell from a ladder")  # no site: C5's where fails
    assert not _matches(mri, "lumbar_trauma", "injury", "fall with wrist fracture")
    # A strain is a lifting_strain fact, which excludes the injury (excluded_by); a strain named
    # with a fall or a collision is not one.
    assert _matches(mri, "lifting_strain", "injury", "strained back lifting boxes")
    assert not _matches(mri, "lifting_strain", "injury", "lumbar strain from a motor vehicle collision")


def test_c6_infection_must_be_in_the_spine(mri):
    assert _matches(mri, "suspected_spinal_infection", "red_flag", "concern for discitis")
    assert _matches(mri, "suspected_spinal_infection", "red_flag", "suspected spinal infection")
    assert not _matches(mri, "suspected_spinal_infection", "red_flag", "skin infection")
    assert _matches(mri, "spinal_surgery", "procedure", "cervical fusion")
    assert not _matches(mri, "lumbar_spine_surgery", "procedure", "cervical fusion")
    assert not _matches(mri, "lumbar_spine_surgery", "procedure", "thoracic laminectomy")


def test_c10_cyst_must_be_spinal(mri):
    assert _matches(mri, "spinal_cyst_or_mass", "imaging", "Tarlov cyst at S2")
    assert _matches(mri, "spinal_cyst_or_mass", "imaging", "synovial cyst L4-5 facet")
    assert not _matches(mri, "spinal_cyst_or_mass", "imaging", "Baker's cyst, left knee")
    assert not _matches(mri, "spinal_cyst_or_mass", "imaging", "simple renal cyst")


def test_c1_evaluation_matches_the_visit_words(mri):
    assert _matches(mri, "eligible_evaluation", "evaluation", "ortho consult")
    assert _matches(mri, "eligible_evaluation", "evaluation", "office visit", specialty="Primary care")
    assert not _matches(mri, "eligible_evaluation", "evaluation", "ED visit",
                        specialty="Emergency medicine")
    assert not _matches(mri, "eligible_evaluation", "evaluation", "consult",
                        specialty="Physical medicine and rehabilitation")


# --- the integrity checks catch each kind of broken reference ----------------------------------

def _problems(policy):
    return policy_problems(policy, known_decision_refs())


def test_unknown_evidence_type(example):
    example["criteria"][1]["rule"]["evidence"] = "no_such_evidence"
    assert any("unknown evidence type 'no_such_evidence'" in p for p in _problems(example))


def test_unused_evidence_type(example):
    example["evidence_types"]["orphan"] = {"description": "x", "found_in": ["notes"],
                                           "match": {"fact_types": ["red_flag"]}}
    assert any("evidence_types.orphan: never used" in p for p in _problems(example))


def test_unknown_and_unused_parameters(example):
    example["parameters"]["spare"] = copy.deepcopy(example["parameters"]["require_discharge_summary"])
    switch = example["criteria"][0]["rule"]["all"][1]
    switch["parameter"] = "missing"
    problems = _problems(example)
    assert any("unknown parameter 'missing'" in p for p in problems)
    assert any("parameters.spare: never used" in p for p in problems)


def test_criterion_reference_outside_the_decision(example):
    example["criteria"][1]["rule"] = {"any": [{"criterion": "C1"}]}
    assert any("belong in decision.criteria_logic" in p for p in _problems(example))


def test_criterion_missing_from_the_decision(example):
    example["decision"]["criteria_logic"] = {"any": [{"criterion": "C1"}]}
    assert any("criterion C2 is never used" in p for p in _problems(example))


def test_duplicate_ids(example):
    example["criteria"][1]["rule"]["id"] = "C1.duration"
    assert any("id 'C1.duration' already used" in p for p in _problems(example))


def test_criteria_out_of_order(example):
    example["criteria"][1]["id"] = "C3"
    example["decision"]["criteria_logic"]["any"][1]["criterion"] = "C3"
    assert any("criteria must be numbered" in p for p in _problems(example))


def test_unknown_decision_record(example):
    example["criteria"][0]["rule"]["all"][0]["decision_refs"] = ["ADR 9999"]
    assert any("ADR 9999 has no file" in p for p in _problems(example))


def test_undeclared_attribute(example):
    example["gates"][0]["rule"]["value"]["attribute"] = "license_number"
    assert any("'license_number' is not declared" in p for p in _problems(example))


def test_elapsed_days_needs_a_date(example):
    example["evidence_types"]["symptom_onset"]["attributes"]["onset_date"]["type"] = "integer"
    assert any("elapsed_days needs a date attribute" in p for p in _problems(example))


def test_unknown_and_unused_documents(example):
    example["documents"]["spare"] = {"description": "x"}
    example["criteria"][1]["supporting_documents"] = ["no_such_doc"]
    problems = _problems(example)
    assert any("unknown document 'no_such_doc'" in p for p in problems)
    assert any("documents.spare: not a supporting document" in p for p in problems)


def test_terms_both_required_and_forbidden(example):
    example["evidence_types"]["antalgic_gait"]["match"]["terms_none"] = ["antalgic"]
    assert any("terms both required and forbidden" in p for p in _problems(example))


def test_derived_evidence_cycle(example):
    et = example["evidence_types"]
    et["rehab_visit"]["match"] = {"derived_from": ["rehab_discharge_summary"], "method": "x"}
    et["rehab_visit"]["attributes"] = {"n": {"type": "integer", "description": "x", "derived": True}}
    et["rehab_discharge_summary"]["match"] = {"derived_from": ["rehab_visit"], "method": "x"}
    et["rehab_discharge_summary"]["attributes"] = copy.deepcopy(et["rehab_visit"]["attributes"])
    assert any("derived evidence cycle" in p for p in _problems(example))


def test_leaf_on_evidence_with_denials_must_look_at_present(mri):
    _node(mri, "C2.weakness.grade").pop("where")
    assert any("'motor_weakness' keeps denied findings" in p for p in _problems(mri))


def test_source_ref_past_the_last_page(mri):
    mri["criteria"][9]["source_ref"]["page"] = 4
    assert any("source_ref page 4 is past the source's 3 pages" in p for p in _problems(mri))


def test_misspelt_match_filter(mri):
    mri["evidence_types"]["mri_order"]["match"]["where"] = {"cpt_code": {"in": ["72148"]}}
    assert any("match filters on 'cpt_code'" in p for p in _problems(mri))


def test_value_outside_the_attribute_enum(mri):
    _node(mri, "C1.failed_to_improve")["value"]["test"] = {"in": ["unchanged", "worse"]}
    assert any("['worse'] not among 'course' values" in p for p in _problems(mri))


def test_ordering_on_a_string_attribute(mri):
    _node(mri, "G2.credential")["value"]["test"] = {"gte": 3}
    assert any("on 'orderer', a string attribute" in p for p in _problems(mri))


def test_derived_evidence_needs_a_window(mri):
    _node(mri, "C1.treatment_6_weeks").pop("within_days")
    assert any("'conservative_treatment' is built from a window" in p for p in _problems(mri))


def test_look_alike_must_be_enforced(mri):
    mri["evidence_types"]["neurological_gait_abnormality"]["match"]["terms_none"].remove("antalgic")
    assert any("does_not_qualify 'antalgic_gait' is not enforced" in p for p in _problems(mri))


@pytest.mark.parametrize("flag", ["conflict_flag", "unstated_flag"])
def test_flags_need_select_each(mri, flag):
    _node(mri, "C8.pain")[flag] = "conflicting_evidence:pain"
    assert any(f"{flag} needs a select each test" in p for p in _problems(mri))


def test_since_needs_a_date_attribute(mri):
    _node(mri, "C1.b")["since"] = {"evidence": "symptom_course", "attribute": "course"}
    assert any("since needs a declared date attribute" in p for p in _problems(mri))


def test_episode_care_names_evidence(mri):
    mri["evaluation"]["episode_care"][0]["evidence"] = "pt_visit"
    assert any("'pt_visit' is not an evidence type" in p for p in _problems(mri))


def test_terms_apply_to_only_the_matched_types(mri):
    mri["evidence_types"]["rehab_discharge_summary"]["match"]["terms_apply_to"] = ["evaluation"]
    assert any("terms_apply_to names fact types" in p for p in _problems(mri))


def test_load_policy_refuses_a_broken_policy(tmp_path, example):
    example["criteria"][1]["rule"]["evidence"] = "no_such_evidence"
    path = tmp_path / "broken.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    with pytest.raises(PolicyError, match="no_such_evidence"):
        load_policy(path)


def test_load_policy_refuses_a_schema_invalid_policy(tmp_path, example):
    del example["evaluation"]
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(example), encoding="utf-8")
    with pytest.raises(PolicyError, match="evaluation"):
        load_policy(path)


def test_group_unstated_apart_must_be_a_group_by_attribute(mri):
    _node(mri, "C1.c.response")["group_unstated_apart"] = ["side"]
    assert any("group_unstated_apart names ['side']" in p for p in _problems(mri))
