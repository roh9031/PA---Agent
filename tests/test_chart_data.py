import copy
import json
import pathlib

import pytest

from data.generators import chart_data as cdm
from data.generators import fhir_builder as fb

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"
BASE_FILE = "Alan10_Clean20_aaaa.json"  # male, born 1996-03-01, last clinical date 2026-05-10
CODES = fb.load_codes()
SCHEMA = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
CHART = SCHEMA["$defs"]["chart_data"]["properties"]


@pytest.fixture
def spec() -> dict:
    """mri-0001's story on the fixture patient (request 2026-06-01; pcp visit day 95, ortho day 7)."""
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    s["base_patient"] |= {"patient_file": BASE_FILE, "sex": "male"}
    s["mri_request_date"] = "2026-06-01"
    return s


def fhir(name: str, days: int, **extra) -> dict:
    return {"finding": name, "days_before_request": days, "documented_in": ["fhir"], **extra}


def base() -> dict:
    return json.loads((FIXTURES / BASE_FILE).read_text(encoding="utf-8"))


def build(s: dict, base_bundle: dict | None = None) -> dict:
    if base_bundle is None:
        return fb.build_case(s, FIXTURES, CODES)
    built = fb.Builder(s, base_bundle, CODES).build()
    assert fb.validate(built, s["case_id"], fb.date.fromisoformat(s["mri_request_date"])) == []
    return built


def resources(bundle: dict, rtype: str) -> list[dict]:
    return [e["resource"] for e in fb.injected(bundle) if e["resource"]["resourceType"] == rtype]


def is_exam(o: dict) -> bool:
    """An injected exam-finding Observation."""
    return (any(t["code"] == "injected" for t in o.get("meta", {}).get("tag", []))
            and any(c["code"] == "exam" for cat in o.get("category", []) for c in cat["coding"]))


def by_url(bundle: dict) -> dict:
    return {e["fullUrl"]: e["resource"] for e in bundle["entry"]}


# --- vocabularies --------------------------------------------------------------------------------

def test_every_finding_has_exactly_one_documentation_class():
    findings = set(SCHEMA["$defs"]["finding"]["enum"])
    classes = [set(cdm.CHART_BACKED), cdm.EXAM, cdm.NOTES_ONLY]
    assert set().union(*classes) == findings
    assert sum(len(c) for c in classes) == len(findings)


def test_schema_enums_match_module():
    item = {k: v["items"]["properties"] for k, v in CHART.items()}
    assert item["labs"]["test"]["enum"] == sorted(cdm.LABS)
    assert item["vitals"]["vital"]["enum"] == sorted(cdm.VITALS)
    assert item["imaging"]["study"]["enum"] == sorted(cdm.IMAGING)
    assert item["imaging"]["shows"]["items"]["enum"] == sorted(cdm.IMAGING_SHOWS)
    assert item["history"]["condition"]["enum"] == sorted(cdm.HISTORY)
    assert item["background_meds"]["for_condition"]["enum"] == sorted(cdm.HISTORY)
    assert item["procedures"]["procedure"]["enum"] == sorted(cdm.PROCEDURES)
    assert item["injuries"]["injury"]["enum"] == sorted(cdm.INJURIES)
    assert item["injuries"]["mechanism"]["enum"] == sorted(cdm.MECHANISMS)
    drugs = item["background_meds"]["name"]["pattern"].split("(")[1].split(")")[0].split("|")
    assert sorted(drugs) == sorted(cdm.BACKGROUND_DRUGS)


def test_every_chart_code_is_verified():
    for test in cdm.LABS:
        assert test in CODES["loinc"]
    for vital in cdm.VITALS:
        assert vital in CODES["loinc"]
    for cpt, modality, _ in cdm.IMAGING.values():
        assert cpt in CODES["cpt"] and modality in CODES["dicom-dcm"]
    for (system, key), *_ in cdm.HISTORY.values():
        assert key in CODES[system]
    for cpt, *_ in cdm.PROCEDURES.values():
        assert cpt in CODES["cpt"]
    for key in cdm.INJURIES.values():
        assert CODES["icd10cm"][key]["billable"]
    assert {k.split()[0] for k in CODES["rxnorm"]} >= set(cdm.BACKGROUND_DRUGS)
    for _, _, specialty, *_ in [*cdm.HISTORY.values(), *cdm.PROCEDURES.values()]:
        assert specialty in fb.SPECIALTY_TEXT
    assert {"radiology", "spine_surgery", "oncology"} <= {p["specialty"] for p in fb.load_roster()}


def test_finding_documented_in_fhir_must_be_in_chart_data(spec):
    spec["findings"] = [fhir("elevated_esr", 7)]
    assert "no chart_data labs item shows it" in cdm.link_problems(spec)[0]
    spec["chart_data"] = {"labs": [{"test": "esr", "days_before_request": 7, "value": 48}]}
    assert cdm.link_problems(spec) == []
    spec["chart_data"]["labs"][0]["days_before_request"] = 8  # wrong day
    assert len(cdm.link_problems(spec)) == 2


def test_chart_evidence_must_be_listed_as_finding(spec):
    spec["chart_data"] = {"labs": [{"test": "esr", "days_before_request": 7, "value": 48}],
                          "vitals": [{"vital": "body_temperature", "days_before_request": 7,
                                      "value": 38.6}],
                          "imaging": [{"study": "xray_lumbar", "days_before_request": 7,
                                       "impression": "Grade 1 L5-S1 spondylolisthesis.",
                                       "shows": ["radiologic_spondylolysis_or_spondylolisthesis"]}]}
    problems = cdm.link_problems(spec)
    assert len(problems) == 3 and all("list it in findings" in p for p in problems)
    spec["findings"] = [fhir("elevated_esr", 7), fhir("fever", 7),
                        fhir("radiologic_spondylolysis_or_spondylolisthesis", 7)]
    assert cdm.link_problems(spec) == []
    spec["findings"][2]["documented_in"] = ["note"]  # the chart shows it, so it is in FHIR
    assert "list it in findings with documented_in \"fhir\"" in cdm.link_problems(spec)[0]


def test_normal_results_show_nothing(spec):
    spec["chart_data"] = {"labs": [{"test": "esr", "days_before_request": 7, "value": 9},
                                   {"test": "crp", "days_before_request": 7, "value": 40}],
                          "vitals": [{"vital": "body_temperature", "days_before_request": 7,
                                      "value": 37.1}],
                          "imaging": [{"study": "xray_lumbar", "days_before_request": 7,
                                       "impression": "No acute osseous abnormality.",
                                       "shows": []}]}
    assert cdm.link_problems(spec) == []


def test_esr_range_depends_on_sex(spec):
    spec["chart_data"] = {"labs": [{"test": "esr", "days_before_request": 7, "value": 18}]}
    assert "list it in findings" in cdm.link_problems(spec)[0]  # high for a man (0-15)
    spec["base_patient"]["sex"] = "female"
    assert cdm.link_problems(spec) == []  # normal for a woman (0-20)
    spec["base_patient"]["sex"] = "any"
    assert "need base_patient.sex" in cdm.link_problems(spec)[0]


def test_history_spans_from_onset(spec):
    spec["chart_data"] = {"history": [{"condition": "prostate_cancer",
                                       "onset_days_before_request": 1460,
                                       "resolved_days_before_request": 1000}]}
    spec["findings"] = [fhir("cancer_history", 30)]  # still history after remission
    assert cdm.link_problems(spec) == []
    spec["findings"] = [fhir("cancer_history", 1500)]  # before the diagnosis
    assert len(cdm.link_problems(spec)) == 2
    spec["base_patient"]["sex"] = "female"
    spec["findings"] = [fhir("cancer_history", 30)]
    assert cdm.link_problems(spec) == ["chart_data history prostate_cancer needs base_patient.sex male"]


def test_uti_counts_only_until_resolved(spec):
    spec["chart_data"] = {"history": [{"condition": "urinary_tract_infection",
                                       "onset_days_before_request": 20,
                                       "resolved_days_before_request": 10}]}
    spec["findings"] = [fhir("iv_drug_use_or_other_infection_source", 15)]
    assert cdm.link_problems(spec) == []
    spec["findings"][0]["days_before_request"] = 5
    assert len(cdm.link_problems(spec)) == 2


def test_ongoing_immunosuppressant_shows_immunosuppression(spec):
    spec["chart_data"] = {"background_meds": [{"name": "tacrolimus 1 mg twice daily",
                                               "start_days_before_request": 900}]}
    assert "shows immunosuppression" in cdm.link_problems(spec)[0]
    spec["chart_data"]["background_meds"][0]["end_days_before_request"] = 400  # an old course
    assert cdm.link_problems(spec) == []  # shows nothing on its own ...
    spec["findings"] = [fhir("immunosuppression", 500)]
    assert cdm.link_problems(spec) == []  # ... but can back the finding while it was taken
    spec["findings"] = [fhir("immunosuppression", 30)]
    assert "no chart_data history or background_meds" in cdm.link_problems(spec)[0]


def test_procedure_shows_either_surgery_finding(spec):
    spec["chart_data"] = {"procedures": [{"procedure": "lumbar_fusion",
                                          "days_before_request": 2000}]}
    assert "prior_lumbar_surgery or recent_spinal_surgery" in cdm.link_problems(spec)[0]
    spec["findings"] = [fhir("prior_lumbar_surgery", 2000)]
    assert cdm.link_problems(spec) == []


def test_notes_only_findings_cannot_be_in_fhir(spec):
    spec["findings"] = [fhir("suspected_malignancy", 7)]
    assert "cannot be documented in FHIR" in cdm.link_problems(spec)[0]
    with pytest.raises(fb.BuildError, match="cannot be documented in FHIR"):
        build(spec)


def test_other_link_checks(spec):
    spec["chart_data"] = {"history": [{"condition": "lupus", "onset_days_before_request": 400},
                                      {"condition": "lupus", "onset_days_before_request": 300}],
                          "background_meds": [{"name": "methotrexate 2.5 mg weekly",
                                               "start_days_before_request": 300,
                                               "end_days_before_request": 100,
                                               "for_condition": "rheumatoid_arthritis"}]}
    spec["findings"] = [fhir("suspected_inflammatory_process", 30)]
    problems = cdm.link_problems(spec)
    assert any("more than once" in p for p in problems)
    assert any("for_condition rheumatoid_arthritis is not in chart_data history" in p
               for p in problems)


def test_every_spec_passes_link_rule():
    for path in sorted((ROOT / "data" / "scenarios").glob("mri-*.json")):
        assert cdm.link_problems(json.loads(path.read_text(encoding="utf-8"))) == [], path.name


# --- builder -------------------------------------------------------------------------------------

def test_imaging_report(spec):
    spec["chart_data"] = {"imaging": [{
        "study": "xray_lumbar", "days_before_request": 20,
        "impression": "Grade 1 anterolisthesis of L5 on S1 with bilateral L5 pars defects.",
        "shows": ["radiologic_spondylolysis_or_spondylolisthesis"]}]}
    spec["findings"] = [fhir("radiologic_spondylolysis_or_spondylolisthesis", 20)]
    spec["documentation"]["notes_count"] = 6
    built = build(spec)
    urls = by_url(built)
    (study,), (report,) = resources(built, "ImagingStudy"), resources(built, "DiagnosticReport")
    assert study["modality"][0]["code"] == "DX"
    assert study["procedureCode"][0]["coding"][0]["code"] == "72100"
    assert report["conclusion"].startswith("Grade 1 anterolisthesis")
    assert report["imagingStudy"][0]["reference"] == f"urn:uuid:{study['id']}"
    assert report["effectiveDateTime"].startswith("2026-05-12")
    enc = urls[report["encounter"]["reference"]]
    assert enc["serviceType"]["text"].startswith("Radiology")
    rad = urls[report["resultsInterpreter"][0]["reference"]]
    assert rad["identifier"][0]["value"].startswith("rad-md-")
    notes = [d for d in resources(built, "DocumentReference")
             if d["type"]["coding"][0]["code"] == "18748-4"]
    assert len(notes) == 1
    assert notes[0]["context"]["related"] == [{"reference": f"urn:uuid:{report['id']}"}]
    # chart-backed findings are recorded by the report, not by an exam Observation
    assert not [o for o in resources(built, "Observation") if is_exam(o)]


def test_esr_lab_at_evaluation_visit(spec):
    spec["chart_data"] = {"labs": [{"test": "esr", "days_before_request": 7, "value": 48}]}
    spec["findings"] = [fhir("elevated_esr", 7)]
    built = build(spec)
    (lab,) = [o for o in resources(built, "Observation")
              if o["category"][0]["coding"][0]["code"] == "laboratory"]
    assert lab["code"]["coding"][0]["code"] == "4537-7"
    assert lab["valueQuantity"] == {"value": 48, "unit": "mm/h",
                                    "system": "http://unitsofmeasure.org", "code": "mm/h"}
    assert lab["interpretation"][0]["coding"][0]["code"] == "H"
    assert lab["referenceRange"][0]["high"]["value"] == 15  # male range
    enc = by_url(built)[lab["encounter"]["reference"]]
    assert enc["serviceType"]["text"] == "Orthopedics"  # the day-7 evaluation
    assert lab["effectiveDateTime"] == "2026-05-25T09:10:00+00:00"  # during the 09:00 visit


def test_lab_on_day_without_visit_gets_nurse_visit(spec):
    spec["chart_data"] = {"labs": [{"test": "crp", "days_before_request": 30, "value": 4},
                                   {"test": "wbc", "days_before_request": 30, "value": 6.1}]}
    built = build(spec)
    labs = [o for o in resources(built, "Observation")
            if o["category"][0]["coding"][0]["code"] == "laboratory"]
    assert {o["interpretation"][0]["coding"][0]["code"] for o in labs} == {"N"}
    (enc,) = {o["encounter"]["reference"] for o in labs}  # one nurse visit for both
    enc = by_url(built)[enc]
    assert enc["serviceType"]["text"] == "Nurse visit (vitals and labs)"
    assert "reasonReference" not in enc


def test_injury_creates_ed_visit_condition_and_note(spec):
    spec["chart_data"] = {"injuries": [{"injury": "lumbar_fracture",
                                        "mechanism": "fall_from_height",
                                        "days_before_request": 12}]}
    spec["findings"] = [fhir("lumbar_trauma", 12)]
    spec["documentation"]["notes_count"] = 6
    built = build(spec)
    urls = by_url(built)
    (cond,) = [c for c in resources(built, "Condition")
               if c["code"]["coding"][0]["code"] == "S32.009A"]
    enc = urls[cond["encounter"]["reference"]]
    assert enc["class"]["code"] == "EMER" and cond["clinicalStatus"]["coding"][0]["code"] == "active"
    assert enc["reasonReference"] == [{"reference": f"urn:uuid:{cond['id']}"}]
    assert cond["note"] == [{"text": "Mechanism: Fall from height"}]
    assert any(d["type"]["coding"][0]["code"] == "34111-5"
               and d["context"]["encounter"][0]["reference"] == f"urn:uuid:{enc['id']}"
               for d in resources(built, "DocumentReference"))


def test_injury_on_ed_evaluation_day_reuses_that_visit(spec):
    spec["evaluations"].append({"specialty": "emergency_medicine", "days_before_request": 12})
    spec["chart_data"] = {"injuries": [{"injury": "lower_back_injury", "mechanism": "fall",
                                        "days_before_request": 12}]}
    spec["findings"] = [fhir("lumbar_trauma", 12)]
    built = build(spec)
    assert len([e for e in resources(built, "Encounter")
                if e["serviceType"]["text"] == "Emergency medicine"]) == 1


def test_historical_surgery_years_before_request(spec):
    spec["chart_data"] = {"procedures": [{"procedure": "lumbar_fusion", "days_before_request": 2000,
                                          "level": "L4-L5"}]}
    spec["findings"] = [fhir("prior_lumbar_surgery", 2000)]
    spec["documentation"]["notes_count"] = 6
    built = build(spec)
    urls = by_url(built)
    (proc,) = [p for p in resources(built, "Procedure") if p["code"]["coding"][0]["code"] == "22612"]
    assert proc["performedPeriod"]["start"].startswith("2020-12-09")
    assert proc["note"] == [{"text": "Level: L4-L5"}]
    enc = urls[proc["encounter"]["reference"]]
    assert enc["class"]["code"] == "IMP" and enc["period"]["end"].startswith("2020-12-12")
    assert "reasonReference" not in enc  # years before this back-pain episode
    surgeon = urls[proc["performer"][0]["actor"]["reference"]]
    assert surgeon["identifier"][0]["value"].startswith("spine-md-")
    (op,) = [d for d in resources(built, "DocumentReference")
             if d["type"]["coding"][0]["code"] == "11504-8"]
    assert op["context"]["related"] == [{"reference": f"urn:uuid:{proc['id']}"}]


def test_surgery_stay_after_request_fails(spec):
    spec["chart_data"] = {"procedures": [{"procedure": "lumbar_fusion", "days_before_request": 1}]}
    spec["findings"] = [fhir("recent_spinal_surgery", 1)]
    with pytest.raises(fb.BuildError, match="ends after mri_request_date"):
        build(spec)


def test_history_condition_and_background_med(spec):
    spec["chart_data"] = {
        "history": [{"condition": "rheumatoid_arthritis", "onset_days_before_request": 3000}],
        "background_meds": [{"name": "methotrexate 2.5 mg 6 tablets weekly",
                             "start_days_before_request": 2900,
                             "for_condition": "rheumatoid_arthritis"}]}
    spec["findings"] = [fhir("suspected_inflammatory_process", 95),
                        fhir("immunosuppression", 95)]
    built = build(spec)
    urls = by_url(built)
    (ra,) = [c for c in resources(built, "Condition") if c["code"]["coding"][0]["code"] == "M06.9"]
    assert ra["category"][0]["coding"][0]["code"] == "problem-list-item"
    assert ra["onsetDateTime"].startswith("2018-03-15")
    assert urls[ra["asserter"]["reference"]]["identifier"][0]["value"].startswith("rheum-md-")
    (mtx,) = [m for m in resources(built, "MedicationRequest")
              if m["medicationCodeableConcept"]["coding"][0]["code"] == "105585"]
    assert mtx["status"] == "active" and "end" not in mtx["dispenseRequest"]["validityPeriod"]
    assert mtx["reasonReference"] == [{"reference": f"urn:uuid:{ra['id']}"}]
    assert mtx["requester"] == ra["asserter"]


def test_resolved_cancer_is_in_remission(spec):
    spec["chart_data"] = {"history": [{"condition": "prostate_cancer",
                                       "onset_days_before_request": 1460,
                                       "resolved_days_before_request": 1100}]}
    spec["findings"] = [fhir("cancer_history", 95)]
    built = build(spec)
    (c,) = [c for c in resources(built, "Condition") if c["code"]["coding"][0]["code"] == "C61"]
    assert c["clinicalStatus"]["coding"][0]["code"] == "remission"
    assert c["abatementDateTime"].startswith("2023-05-28")


def test_chart_data_before_birth_fails(spec):
    spec["chart_data"] = {"history": [{"condition": "lupus", "onset_days_before_request": 12000}]}
    spec["findings"] = [fhir("suspected_inflammatory_process", 95)]
    with pytest.raises(fb.BuildError, match="before the patient's birth"):
        build(spec)


def weighed(bundle: dict, day: str, kg: float) -> dict:
    b = copy.deepcopy(bundle)
    patient = next(e for e in b["entry"] if e["resource"]["resourceType"] == "Patient")
    b["entry"].append({"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000001", "resource": {
        "resourceType": "Observation", "id": "00000000-0000-4000-8000-000000000001",
        "status": "final", "code": {"coding": [{"system": "http://loinc.org", "code": "29463-7"}]},
        "subject": {"reference": patient["fullUrl"]}, "effectiveDateTime": f"{day}T10:00:00+00:00",
        "valueQuantity": {"value": kg, "unit": "kg"}}, "request": {"method": "POST",
                                                                  "url": "Observation"}})
    return b


def test_weight_loss_from_base_weight(spec):
    spec["chart_data"] = {"vitals": [
        {"vital": "body_weight", "days_before_request": 95, "change_percent": -1},
        {"vital": "body_weight", "days_before_request": 7, "change_percent": -8}]}
    spec["findings"] = [fhir("unexplained_weight_loss", 7)]
    built = build(spec, weighed(base(), "2025-11-01", 80.0))
    weights = sorted((o["effectiveDateTime"], o["valueQuantity"]["value"])
                     for o in resources(built, "Observation")
                     if o["code"]["coding"][0]["code"] == "29463-7")
    assert [w for _, w in weights] == [79.2, 73.6]


def test_explained_weight_loss_is_backed_by_the_same_drop(spec):
    spec["chart_data"] = {"vitals": [{"vital": "body_weight", "days_before_request": 7,
                                      "change_percent": -8}]}
    explained = {"finding": "weight_loss_explained", "days_before_request": 7,
                 "detail": "intentional_diet", "documented_in": ["fhir", "note"]}
    spec["findings"] = [explained]
    assert cdm.link_problems(spec) == []
    spec["findings"] = []  # without the documented cause the drop is unexplained weight loss
    assert "shows unexplained_weight_loss" in cdm.link_problems(spec)[0]
    spec["findings"] = [explained | {"documented_in": ["fhir"]}]
    assert "needs documented_in \"note\"" in cdm.link_problems(spec)[0]
    spec["findings"] = [explained, fhir("unexplained_weight_loss", 7)]
    assert any("choose one" in p for p in cdm.link_problems(spec))


def test_weight_series_needs_a_base_weight_before_it(spec):
    spec["chart_data"] = {"vitals": [{"vital": "body_weight", "days_before_request": 7,
                                      "change_percent": -2}]}
    with pytest.raises(fb.BuildError, match="no base body weight before"):
        build(spec, base())
    with pytest.raises(fb.BuildError, match="fall inside the injected weight series"):
        build(spec, weighed(weighed(base(), "2025-11-01", 80.0), "2026-05-26", 79.0))


def test_fever_vital(spec):
    spec["chart_data"] = {"vitals": [{"vital": "body_temperature", "days_before_request": 7,
                                      "value": 38.6}]}
    spec["findings"] = [fhir("fever", 7)]
    (t,) = [o for o in resources(build(spec), "Observation")
            if o["code"]["coding"][0]["code"] == "8310-5"]
    assert t["valueQuantity"]["value"] == 38.6 and t["valueQuantity"]["unit"] == "Cel"


def test_exam_findings_unchanged(spec):
    spec["findings"] = [fhir("clonus", 7)]
    obs = [o for o in resources(build(spec), "Observation") if is_exam(o)]
    assert [o["code"]["coding"][0]["code"] for o in obs] == ["36649002"]  # SNOMED Clonus


def test_exam_finding_at_radiology_visit_fails(spec):
    spec["chart_data"] = {"imaging": [{"study": "xray_lumbar", "days_before_request": 20,
                                       "impression": "No acute abnormality.", "shows": []}]}
    spec["findings"] = [fhir("clonus", 20)]
    with pytest.raises(fb.BuildError, match="no in-person visit"):
        build(spec)


def test_summary_describes_chart_resources(spec):
    spec["chart_data"] = {"labs": [{"test": "esr", "days_before_request": 7, "value": 48}],
                          "imaging": [{"study": "ct_lumbar", "days_before_request": 20,
                                       "impression": "Severe central canal stenosis at L4-5.",
                                       "shows": ["radiologic_spinal_stenosis"]}]}
    spec["findings"] = [fhir("elevated_esr", 7), fhir("radiologic_spinal_stenosis", 20)]
    text = "\n".join(fb.summarize(build(spec)))
    assert "CT CT lumbar spine without contrast" in text
    assert "CPT 72131 report: Severe central canal stenosis at L4-5." in text
    assert "= 48 mm/h (High)" in text


def test_schema_example_passes_link_rule():
    example = json.loads((ROOT / "schemas" / "examples" / "scenario_spec.example.json")
                         .read_text(encoding="utf-8"))
    assert example["chart_data"] and cdm.link_problems(example) == []


def test_notes_and_chart_items_are_timed_inside_their_encounter(spec):
    spec["episode"]["pain_scores"].append({"days_before_request": 60, "score": 7})  # a phone call
    spec["chart_data"] = {"injuries": [{"injury": "lower_back_injury", "mechanism": "fall",
                                        "days_before_request": 12}],
                          "vitals": [{"vital": "body_temperature", "days_before_request": 12,
                                      "value": 37.0}]}
    spec["findings"] = [fhir("lumbar_trauma", 12)]
    spec["documentation"]["notes_count"] = 7
    built = build(spec)
    urls = by_url(built)
    for doc in resources(built, "DocumentReference"):
        period = urls[doc["context"]["encounter"][0]["reference"]]["period"]
        assert doc["context"]["period"]["start"] == period["start"]
        assert doc["date"] >= period["end"][:10] + "T12:00:00" or doc["date"] == period["end"]
    for obs in resources(built, "Observation"):
        period = urls[obs["encounter"]["reference"]]["period"]
        assert period["start"] <= obs["effectiveDateTime"] <= period["end"], obs["code"]["text"]


# --- history.from_base -----------------------------------------------------------------------------

def with_condition(bundle: dict, text: str, onset: str) -> dict:
    b = copy.deepcopy(bundle)
    patient = next(e for e in b["entry"] if e["resource"]["resourceType"] == "Patient")
    uid = "00000000-0000-4000-8000-0000000000c1"
    b["entry"].append({"fullUrl": f"urn:uuid:{uid}", "resource": {
        "resourceType": "Condition", "id": uid,
        "code": {"coding": [{"system": "http://snomed.info/sct", "code": "254637007",
                             "display": text}], "text": text},
        "subject": {"reference": patient["fullUrl"]}, "onsetDateTime": f"{onset}T10:00:00+00:00",
        "recordedDate": f"{onset}T10:00:00+00:00"}, "request": {"method": "POST", "url": "Condition"}})
    return b


@pytest.fixture
def from_base_spec(spec) -> dict:
    spec["base_patient"]["allowed_confounders"] = ["cancer"]
    spec["chart_data"] = {"history": [{"from_base": "cancer"}]}
    spec["findings"] = [fhir("cancer_history", 7)]
    return spec


def test_from_base_link_rule(from_base_spec):
    assert cdm.link_problems(from_base_spec) == []  # any finding day before the base is read
    assert cdm.link_problems(from_base_spec, {"cancer": 400}) == []
    assert len(cdm.link_problems(from_base_spec, {"cancer": 5})) == 2  # finding before the onset
    from_base_spec["findings"] = []
    assert "base cancer history shows cancer_history" in cdm.link_problems(from_base_spec)[0]
    from_base_spec["findings"] = [fhir("cancer_history", 7)]
    from_base_spec["base_patient"]["allowed_confounders"] = []
    assert "needs 'cancer' in base_patient.allowed_confounders" in cdm.link_problems(
        from_base_spec)[0]


def test_from_base_schema_forbids_injected_fields(from_base_spec):
    from jsonschema import Draft202012Validator
    v = Draft202012Validator(SCHEMA)
    assert not list(v.iter_errors(from_base_spec))
    from_base_spec["chart_data"]["history"][0]["onset_days_before_request"] = 400
    assert list(v.iter_errors(from_base_spec))
    from_base_spec["chart_data"]["history"] = [{"condition": "lupus"}]  # injected needs onset
    assert list(v.iter_errors(from_base_spec))


def test_from_base_uses_base_condition_and_injects_nothing(from_base_spec):
    b = with_condition(base(), "Malignant neoplasm of breast (disorder)", "2022-03-01")
    built = build(from_base_spec, b)
    assert not [c for c in resources(built, "Condition")
                if c["category"][0]["coding"][0]["code"] == "problem-list-item"]
    assert fb.Builder(from_base_spec, b, CODES).base_history() == {"cancer": 1553}


def test_from_base_missing_condition_fails(from_base_spec):
    with pytest.raises(fb.BuildError, match="has no cancer Condition"):
        build(from_base_spec, base())
    benign = with_condition(base(), "Benign neoplasm of skin (disorder)", "2022-03-01")
    with pytest.raises(fb.BuildError, match="has no cancer Condition"):  # confounders.yaml exclude
        build(from_base_spec, benign)


def test_from_base_finding_before_base_onset_fails(from_base_spec):
    b = with_condition(base(), "Malignant neoplasm of breast (disorder)", "2026-05-30")
    with pytest.raises(fb.BuildError, match="findings and chart_data disagree"):
        build(from_base_spec, b)


def test_selector_needs_matching_condition_for_from_base(from_base_spec):
    from data.generators import select_base_patients as sel
    from_base_spec["split"] = "dev"
    patient = {"split": "dev", "gender": "male", "category": "cancer", "flags": [],
               "base_conditions": []}  # e.g. matched only through chemotherapy procedures
    assert not sel.fits(from_base_spec, patient)
    assert sel.fits(from_base_spec, patient | {"base_conditions": ["cancer"]})


# --- exam findings: clinical wording, never the spec's finding names -----------------------------

def _details() -> dict[str, list[str]]:
    """Schema detail vocabulary per finding."""
    out = {}
    for rule in SCHEMA["$defs"]["finding_entry"]["allOf"]:
        cond = rule["if"]["properties"]["finding"]
        names = [cond["const"]] if "const" in cond else cond.get("enum", [])
        enum = rule["then"].get("properties", {}).get("detail", {}).get("enum")
        for name in names if enum else []:
            out[name] = enum
    return out


def test_every_exam_finding_and_detail_has_clinical_wording():
    details = _details()
    assert set(cdm.EXAM_RECORD) == cdm.EXAM
    for name, rows in cdm.EXAM_RECORD.items():
        assert None in rows, name  # a spec may omit the detail
        assert set(rows) - {None} <= set(details.get(name, [])), name
        for d in details.get(name, []):
            assert d in rows, (name, d)
        for key, text in rows.values():
            assert key is None or key in CODES["snomed"], key  # only verified codes
    probe = {"entry": [{"resource": {"resourceType": "Observation", "id": f"{n}-{d}",
                                     "code": {"text": t}}}
                       for n, rows in cdm.EXAM_RECORD.items() for d, (_, t) in rows.items()]}
    assert cdm.finding_name_leaks(probe, CODES["snomed"]) == []
    # no text merely restates a multi-word finding name (only a real SNOMED term may equal one)
    for name, rows in cdm.EXAM_RECORD.items():
        for key, text in rows.values():
            if "_" in name and text.lower() == name.replace("_", " "):
                assert key and CODES["snomed"][key]["display"] == text, (name, text)


def test_exam_observations_use_clinical_wording(spec):
    details = _details()
    spec["findings"] = []
    for name in sorted(cdm.EXAM):
        for d in details.get(name, [None]):
            f = fhir(name, 7, **({"detail": d} if d else {}))
            if name == "muscle_weakness":
                f["value"] = 3
            spec["findings"].append(f)
    built = build(spec)  # build() asserts fb.validate, which includes the finding-name check
    obs = [o for o in resources(built, "Observation") if is_exam(o)]
    assert len(obs) == len(spec["findings"])
    assert cdm.finding_name_leaks(built, CODES["snomed"]) == []
    texts = {o["code"]["text"] for o in obs}
    assert {"Babinski sign positive (extensor plantar response)", "Steppage gait (foot drop)",
            "Low back pain worse with standing and lumbar extension"} <= texts
    for o in obs:
        assert all(c["system"] == "http://snomed.info/sct" for c in o["code"].get("coding", []))
        assert "note" not in o  # the detail is in the wording, not a "detail: ..." note


def test_finding_name_leak_check_catches_category_names():
    leaked = {"resourceType": "Observation", "id": "x",
              "code": {"coding": [{"system": "urn:x", "code": "x",
                                   "display": "pain worse standing or extension"}],
                       "text": "Positive: wide_based_gait_or_abnormal_romberg"}}
    found = cdm.finding_name_leaks({"entry": [{"resource": leaked}]}, CODES["snomed"])
    assert len(found) == 2
    fine = {"resourceType": "Observation", "id": "y",
            "code": {"text": "Antalgic gait"}, "valueString": "clonus"}
    assert cdm.finding_name_leaks({"entry": [{"resource": fine}]}, CODES["snomed"]) == []


BUILT = ROOT / "data" / "synthea" / "built"


@pytest.mark.skipif(not list(BUILT.glob("mri-*.json")), reason="no built bundles (gitignored)")
def test_no_built_bundle_shows_a_spec_finding_name():
    problems = {}
    for path in sorted(BUILT.glob("mri-*.json")):
        leaks = cdm.finding_name_leaks(json.loads(path.read_text(encoding="utf-8")),
                                       CODES["snomed"])
        if leaks:
            problems[path.name] = leaks[:3]
    assert problems == {}
