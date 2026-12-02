"""The policy engine (agent/criteria/engine.py) on hand-made charts, one rule of
docs/design/policy-semantics.md per test where possible. Facts follow the extractor's shapes
(notes: value.date_of_note and a doc_id; structured: value.date and a resource id). Phrases are
generic clinical wording, not copied from dev or test notes."""

import json
import pathlib
from datetime import date, timedelta

import pytest

from agent.criteria.engine import IE, MET, NOT_MET, duration_date, evaluate, verdict

POLICY = json.loads((pathlib.Path(__file__).resolve().parent.parent / "policies" / "mri_lumbar"
                     / "chp_mri_lumbar_outpatient_com.json").read_text(encoding="utf-8"))
REQUEST = date(2026, 3, 2)
ADULT = {"Patient.birthDate": "1980-06-01"}  # 45 on the request date


def ago(days):
    return (REQUEST - timedelta(days=days)).isoformat()


def note(kind, text, days, doc=None, fact_id=None, **value):
    fact = {"type": kind, "value": {"text": text, "date_of_note": ago(days), **value},
            "source": {"kind": "note", "doc_id": doc or f"DocumentReference/note-{days}"},
            "quote": text}
    return {**fact, "fact_id": fact_id} if fact_id else fact


def chart(kind, text, days, fact_id=None, **value):
    fact = {"type": kind, "value": {"text": text, "date": ago(days), **value},
            "source": {"kind": "resource", "resource_id": f"Resource/{kind}-{days}"}, "quote": text}
    return {**fact, "fact_id": fact_id} if fact_id else fact


ORDER = chart("order", "order CPT 72148", 7, cpt="72148", credential="MD", specialty="Orthopedics")
PT_DAYS = (84, 77, 70, 63, 56, 49)


def c1_case(**drop):
    """A chart that meets criterion 1: 98 days of pain, PCP care, 6 PT visits with a discharge
    summary, an NSAID with a documented response, an ADL limit, symptoms unchanged."""
    facts = {
        "order": [ORDER],
        "onset": [chart("symptom_onset", "Low back pain", 98, fact_id="onset", temporality="current")],
        "course": [note("symptom_course", "unchanged despite PT", 7)],
        "evaluation": [note("evaluation", "office visit for back pain", 95, specialty="Primary care")],
        "visits": [chart("rehab_visit", "physical therapy visit", d, therapy="physical therapy")
                   for d in PT_DAYS],
        "summary": [note("rehab_discharge_summary", "PT discharge summary", 49, doc="DocumentReference/ds"),
                    note("rehab_course", "completed 6 visits", 49, doc="DocumentReference/ds", count=6)],
        "trial": [note("medication_trial", "naproxen 500 mg PO BID", 95, drug="naproxen")],
        "response": [note("medication_response", "partial relief with naproxen", 80, response="partial",
                          drug="naproxen")],
        "adl": [note("adl_interference", "cannot sit longer than 20 minutes", 95)],
    }
    return [f for key, group in facts.items() if key not in drop for f in group]


def run(facts, birth=ADULT, **parameters):
    return evaluate(POLICY, facts, REQUEST, chart=birth, parameters=parameters or None)


# --- the decision (section 8) ------------------------------------------------------------------

def test_c1_chart_is_approved():
    result = run(c1_case())
    assert result["criteria"]["C1"] == MET
    assert result["decision"] == "APPROVED" and result["denial_reason"] is None
    duration = result["nodes"]["C1.duration"]
    assert duration["result"] == MET and duration["deciding_facts"] == ["onset"]
    assert duration["evidence"] == "symptom_onset" and duration["values"] == [98]


def test_missing_discharge_summary_needs_info_adr_0004():
    result = run(c1_case(summary=True))
    assert result["nodes"]["C1.a.strict.discharge_summary"]["result"] == IE
    assert result["criteria"]["C1"] == IE and result["decision"] == "NEEDS_INFO"


def test_lenient_reading_needs_no_summary():
    result = run(c1_case(summary=True), require_discharge_summary=False)
    assert result["criteria"]["C1"] == MET and result["parameters"]["require_discharge_summary"] is False


def test_unknown_parameter_is_refused():
    with pytest.raises(ValueError, match="unknown parameters"):
        run(c1_case(), require_everything=True)


def test_too_few_visits_is_denied():
    facts = [f for f in c1_case() if not (f["type"] == "rehab_visit" and f["value"]["date"] < ago(56))]
    facts = [f for f in facts if f["value"].get("count") != 6]
    result = run(facts)
    assert result["nodes"]["C1.a.strict.visits"]["result"] == NOT_MET
    assert result["decision"] == "DENIED" and result["denial_reason"] == "criteria_not_met"


def test_failed_gate_beats_a_met_criterion_adr_0005():
    chiropractor = {**ORDER, "value": {**ORDER["value"], "credential": "DC"}}
    result = run([chiropractor, *c1_case(order=True)])
    assert result["criteria"]["C1"] == MET
    assert result["decision"] == "DENIED"
    assert result["denial_reason"] == "administrative_orderer_not_eligible"


def test_under_13_is_denied():
    result = run(c1_case(), birth={"Patient.birthDate": "2013-06-01"})
    assert result["gates"]["G1_age"] == NOT_MET
    assert result["denial_reason"] == "administrative_age_not_eligible"


def test_unknown_orderer_credential_needs_info():
    no_credential = {**ORDER, "value": {k: v for k, v in ORDER["value"].items() if k != "credential"}}
    result = run([no_credential, *c1_case(order=True)])
    assert result["gates"]["G2_orderer"] == IE and result["decision"] == "NEEDS_INFO"


# --- dates and windows (sections 2, 6) ---------------------------------------------------------

def test_duration_dates():
    assert duration_date({"date_of_note": "2026-03-02", "number": 3, "unit": "wks"}) == (date(2026, 2, 9), 3)
    assert duration_date({"date_of_note": "2026-03-02", "number": 2, "unit": "mo"}) == (date(2026, 1, 1), 15)
    assert duration_date({"date": "2025-12-01", "number": 3, "unit": "wks"}) == (date(2025, 12, 1), 0)
    assert duration_date({"date_of_note": "2026-03-02", "number": 3, "unit": "fortnights"}) == (None, 0)


def test_short_episode_fails_c1():
    facts = [f for f in c1_case(onset=True)] + [note("symptom_onset", "back pain x 4 wks", 7, number=4,
                                                     unit="wks")]
    assert run(facts)["nodes"]["C1.duration"]["result"] == NOT_MET  # 35 days


def test_treatment_before_the_onset_is_not_this_episode():
    old_rx = chart("medication_trial", "naproxen sodium 220 MG", 150, drug="naproxen sodium 220 MG Oral Tablet",
                   status="active")
    result = run([old_rx, *c1_case(trial=True)])
    assert result["nodes"]["C1.c.trial"]["result"] == NOT_MET


def test_trauma_window_is_90_days_inclusive_adr_0011():
    fall = lambda days: note("injury", "fell from a ladder onto the lower back", 3, date=ago(days))
    assert run([ORDER, fall(90)])["criteria"]["C5"] == MET
    assert run([ORDER, fall(91)])["criteria"]["C5"] == NOT_MET
    assert run([ORDER, note("injury", "lifting strain at work", 3, date=ago(10))])["criteria"]["C5"] == NOT_MET


# --- C2, conflicts and denials (sections 6.4, 9) -----------------------------------------------

LBP = chart("symptom_onset", "Low back pain", 20, temporality="current")


def test_saddle_anesthesia_approves():
    result = run([ORDER, LBP, note("red_flag", "saddle anesthesia", 5)])
    assert result["criteria"]["C2"] == MET and result["decision"] == "APPROVED"


def test_a_red_flag_without_back_pain_needs_info():
    """The PDF's frame: 'Low Back pain complicated by any one of the following'."""
    result = run([ORDER, note("red_flag", "saddle anesthesia", 5)])
    assert result["criteria"]["C2"] == MET
    assert result["gates"]["G3_low_back_pain"] == IE and result["decision"] == "NEEDS_INFO"


def test_documented_then_denied_is_a_conflict_adr_0009():
    result = run([ORDER, note("red_flag", "saddle anesthesia", 10),
                  note("red_flag", "saddle anesthesia", 5, present=False)])
    assert result["criteria"]["C2"] == IE and result["decision"] == "NEEDS_INFO"
    assert result["flags"] == ["conflicting_evidence:finding_present"]
    conflict = result["conflicts"][0]
    assert conflict["evidence"] == "saddle_anesthesia" and conflict["values"] == ["False", "True"]


def test_denial_before_the_first_report_is_its_onset():
    result = run([ORDER, note("red_flag", "saddle anesthesia", 10, present=False),
                  note("red_flag", "saddle anesthesia", 5)])
    assert result["criteria"]["C2"] == MET and result["flags"] == []


def test_findings_on_different_sides_are_not_a_conflict():
    result = run([ORDER, note("red_flag", "Babinski upgoing", 5, side="left"),
                  note("red_flag", "Babinski downgoing", 5, side="right", present=False)])
    assert result["nodes"]["C2.pathologic_reflexes"]["result"] == MET and result["flags"] == []


@pytest.mark.parametrize("denied_side, found_side", [("left", "bilateral"), ("Left", "left leg"),
                                                     ("left", None)])
def test_a_later_report_covering_the_side_settles_an_earlier_denial(denied_side, found_side):
    """Section 10 compares sides as section 6.4 groups them."""
    later = {"side": found_side} if found_side else {}
    result = run([ORDER, note("red_flag", "Babinski downgoing", 20, side=denied_side, present=False),
                  note("red_flag", "Babinski upgoing", 5, **later)])
    assert result["nodes"]["C2.pathologic_reflexes"]["result"] == MET and result["flags"] == []


def test_a_one_sided_report_does_not_settle_a_sideless_denial():
    result = run([ORDER, note("red_flag", "Babinski downgoing", 20, present=False),
                  note("red_flag", "Babinski upgoing", 5, side="left")])
    assert result["flags"] == ["conflicting_evidence:finding_present"]


def test_antalgic_gait_does_not_meet_c2_adr_0007():
    assert run([ORDER, note("red_flag", "antalgic gait", 5)])["criteria"]["C2"] == NOT_MET


def test_uti_explains_urinary_symptoms_adr_0008():
    frequency = note("red_flag", "urinary frequency", 5)
    uti = note("history", "urinary tract infection", 8, temporality="current")
    assert run([ORDER, frequency, uti])["criteria"]["C2"] == NOT_MET
    old_uti = chart("history", "urinary tract infection", 200, abated=ago(190), temporality="historical")
    assert run([ORDER, frequency, old_uti])["criteria"]["C2"] == MET


def test_weakness_needs_grade_3_or_less_on_documented_weakness():
    weak = lambda grade, **v: note("red_flag", f"weakness of left EHL {grade}/5", 5, number=grade, **v)
    assert run([ORDER, weak(4)])["nodes"]["C2.weakness"]["result"] == NOT_MET
    assert run([ORDER, weak(3)])["nodes"]["C2.weakness"]["result"] == MET
    assert run([ORDER, weak(2, present=False)])["nodes"]["C2.weakness"]["result"] == NOT_MET


def test_unresolvable_onset_conflict_needs_info():
    facts = c1_case(onset=True, evaluation=True, trial=True, response=True, visits=True, summary=True)
    facts += [chart("symptom_onset", "Low back pain", 56, temporality="current"),
              note("symptom_onset", "back pain for 3 weeks", 7, number=3, unit="weeks"),
              note("evaluation", "office visit", 20, specialty="Primary care")]
    result = run(facts)
    assert result["nodes"]["C1.duration"]["result"] == IE
    assert "conflicting_evidence:onset_days_before_request" in result["flags"]


def test_onset_after_first_care_is_dropped_and_flagged():
    facts = c1_case(onset=True)
    facts += [chart("symptom_onset", "Low back pain", 98, temporality="current"),
              note("symptom_onset", "back pain for 3 weeks", 7, number=3, unit="weeks")]
    result = run(facts)
    assert result["nodes"]["C1.duration"]["result"] == MET
    assert "conflicting_evidence:onset_days_before_request" in result["flags"]
    assert [c["resolved"] for c in result["conflicts"]] == [True]


def test_rounded_onset_within_its_precision_is_kept():
    """'x 1 month' in a note 2 days before the request reads as 32 days +/- 15: three days after
    the first care at 35 days, but possible, and the same value as the chart's 40 days."""
    facts = [ORDER, chart("symptom_onset", "Low back pain", 40, temporality="current"),
             note("evaluation", "office visit for back pain", 35, specialty="Primary care"),
             note("symptom_onset", "LBP x 1 month", 2, number=1, unit="month")]
    result = run(facts)
    assert result["flags"] == [] and result["conflicts"] == []
    assert len(result["nodes"]["C1.duration"]["facts"]) == 2


def test_base_record_prescription_is_not_episode_care():
    """A structured prescription is not tied to the episode, so it cannot drop a real onset."""
    facts = [ORDER, note("symptom_onset", "back pain for 60 days", 7, number=60, unit="days"),
             chart("medication_trial", "naproxen sodium 220 MG", 150, drug="naproxen sodium")]
    assert run(facts)["nodes"]["C1.duration"]["result"] == MET


# --- visit counts (rehab_visit_count) ----------------------------------------------------------

def _summary(count, doc="DocumentReference/ds"):
    return [note("rehab_discharge_summary", "PT discharge summary", 49, doc=doc),
            note("rehab_course", f"completed {count} visits", 49, doc=doc, count=count)]


def test_structured_and_note_counts_disagree():
    result = run(c1_case(summary=True) + _summary(2))
    assert result["nodes"]["C1.a.strict.visits"]["result"] == IE
    assert "conflicting_evidence:rehab_visit_count" in result["flags"]


def test_discharge_summary_settles_a_lower_count_elsewhere():
    pcp_mention = note("rehab_course", "did PT x2 so far", 60, count=2)
    result = run(c1_case() + [pcp_mention])
    assert result["nodes"]["C1.a.strict.visits"]["result"] == MET


@pytest.mark.parametrize("strict, leaf", [(True, "C1.a.strict.visits"),
                                          (False, "C1.a.lenient.visits")])
def test_unquantified_course_needs_info_and_is_flagged_adr_0009(strict, leaf):
    vague = note("rehab_course", "did some PT", 40)
    facts = c1_case(summary=True) + [vague, note("rehab_discharge_summary", "discharged from PT", 40)]
    result = run(facts, require_discharge_summary=strict)
    assert result["nodes"][leaf]["result"] == IE
    assert "conflicting_evidence:rehab_visits_unquantified" in result["flags"]
    [detail] = [c for c in result["conflicts"]
                if c["flag"] == "conflicting_evidence:rehab_visits_unquantified"]
    assert detail["values"] == ["6", "not stated"]  # conflict details list values as text


# --- select rules (section 6.3) ----------------------------------------------------------------

def test_latest_pain_score_and_ties():
    listhesis = chart("imaging", "XR lumbar spine, 2-3 views", 10, conclusion="Grade 1 spondylolisthesis L5-S1")
    same_day = [note("pain_score", "3/10 at rest", 5, number=3), note("pain_score", "8/10 with activity", 5, number=8)]
    assert run([ORDER, listhesis, *same_day])["criteria"]["C8"] == MET
    later_low = [note("pain_score", "pain 8/10", 20, number=8), note("pain_score", "pain 3/10", 5, number=3)]
    assert run([ORDER, listhesis, *later_low])["nodes"]["C8.pain"]["result"] == NOT_MET


def test_esr_without_a_flag_is_not_elevated():
    suspicion = note("red_flag", "concern for discitis", 5)
    high = chart("lab", "ESR", 5, test="ESR", number=72, unit="mm/h", flag="High")
    assert run([ORDER, suspicion, high])["criteria"]["C6"] == MET
    unflagged = note("lab", "ESR 12", 5, number=12, unit="mm/h")
    result = run([ORDER, suspicion, unflagged])
    assert result["nodes"]["C6.esr_flag"]["result"] == NOT_MET and result["criteria"]["C6"] == NOT_MET


def test_competing_medication_responses_are_flagged_only():
    facts = c1_case() + [note("medication_response", "no relief with naproxen", 60, response="no_relief",
                              drug="naproxen")]
    result = run(facts)
    assert result["nodes"]["C1.c.response"]["result"] == MET  # both are documented responses
    assert result["criteria"]["C1"] == MET
    assert result["flags"] == ["conflicting_evidence:medication_outcome"]
    assert result["conflicts"][0]["group"] == {"drug": "naproxen"}


def test_responses_to_different_drugs_are_not_a_conflict():
    facts = c1_case() + [note("medication_trial", "cyclobenzaprine 10 mg qHS", 60, drug="cyclobenzaprine"),
                         note("medication_response", "no relief with cyclobenzaprine", 40,
                              response="no_relief", drug="cyclobenzaprine")]
    result = run(facts)
    assert result["nodes"]["C1.c.response"]["result"] == MET and result["flags"] == []


def test_structured_order_without_text_passes_the_orderer_gate():
    """The extractor's structured order fact has no text field."""
    order = {"type": "order", "value": {"date": ago(7), "cpt": "72148", "credential": "MD"},
             "source": {"kind": "resource", "resource_id": "ServiceRequest/1"}, "quote": "order"}
    assert run([order, *c1_case(order=True)])["gates"]["G2_orderer"] == MET


def test_c3_needs_the_suspicion():
    pain = note("pain_character", "midline low back pain", 5)
    cancer = chart("history", "breast cancer", 2000, temporality="historical")
    suspicion = note("red_flag", "concern for metastatic disease", 5)
    assert run([ORDER, pain, cancer, suspicion])["criteria"]["C3"] == MET
    assert run([ORDER, pain, cancer])["criteria"]["C3"] == NOT_MET


def test_every_named_node_is_reported():
    result = run(c1_case())
    assert {"C1.all", "C1.duration", "C2.any", "C10.any", "decision.any", "G1.age"} <= set(result["nodes"])
    assert all(r in (MET, NOT_MET, IE) for r in result["criteria"].values())


# --- independent engine review (realistic extractor output the dev fixtures lack) -------------

def test_review_1_a_suspicion_alone_does_not_meet_c3():
    facts = [ORDER, note("pain_character", "midline low back pain", 5),
             note("red_flag", "concern for malignancy", 5)]
    assert run(facts)["criteria"]["C3"] == NOT_MET


@pytest.mark.parametrize("text", ["d/c from PT 01/12/26", "PT d/c summary received",
                                  "DC summary from physical therapy"])
def test_review_2_the_therapists_discharge_note_counts(text):
    facts = c1_case(summary=True) + [note("rehab_discharge_summary", text, 49)]
    assert run(facts)["nodes"]["C1.a.strict.discharge_summary"]["result"] == MET


@pytest.mark.parametrize("credential,gate", [("", IE), ("M.D.", MET), ("MD, PhD", MET), ("D.O.", MET),
                                             ("DC", NOT_MET), ("NP", NOT_MET), ("PA-C", NOT_MET)])
def test_review_3_orderer_credentials_are_normalised(credential, gate):
    order = {**ORDER, "value": {**ORDER["value"], "credential": credential}}
    assert run([order, *c1_case(order=True)])["gates"]["G2_orderer"] == gate


@pytest.mark.parametrize("text", ["no significant improvement with PT", "pain not getting any better",
                                  "hasn't improved despite PT", "little improvement",
                                  "not much better"])
def test_review_4_negated_improvement_is_not_improving(text):
    facts = c1_case(course=True) + [note("symptom_course", text, 7)]
    assert run(facts)["nodes"]["C1.failed_to_improve"]["result"] == MET


def test_review_4_weight_loss_without_dieting_is_unexplained():
    facts = [ORDER, note("pain_character", "midline low back pain", 5),
             note("red_flag", "concern for malignancy", 5),
             note("red_flag", "15 lb weight loss without dieting", 5)]
    assert run(facts)["criteria"]["C3"] == MET


def test_review_5_pt_documented_only_in_notes_is_counted():
    facts = c1_case(visits=True, summary=True)
    facts += [note("rehab_visit", f"PT visit {i + 1}", d, doc=f"DocumentReference/pt-{d}")
              for i, d in enumerate(PT_DAYS)]
    facts += [note("rehab_discharge_summary", "PT discharge summary", 49, doc="DocumentReference/pt-49")]
    assert run(facts)["nodes"]["C1.a.strict.visits"]["result"] == MET


def test_review_5_count_on_the_summary_fact_itself():
    facts = c1_case(visits=True, summary=True) + [
        note("rehab_discharge_summary", "PT discharge summary: 6 visits completed", 49, count=6)]
    assert run(facts)["nodes"]["C1.a.strict.visits"]["result"] == MET


def test_review_6_a_sideless_denial_conflicts_with_a_sided_finding():
    facts = [ORDER, note("red_flag", "left foot drop", 10, side="left"),
             note("red_flag", "foot drop", 5, present=False)]
    result = run(facts)
    assert result["nodes"]["C2.gait"]["result"] == IE
    assert "conflicting_evidence:finding_present" in result["flags"]


def test_review_6_onset_conflicts_ignore_side():
    facts = c1_case(onset=True, evaluation=True, trial=True, response=True, visits=True, summary=True)
    facts += [chart("symptom_onset", "Low back pain", 56, temporality="current"),
              note("symptom_onset", "left leg pain for 3 weeks", 7, number=3, unit="weeks", side="left"),
              note("evaluation", "office visit", 20, specialty="Primary care")]
    assert run(facts)["nodes"]["C1.duration"]["result"] == IE


def test_review_7_facts_after_the_request_date_are_ignored():
    result = run([ORDER, note("injury", "fell from a ladder onto the lower back", 3,
                              date=(REQUEST + timedelta(days=200)).isoformat())])
    assert result["criteria"]["C5"] == NOT_MET


def test_review_8_parameter_types_are_checked():
    with pytest.raises(ValueError, match="boolean"):
        run(c1_case(), require_discharge_summary="false")


def test_review_9_a_past_uti_without_an_end_does_not_explain_symptoms_forever():
    facts = [ORDER, note("red_flag", "urinary retention", 5),
             note("history", "history of UTI", 5, temporality="historical")]
    assert run(facts)["criteria"]["C2"] == MET


def test_review_10_a_dated_finished_trial_tagged_historical_still_counts():
    facts = c1_case(trial=True) + [note("medication_trial", "naproxen 500 mg PO BID, stopped", 40,
                                        drug="naproxen", temporality="historical", date=ago(95))]
    assert run(facts)["nodes"]["C1.c.trial"]["result"] == MET


def test_review_10_an_undated_prior_episode_course_does_not_count():
    facts = c1_case(visits=True, summary=True) + [
        note("rehab_course", "PT for a prior episode, 12 visits", 40, count=12, temporality="historical")]
    assert run(facts)["nodes"]["C1.a.strict.visits"]["result"] != MET


def test_review_11_a_rounded_duration_is_not_a_conflict():
    facts = c1_case() + [note("symptom_onset", "LBP x 3 months", 7, number=3, unit="months")]
    result = run(facts)
    assert result["nodes"]["C1.duration"]["result"] == MET and result["flags"] == []


@pytest.mark.parametrize("text", ["denies saddle anesthesia", "no bowel or bladder incontinence",
                                  "negative for clonus"])
def test_review_12_negated_text_with_present_unset_is_not_a_finding(text):
    assert run([ORDER, note("red_flag", text, 5)])["criteria"]["C2"] == NOT_MET


def test_review_13_fact_order_does_not_change_the_result():
    import random
    facts = c1_case() + [note("rehab_course", "completed 2 visits", 49, doc="DocumentReference/ds", count=2)]
    facts = [{**f, "fact_id": f.get("fact_id") or f"fact-{i}"} for i, f in enumerate(facts)]
    results = set()
    for seed in range(6):
        shuffled = facts[:]
        random.Random(seed).shuffle(shuffled)
        results.add(json.dumps(run(shuffled)["nodes"]["C1.a.strict.visits"]))
    assert len(results) == 1


def test_review_14_the_order_under_review_decides_the_orderer_gate():
    np_order = chart("order", "order CPT 72148", 3, credential="NP", cpt="72148")
    np_order["source"]["resource_id"] = "ServiceRequest/np"
    md_order = {**ORDER, "source": {"kind": "resource", "resource_id": "ServiceRequest/md"}}
    result = evaluate(POLICY, [md_order, np_order, *c1_case(order=True)], REQUEST, chart=ADULT,
                      request_order="ServiceRequest/md")
    assert result["gates"]["G2_orderer"] == MET


def test_review_15_leaves_report_reason_deciding_facts_values_and_exclusions():
    later_low = [note("pain_score", "pain 8/10", 20, number=8, fact_id="p8"),
                 note("pain_score", "pain 3/10", 5, number=3, fact_id="p3")]
    listhesis = chart("imaging", "XR lumbar spine", 10, conclusion="Grade 1 spondylolisthesis L5-S1")
    leaf = run([ORDER, listhesis, *later_low])["nodes"]["C8.pain"]
    assert leaf["deciding_facts"] == ["p3"] and leaf["values"] == [3]
    assert leaf["evidence"] == "pain_score" and leaf["reason"]
    uti = note("history", "urinary tract infection", 8, temporality="current", fact_id="uti")
    urinary = run([ORDER, note("red_flag", "urinary frequency", 5, fact_id="freq"), uti])["nodes"]["C2.urinary"]
    assert urinary["excluded"] == [{"fact": "freq", "by": ["uti"]}]


@pytest.mark.parametrize("fact", [{"type": "red_flag"}, {"value": {"text": "x"}},
                                  {"type": "pain_score", "value": None, "source": None},
                                  {"type": "pain_score", "value": {"number": "7", "date": "2026-03-01"}},
                                  {"type": "symptom_onset", "value": {"number": 1e6, "unit": "years",
                                                                      "date_of_note": "2026-03-01"}}])
def test_review_malformed_facts_do_not_crash(fact):
    result = run([ORDER, fact])
    assert result["decision"] in ("APPROVED", "NEEDS_INFO", "DENIED")


# --- second independent review (treatment span, spinal site, rounded durations, telephone) -------

def _course(first, last, trial_end):
    """Weekly PT from `first` to `last` days before the request and naproxen from `first` to
    `trial_end`, structured, on top of a chart that otherwise meets C1."""
    visits = [chart("rehab_visit", "physical therapy visit", d, therapy="physical therapy")
              for d in range(first, last - 1, -7)]
    trial = chart("medication_trial", "naproxen 500 MG Oral Tablet", first, drug="naproxen 500 MG Oral Tablet",
                  status="completed", end=ago(trial_end))
    return c1_case(visits=True, summary=True, trial=True) + visits + [trial]


@pytest.mark.parametrize("trial_end, span, result", [(19, 41, NOT_MET), (18, 42, MET)])
def test_review2_treatment_counts_its_own_length_not_the_time_since(trial_end, span, result):
    """6 weeks of treatment is the course's own length: a course from day 60 that stopped on day
    19 is 41 days, however long ago it began."""
    node = run(_course(60, 32, trial_end))["nodes"]["C1.treatment_6_weeks"]
    assert node["result"] == result and node["values"] == [span]


def test_review3_an_open_prescription_does_not_run_to_the_request_date():
    """An "active" prescription with no end is not taken as ongoing treatment (in the structured
    chart it is usually an unrelated standing prescription); it counts on its own date."""
    active = chart("medication_trial", "naproxen 500 MG Oral Tablet", 50, drug="naproxen 500 MG Oral Tablet",
                   status="active")
    facts = c1_case(visits=True, summary=True, trial=True) + [active]
    node = run(facts)["nodes"]["C1.treatment_6_weeks"]
    assert node["result"] == NOT_MET and node["values"] == [0]


@pytest.mark.parametrize("text, result", [
    ("Burn injury (morphologic abnormality)", NOT_MET), ("Laceration - injury", NOT_MET),
    ("Fracture of mandible", NOT_MET), ("fall at home", NOT_MET),
    ("Injury of lower back", MET), ("MVC, LBP since", MET)])
def test_review2_trauma_must_name_the_spine(text, result):
    """A coded injury in the base record (a burn 40 days ago) is not lumbar trauma."""
    assert run([ORDER, chart("injury", text, 40)])["criteria"]["C5"] == result


def test_review2_an_exact_date_settles_a_rounded_one_at_the_90_day_line():
    exact = chart("injury", "Fracture of lumbar vertebra", 91)
    rounded = note("injury", "MVC 3 months ago, injured low back", 0, number=3, unit="months")
    recent = note("injury", "fell 2 weeks ago, hurt low back", 0, number=2, unit="weeks")
    assert run([ORDER, exact, rounded])["criteria"]["C5"] == NOT_MET  # 91 days decides
    assert run([ORDER, rounded])["criteria"]["C5"] == IE  # 75 to 105 days: cannot tell
    assert run([ORDER, recent])["criteria"]["C5"] == MET


def test_review2_a_rounded_onset_near_6_weeks():
    six = lambda days: note("symptom_onset", "LBP x 6 weeks", days, number=6, unit="weeks")
    exact = lambda days: chart("symptom_onset", "Low back pain", days, temporality="current")
    duration = lambda facts: run([ORDER, *facts])["nodes"]["C1.duration"]
    for days in (0, 2, 3):  # 42 to 45 days, +/- 3: either side of "more than 42"
        node = duration([six(days)])
        assert node["result"] == IE and node["reason"] == "a value is too imprecise to decide"
    assert duration([six(4)])["result"] == MET  # 46 +/- 3: more than 42 either way
    assert duration([exact(43), six(0)])["result"] == MET  # the exact date decides
    node = duration([exact(42), six(1)])
    assert node["result"] == NOT_MET and run([ORDER, exact(42), six(1)])["flags"] == []


def test_review2_verdict_of_a_rounded_value():
    assert verdict(42, 0, {"gt": 42}) is False  # exact
    assert verdict(42, 3, {"gt": 42}) is None
    assert verdict(46, 3, {"gt": 42}) is True and verdict(38, 3, {"gt": 42}) is False
    assert verdict(90, 15, {"lte": 90}) is None and verdict(14, 3, {"lte": 90}) is True
    assert verdict(270, 15, {"gte": 180, "lte": 365}) is True
    assert verdict(10, 400, {"gte": 180, "lte": 365}) is None  # the whole window inside the range


def test_review2_a_telephone_follow_up_is_not_an_evaluation():
    phone = chart("evaluation", "Primary care (telephone follow-up)", 30, specialty="Primary care",
                  encounter_class="VR")
    office = chart("evaluation", "Office visit", 30, specialty="Primary care", encounter_class="AMB")
    assert run(c1_case(evaluation=True) + [phone])["nodes"]["C1.b"]["result"] == NOT_MET
    assert run(c1_case(evaluation=True) + [office])["nodes"]["C1.b"]["result"] == MET


# --- holistic review (0.11.0): parser, verdict machine, episode links -----------------------------

SHORT = [ORDER, note("symptom_onset", "low back pain x 3 weeks", 25, number=3, unit="weeks",
                     temporality="current")]  # fails C1: every approval below must come from elsewhere


def test_holistic_a_negative_imaging_list_is_not_a_finding():
    xray = chart("imaging", "XR lumbar spine", 10, conclusion="No acute fracture, spondylolysis, or spondylolisthesis.")
    result = run(SHORT + [xray, note("pain_score", "pain 6/10", 3, number=6)])
    assert result["criteria"]["C8"] == NOT_MET and result["decision"] == "DENIED"


@pytest.mark.parametrize("found, denial", [
    ("decreased sensation L5 dermatome, severe", "sensation intact to light touch"),
    ("absent left Achilles reflex", "DTRs 2+ and symmetric"),
    ("Babinski upgoing on the left", "toes downgoing bilaterally"), ("ataxic gait", "gait normal")])
def test_holistic_a_naturally_worded_denial_is_a_conflict_adr_0009(found, denial):
    result = run(SHORT + [note("red_flag", found, 20), note("exam_finding", denial, 5, present=False)])
    assert result["criteria"]["C2"] == IE
    assert "conflicting_evidence:finding_present" in result["flags"]


def test_holistic_a_partial_denial_is_not_a_conflict():
    facts = [note("red_flag", "absent left Achilles reflex", 5),
             note("exam_finding", "reflexes otherwise symmetric", 5, present=False),
             note("red_flag", "new urinary urgency", 5),
             note("red_flag", "denies retention or incontinence", 5, present=False)]
    result = run(SHORT + facts)
    assert result["criteria"]["C2"] == MET and result["flags"] == []


def test_holistic_a_non_neurological_urinary_cause_explains_the_symptom_adr_0008():
    bph = note("history", "benign prostatic hyperplasia", 30, temporality="current")
    assert run(SHORT + [bph, note("red_flag", "urinary frequency", 5)])["criteria"]["C2"] == NOT_MET
    assert run(SHORT + [note("red_flag", "urinary frequency", 5)])["criteria"]["C2"] == MET


def test_holistic_a_surgery_dated_after_the_request_is_set_aside():
    fusion = chart("procedure", "Lumbar spinal fusion", -30, fact_id="future")
    result = run(SHORT + [fusion, chart("imaging", "XR lumbar spine", 5, conclusion="hardware loosening")])
    assert result["criteria"]["C7"] == NOT_MET
    assert {"fact": "future", "reason": "dated after the request date"} in result["ignored_facts"]


def test_holistic_a_rounded_onset_does_not_hide_the_care_before_it():
    """'x 3 months' is 90 +/- 15 days: care from 95 days ago is inside the episode."""
    facts = c1_case(onset=True) + [note("symptom_onset", "low back pain x 3 months", 0, number=3,
                                        unit="months", temporality="current")]
    result = run(facts)
    assert result["nodes"]["C1.b"]["result"] == MET and result["decision"] == "APPROVED"


def test_holistic_a_prescription_no_note_names_is_not_episode_care():
    base_rx = chart("medication_trial", "Acetaminophen 325 MG Oral Tablet", 54,
                    drug="Acetaminophen 325 MG Oral Tablet", status="completed", fact_id="base-rx")
    result = run(c1_case(trial=True, response=True) + [base_rx])
    assert result["nodes"]["C1.c.trial"]["result"] == NOT_MET
    assert {"fact": "base-rx", "by": ["no note names it"]} in result["nodes"]["C1.c.trial"]["excluded"]
    named = note("medication_response", "partial relief with acetaminophen", 40, response="partial",
                 drug="acetaminophen")
    assert run(c1_case(trial=True, response=True) + [base_rx, named])["nodes"]["C1.c.trial"]["result"] == MET


def test_holistic_a_trial_still_running_inside_the_window_counts_from_its_start():
    facts = c1_case(onset=True, trial=True, response=True) + [
        chart("symptom_onset", "Low back pain", 250, temporality="current"),
        note("medication_response", "partial relief with meloxicam", 80, response="partial", drug="meloxicam")]
    trial = lambda end: chart("medication_trial", "meloxicam 15 MG Oral Tablet", 200,
                              drug="meloxicam 15 MG Oral Tablet", status="completed", end=ago(end))
    inside = run(facts + [trial(60)])
    assert inside["nodes"]["C1.c.trial"]["result"] == MET
    assert inside["nodes"]["C1.treatment_6_weeks"]["values"] == [183 - 49]  # from the window start
    assert run(facts + [trial(190)])["nodes"]["C1.c.trial"]["result"] == NOT_MET  # ended before it


def test_holistic_an_old_pt_course_mentioned_in_a_recent_note_does_not_count():
    old_visits = [chart("rehab_visit", "physical therapy visit", d, therapy="physical therapy") for d in range(250, 214, -7)]
    mention = note("rehab_course", "PT x6 visits, completed, d/c summary rec'd", 7, count=6)
    result = run(c1_case(visits=True, summary=True) + old_visits + [mention])
    assert result["nodes"]["C1.a.strict.visits"]["result"] == NOT_MET
    # With visits dated in the window, the same mention's count is used.
    assert run(c1_case(summary=True) + [mention])["nodes"]["C1.a.strict.visits"]["result"] == MET


@pytest.mark.parametrize("text, result", [("lumbar strain from a motor vehicle collision", MET),
                                          ("lifting strain of the low back", NOT_MET)])
def test_holistic_a_strain_named_with_a_collision_is_trauma(text, result):
    assert run(SHORT + [note("injury", text, 3, date=ago(20))])["criteria"]["C5"] == result


def test_holistic_the_orderer_gate_reads_only_the_mri_order():
    referral = chart("order", "referral to physical therapy", 3, credential="MD")  # no CPT
    dc_mri = chart("order", "order CPT 72148", 7, cpt="72148", credential="DC")
    assert run([dc_mri, referral, *SHORT[1:]])["gates"]["G2_orderer"] == NOT_MET
    dpm = chart("order", "order CPT 72148", 7, cpt="72148", credential="DPM")
    assert run([dpm, *SHORT[1:]])["decision"] == "DENIED"


@pytest.mark.parametrize("change", [
    lambda f: {**f, "source": "a string"}, lambda f: {**f, "fact_id": 7},
    lambda f: {**f, "value": {**f["value"], "side": ["left"]}},
    lambda f: {**f, "value": {**f["value"], "present": "false"}}])
def test_holistic_malformed_values_never_crash(change):
    result = run(SHORT + [change(note("red_flag", "saddle anesthesia", 5))])
    assert result["decision"] in ("APPROVED", "NEEDS_INFO", "DENIED")


def test_holistic_a_datetime_request_date_and_a_false_string():
    from datetime import datetime
    assert evaluate(POLICY, SHORT, datetime(2026, 3, 2, 9, 30), chart=ADULT)["decision"] == "DENIED"
    denied = note("red_flag", "saddle anesthesia", 5, present="false")
    assert run(SHORT + [denied])["criteria"]["C2"] == NOT_MET


def test_holistic_conflict_flags_do_not_depend_on_fact_order():
    import itertools
    onsets = [note("symptom_onset", "LBP x 7 weeks", 0, number=7, unit="weeks", fact_id="r"),
              chart("symptom_onset", "Low back pain", 50, fact_id="x"),
              chart("symptom_onset", "Low back pain", 58, fact_id="z")]
    flags = {tuple(run([ORDER, *order])["flags"]) for order in itertools.permutations(onsets)}
    assert flags == {("conflicting_evidence:onset_days_before_request",)}


@pytest.mark.parametrize("side", ["bilateral", "bilaterally", "both", "b/l"])
def test_holistic_every_bilateral_word_covers_every_side(side):
    facts = [note("red_flag", "Babinski upgoing", 10, side="left"),
             note("exam_finding", "Babinski", 5, present=False, side=side)]
    assert run(SHORT + facts)["criteria"]["C2"] == IE


def test_holistic_an_undated_course_mention_adds_no_treatment_time():
    """41 days of care that stopped 7 weeks ago stays 41 days when a later office note says
    'PT x5 visits, completed' (placed on the office note's date, not on the treatment)."""
    visits = [chart("rehab_visit", "physical therapy visit", d, therapy="physical therapy") for d in (90, 83, 76, 69, 62)]
    trial = chart("medication_trial", "naproxen 500 MG Oral Tablet", 95, drug="naproxen 500 MG Oral Tablet",
                  status="completed", end=ago(54))
    mention = note("rehab_course", "PT x5 visits, completed", 7, count=5)
    node = run(c1_case(visits=True, summary=True, trial=True) + visits + [trial, mention])["nodes"]["C1.treatment_6_weeks"]
    assert node["result"] == NOT_MET and node["values"] == [41]


def test_holistic_groups_agree_wherever_both_state_the_attribute():
    from agent.criteria.derive import Item
    from agent.criteria.engine import Evaluation
    left = (Item({"side": "left", "symptom": None}, REQUEST), True, 0)
    urgency = (Item({"side": None, "symptom": "urgency"}, REQUEST), True, 0)
    retention = (Item({"side": None, "symptom": "retention"}, REQUEST), False, 0)
    groups = Evaluation._groups([left, urgency, retention], ["side", "symptom"])
    assert [[e[1] for e in g] for g in groups] == [[True, False], [True, True]]  # left+retention, left+urgency


# --- 0.12.0: connecting to the extractor (v0.2) and the orchestrator -----------------------------

def test_incomplete_coverage_makes_absence_insufficient_not_not_met():
    """The extractor marks a kind incomplete when some note was not read: finding nothing then
    proves nothing (extraction_result coverage)."""
    unread = [{"kind": "red_flag", "status": "incomplete", "fact_ids": [], "searched": []}]
    result = evaluate(POLICY, SHORT, REQUEST, chart=ADULT, coverage=unread)
    assert result["criteria"]["C2"] == IE and result["decision"] == "NEEDS_INFO"
    assert result["nodes"]["C2.saddle"]["reason"] == "not every note was read (extraction coverage incomplete)"
    assert result["coverage_incomplete"] == ["red_flag"]
    read = [{"kind": "red_flag", "status": "not_found", "fact_ids": [], "searched": []}]
    done = evaluate(POLICY, SHORT, REQUEST, chart=ADULT, coverage=read)
    assert done["criteria"]["C2"] == NOT_MET and "coverage_incomplete" not in done


def test_incomplete_coverage_does_not_override_a_found_fact():
    unread = [{"kind": "red_flag", "status": "incomplete", "fact_ids": [], "searched": []}]
    result = evaluate(POLICY, SHORT + [note("red_flag", "saddle anesthesia", 5)], REQUEST, chart=ADULT,
                      coverage=unread)
    assert result["criteria"]["C2"] == MET and result["decision"] == "APPROVED"


def test_a_historical_fact_is_placed_by_the_dates_its_quote_states():
    """extractor v0.2: value.date, else the latest of value.quote_dates (never the note's date)."""
    def response(**value):
        return note("medication_response", "no relief, stopped", 10, temporality="historical",
                    response="no_relief", drug="naproxen", **value)
    placed = run(c1_case(response=True) + [response(quote_dates=[ago(90), ago(60)])])
    assert placed["nodes"]["C1.c.response"]["result"] == MET
    # The quote's dates come before the note's date: 300 days ago is outside the window.
    long_ago = run(c1_case(response=True) + [response(quote_dates=[ago(300)])])
    assert long_ago["nodes"]["C1.c.response"]["result"] == IE


@pytest.mark.parametrize("form", ["ServiceRequest/mri", "mri", "urn:uuid:mri",
                                  "http://localhost:8080/fhir/ServiceRequest/mri/_history/2"])
def test_the_order_under_review_can_be_named_in_any_form(form):
    order = {**ORDER, "source": {"kind": "resource", "resource_id": "ServiceRequest/mri"}}
    result = evaluate(POLICY, [order, *SHORT[1:]], REQUEST, chart=ADULT, request_order=form)
    assert result["gates"]["G2_orderer"] == MET
    assert result["request_order"] == {"value": form, "matched": True}


def test_an_order_id_that_matches_nothing_is_reported():
    result = evaluate(POLICY, SHORT, REQUEST, chart=ADULT, request_order="ServiceRequest/other")
    assert result["request_order"]["matched"] is False
    assert result["gates"]["G2_orderer"] == IE


def test_a_normal_strength_exam_does_not_conflict_with_a_denial():
    facts = [note("exam_finding", "Bilateral lower extremity strength 5/5", 5, present=True, number=5),
             note("red_flag", "Denies new weakness", 5, present=False)]
    result = run(SHORT + facts)
    assert result["criteria"]["C2"] == NOT_MET and result["flags"] == []
    graded = run(SHORT + [note("exam_finding", "left EHL 3/5, otherwise 5/5", 5, number=3)])
    assert graded["criteria"]["C2"] == MET


# --- 0.13.0: the extractor owner's review (PR #28 follow-up) ------------------------------------

def _tried_meloxicam(days):
    """'tried meloxicam, no relief, stopped' in a note `days` before the request, with no trial dates."""
    doc = f"DocumentReference/n{days}"
    return [note("medication_trial", "tried meloxicam, stopped", days, temporality="historical",
                 drug="meloxicam", doc=doc),
            note("medication_response", "no relief, stopped", days, temporality="historical",
                 response="no_relief", drug="meloxicam", doc=doc)]


def test_an_undated_finished_trial_counts_where_its_note_is():
    """P3 decision: a finished trial written up in a note inside the window, with no trial dates,
    is placed on its note's date (the latest it can have happened) and counts for C1(c)."""
    result = run(c1_case(trial=True, response=True) + _tried_meloxicam(30))
    assert result["nodes"]["C1.c.trial"]["result"] == MET
    assert result["nodes"]["C1.c.response"]["result"] == MET
    outside = run(c1_case(trial=True, response=True) + _tried_meloxicam(200))
    assert outside["nodes"]["C1.c.trial"]["result"] == NOT_MET


def test_an_undated_finished_trial_never_stretches_the_treatment_span():
    without = run(c1_case(trial=True, response=True))["nodes"]["C1.treatment_6_weeks"]["values"]
    with_it = run(c1_case(trial=True, response=True) + _tried_meloxicam(7))
    assert with_it["nodes"]["C1.treatment_6_weeks"]["values"] == without


def test_only_the_named_evidence_types_are_placed_on_their_note_date():
    assert POLICY["evaluation"]["historical_at_note_date"] == ["medication_trial", "medication_response"]
    earlier_visit = note("evaluation", "saw her PCP for this before", 30, temporality="historical",
                         specialty="Primary care")
    result = run(c1_case(evaluation=True) + [earlier_visit])
    assert result["nodes"]["C1.b"]["result"] == NOT_MET  # an evaluation is not placed: no date


def test_evaluate_extraction_reads_facts_coverage_and_as_of():
    from agent.criteria.engine import evaluate_extraction
    extraction = {"facts": SHORT, "as_of": "2026-03-01",
                  "coverage": [{"kind": "red_flag", "status": "incomplete", "fact_ids": [], "searched": []}]}
    result = evaluate_extraction(POLICY, extraction, REQUEST, chart=ADULT)
    assert result["criteria"]["C2"] == IE and result["evidence_as_of"] == "2026-03-01"


def test_a_response_naming_no_drug_competes_with_no_named_drug():
    """Real extractor output: 'No relief' (no drug) beside 'partial relief with gabapentin' is not
    a conflict about gabapentin; it still documents a response."""
    named = note("medication_response", "partial relief with gabapentin", 30, response="partial",
                 drug="gabapentin")
    drugless = note("medication_response", "No relief", 30, response="no_relief")
    result = run(c1_case(response=True) + [named, drugless])
    assert result["nodes"]["C1.c.response"]["result"] == MET and result["flags"] == []
    alone = run(c1_case(response=True) + [drugless])
    assert alone["nodes"]["C1.c.response"]["result"] == MET
    rival = note("medication_response", "no relief with gabapentin", 20, response="no_relief",
                 drug="gabapentin")
    assert "conflicting_evidence:medication_outcome" in run(c1_case(response=True) + [named, rival])["flags"]
