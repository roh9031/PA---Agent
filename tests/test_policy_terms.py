"""The MRI policy's word lists against phrases a chart really uses: each row is a fact that must or
must not land in an evidence type. A failing row means a word list misses, or wrongly catches, real
wording. Phrases here are clinical wording, not copied from dev or test notes."""

import json
import pathlib

import pytest

from agent.criteria.match import match_fact

POLICY = json.loads((pathlib.Path(__file__).resolve().parent.parent / "policies" / "mri_lumbar"
                     / "chp_mri_lumbar_outpatient_com.json").read_text(encoding="utf-8"))


def fact(kind, text, **value):
    return {"type": kind, "value": {"text": text, **value}, "quote": text}


CASES = [
    # C1(c): only drugs for the pain are a trial; a background prescription is not.
    ("medication_trial", fact("medication_trial", "naproxen 500 mg PO BID", drug="naproxen 500 MG Oral Tablet"), True),
    ("medication_trial", fact("medication_trial", "lisinopril 10 mg daily", drug="lisinopril 10 MG Oral Tablet"), False),
    ("medication_trial", fact("medication_trial", "prednisone 5 mg", drug="prednisone", immunosuppressant=True), False),
    ("medication_trial", fact("medication_trial", "started a muscle relaxant"), True),
    # C1(b): eligible evaluators only.
    ("eligible_evaluation", fact("evaluation", "office visit", specialty="Primary care"), True),
    ("eligible_evaluation", fact("evaluation", "ortho consult"), True),
    ("eligible_evaluation", fact("evaluation", "office visit", specialty="Physical medicine and rehabilitation"), False),
    ("eligible_evaluation", fact("evaluation", "ED visit", specialty="Emergency medicine"), False),
    # C2.
    ("urinary_symptoms", fact("red_flag", "urinary retention"), True),
    ("urinary_symptoms", fact("red_flag", "bladder and bowel incontinence"), True),
    ("urinary_symptoms", fact("red_flag", "overflow incontinence"), True),
    ("urinary_symptoms", fact("exam_finding", "fluid retention in ankles"), False),
    ("urinary_symptoms", fact("red_flag", "urinary frequency from a known UTI"), False),
    ("fecal_incontinence", fact("red_flag", "bladder and bowel incontinence"), True),
    ("fecal_incontinence", fact("exam_finding", "bowel sounds normal"), False),
    ("asymmetric_reflexes", fact("exam_finding", "Achilles reflex absent on the left, normal on the right"), True),
    ("asymmetric_reflexes", fact("exam_finding", "reflexes 2+ and symmetric"), False),
    ("pathologic_reflexes", fact("red_flag", "Babinski upgoing on the left, downgoing on the right"), True),
    ("neurological_gait_abnormality", fact("red_flag", "ataxic gait"), True),
    ("neurological_gait_abnormality", fact("red_flag", "antalgic gait"), False),
    ("neurological_gait_abnormality", fact("red_flag", "wide-based stance, Romberg positive"), False),
    ("antalgic_gait", fact("exam_finding", "antalgic gait favoring the left"), True),
    ("cauda_equina_syndrome", fact("red_flag", "cauda equina syndrome"), True),
    ("cauda_equina_syndrome", fact("red_flag", "concern for cauda equina syndrome"), False),
    ("saddle_anesthesia", fact("red_flag", "saddle anesthesia"), True),
    ("motor_weakness", fact("red_flag", "weakness of left EHL 3/5", number=3), True),
    ("severe_sensory_loss", fact("red_flag", "numbness in the L5 dermatome"), True),
    ("severe_sensory_loss", fact("exam_finding", "mild tingling in the foot"), False),
    # C3.
    ("suspected_malignancy", fact("red_flag", "concern for metastatic disease"), True),
    ("suspected_malignancy", fact("red_flag", "history of breast cancer"), False),
    ("cancer_history", fact("history", "breast cancer, treated 2015", temporality="historical"), True),
    ("cancer_history", fact("history", "breast cancer", subject="family"), False),
    ("unexplained_weight_loss", fact("red_flag", "unintentional weight loss of 15 lb"), True),
    ("unexplained_weight_loss", fact("red_flag", "intentional weight loss on a keto diet"), False),
    ("explained_weight_loss", fact("red_flag", "intentional weight loss on a keto diet"), True),
    ("positive_bone_scan", fact("imaging", "Bone scan", conclusion="Increased uptake at L3"), True),
    ("positive_bone_scan", fact("imaging", "Bone scan", conclusion="No abnormal uptake"), False),
    # C4.
    ("immunosuppressive_condition", fact("history", "HIV disease"), True),
    ("immunosuppressive_condition", fact("history", "HIV test negative"), False),
    ("immunosuppressive_condition", fact("history", "wears hearing aids"), False),
    ("inflammatory_process", fact("history", "systemic lupus erythematosus"), True),
    ("inflammatory_process", fact("history", "lupus anticoagulant positive"), False),
    # C5.
    ("lumbar_trauma", fact("injury", "fell from a ladder and landed on his back"), True),
    ("lumbar_trauma", fact("injury", "fall at home"), True),
    ("lumbar_trauma", fact("injury", "fall, struck the back of the head"), False),
    ("lumbar_trauma", fact("injury", "wrist fracture after a fall"), False),
    ("lumbar_trauma", fact("injury", "lifting strain at work"), False),
    # C6.
    ("suspected_spinal_infection", fact("red_flag", "concern for discitis"), True),
    ("suspected_spinal_infection", fact("red_flag", "suspected epidural abscess"), True),
    ("suspected_spinal_infection", fact("red_flag", "cellulitis infection of the leg"), False),
    ("iv_drug_use", fact("history", "history of IV drug use"), True),
    ("iv_drug_use", fact("history", "injects insulin twice daily"), False),
    ("other_infection_source", fact("history", "UTI"), True),
    # C7-C10.
    ("hardware_failure", fact("imaging", "X-ray lumbar spine", conclusion="Loosening of the L4 pedicle screws"), True),
    ("radiologic_spinal_stenosis", fact("imaging", "CT", conclusion="Severe central canal stenosis at L4-L5"), True),
    ("radiologic_spinal_stenosis", fact("imaging", "CT", conclusion="No significant stenosis"), False),
    ("neurogenic_claudication", fact("red_flag", "neurogenic claudication"), True),
    ("neurogenic_claudication", fact("red_flag", "vascular claudication"), False),
    ("pain_worse_standing_or_extension", fact("red_flag", "pain worse with standing and extension"), True),
    ("spinal_cyst_or_mass", fact("imaging", "MRI", conclusion="Synovial cyst at L4-L5"), True),
    ("spinal_cyst_or_mass", fact("imaging", "Ultrasound knee", conclusion="Baker's cyst"), False),
    # A negation vetoes only its own clause (review of 0.3.0).
    ("radiologic_spinal_stenosis", fact("imaging", "CT", conclusion="Severe central canal stenosis at L4-L5. No significant stenosis at other levels."), True),
    # Negation scope inside a clause: "negative" reaches 2 words, and "but" ends any negation.
    ("neurological_gait_abnormality", fact("exam_finding", "SLR negative bilaterally with ataxic gait"), True),
    ("clonus", fact("red_flag", "no fever but sustained clonus at the left ankle"), True),
    ("pathologic_reflexes", fact("red_flag", "negative Babinski"), False),
    ("clonus", fact("red_flag", "negative for clonus"), False),
    ("positive_bone_scan", fact("imaging", "Bone scan", conclusion="Increased uptake at L3. Otherwise normal."), True),
    ("suspicious_imaging_lesion", fact("imaging", "MRI", conclusion="Lytic lesion in L2. Otherwise unremarkable."), True),
    ("spinal_cyst_or_mass", fact("imaging", "MRI", conclusion="Tarlov cyst at S2. No mass."), True),
    ("unexplained_weight_loss", fact("red_flag", "20 lb weight loss over 3 months, not intentional"), True),
    ("explained_weight_loss", fact("red_flag", "20 lb weight loss over 3 months, not intentional"), False),
    ("lumbar_trauma", fact("injury", "MVC, rear-ended; lumbar strain"), True),
    ("lumbar_trauma", fact("injury", "fell down stairs, twisted ankle, landed on low back"), True),
    # Over-matches the review found.
    ("asymmetric_reflexes", fact("exam_finding", "Achilles reflexes diminished bilaterally"), False),
    ("eligible_evaluation", fact("evaluation", "PT initial evaluation", specialty="Orthopedic physical therapy"), False),
    ("eligible_evaluation", fact("evaluation", "PT evaluation at Center for Orthopedic & Sports Physical Therapy"), False),
    ("eligible_evaluation", fact("evaluation", "ortho visit, referred to physical therapy"), True),
    ("immunosuppressive_condition", fact("history", "uses walking aids"), False),
    ("pagets_disease", fact("history", "Paget's disease of the nipple"), False),
    ("pagets_disease", fact("imaging", "X-ray pelvis", conclusion="Findings of Paget's disease"), True),
    ("body_weight", fact("vital", "Temp 38.6 C", number=38.6, unit="C"), False),
    ("body_weight", fact("vital", "body weight", test="body weight", number=82, unit="kg"), True),
    # A historical course matches; the engine places it only by a date it states, so an undated
    # prior episode never counts (test_policy_engine.py, review finding 10).
    ("rehab_course", fact("rehab_course", "PT 2023 for a prior episode, 12 visits", temporality="historical", count=12), True),
    ("urinary_tract_infection", fact("history", "urinary tract infection", temporality="historical"), True),
    ("medication_trial", fact("medication_trial", "aspirin 81 mg daily", drug="aspirin 81 MG Oral Tablet"), False),
    # Wording the 0.4.0 lists missed (found by a dev-case coverage check; phrased generically here).
    ("saddle_anesthesia", fact("red_flag", "numbness over the groin and inner thighs"), True),
    ("saddle_anesthesia", fact("red_flag", "decreased sensation in the perineum"), True),
    ("saddle_anesthesia", fact("red_flag", "groin pain radiating to the thigh"), False),
    ("urinary_symptoms", fact("red_flag", "retention on review of systems"), True),
    ("urinary_symptoms", fact("red_flag", "fluid retention"), False),
    ("urinary_symptoms", fact("red_flag", "fecal incontinence"), False),
    ("positive_bone_scan", fact("imaging", "bone scan with a focal lesion at L4"), True),
    ("pagets_disease", fact("imaging", "pagetic changes of the pelvis on x-ray"), True),
    ("postop_complication_affecting_adls", fact("red_flag", "post-op wound infection, unable to walk"), True),
    ("postop_complication_affecting_adls", fact("red_flag", "has stopped her post-op walking program"), False),
    # Fact types the extractor's own evaluator accepts for the same thing (GOLD_TYPES in
    # eval/extraction/match.py on the extractor branch) must reach the same evidence type.
    ("rehab_discharge_summary", fact("rehab_course", "discharged from PT after 6 visits", count=6), True),
    ("rehab_discharge_summary", fact("rehab_course", "plan to discharge after 2 more visits", temporality="planned"), False),
    ("rehab_discharge_summary", fact("rehab_discharge_summary", "PT discharge summary"), True),
    ("medication_response", fact("medication_trial", "naproxen 500 mg BID, partial relief", drug="naproxen", response="partial"), True),
    ("medication_response", fact("medication_response", "Pt reports partial relief with naproxen", response="partial"), True),
    ("medication_response", fact("medication_response", "tolerated the physical therapy session well", response="relief"), False),
    ("cancer_history", fact("red_flag", "history of breast cancer"), True),
    ("immunosuppressant_medication", fact("history", "on tacrolimus since kidney transplant"), True),
    ("pain_worse_standing_or_extension", fact("exam_finding", "pain with lumbar extension, worse with prolonged standing"), True),
    ("radiologic_spinal_stenosis_mentioned", fact("red_flag", "MRI showed severe stenosis at L4-5"), True),
    ("radiologic_spinal_stenosis_mentioned", fact("history", "Mr. Lee has known stenosis"), False),
    ("suspicious_imaging_lesion_mentioned", fact("red_flag", "lytic lesion at L2 on CT"), True),
    ("suspicious_imaging_lesion_mentioned", fact("red_flag", "concern for metastatic disease"), False),
    ("positive_bone_scan", fact("red_flag", "bone scan positive at L3"), True),
    ("radiologic_spondylolysis_or_listhesis", fact("imaging", "L4-L5 spondylolisthesis, grade 2"), True),
    ("radiologic_spondylolysis_or_listhesis_mentioned", fact("history", "known spondylolisthesis"), False),
]


@pytest.mark.parametrize("eid,f,expected", CASES, ids=[f"{c[0]}:{c[1]['value']['text']}" for c in CASES])
def test_word_lists_catch_real_wording(eid, f, expected):
    assert (match_fact(f, POLICY["evidence_types"][eid], POLICY) is not None) == expected


@pytest.mark.parametrize("text,course", [
    ("not improving", "unchanged"), ("slightly better", "improving"), ("getting worse", "worsening"),
    ("no change since PT", "unchanged"), ("improved since starting PT, no worse with sitting", "improving"),
    ("much better, persistent mild stiffness", "improving"), ("persistent pain, no better", "unchanged"),
    ("not getting better", "unchanged")])
def test_symptom_course_is_classified(text, course):
    value = match_fact(fact("symptom_course", text), POLICY["evidence_types"]["symptom_course"], POLICY)
    assert value["course"] == course


def test_denials_reach_c2_but_not_other_evidence():
    denied = {"present": False}
    saddle = match_fact(fact("red_flag", "saddle anesthesia", **denied),
                        POLICY["evidence_types"]["saddle_anesthesia"], POLICY)
    assert saddle["present"] is False  # the C2 leaf sees the denial (ADR 0009 conflicts)
    assert match_fact(fact("red_flag", "fever", **denied),
                      POLICY["evidence_types"]["reported_fever"], POLICY) is None


def test_episode_care_leaves_out_structured_prescriptions():
    """Onset resolution counts only care tied to the episode: a base-record prescription is a
    resource fact, and medication_trial care is limited to notes."""
    care = {c["evidence"]: c["sources"] for c in POLICY["evaluation"]["episode_care"]}
    assert care["medication_trial"] == ["note"] and care["eligible_evaluation"] == ["note"]


def test_planned_care_is_never_evidence():
    planned = fact("rehab_course", "refer to PT 2x/wk x 6 wks", temporality="planned")
    assert match_fact(planned, POLICY["evidence_types"]["rehab_course"], POLICY) is None
