import copy
import json
import pathlib
from collections import Counter
from datetime import date

import pytest

from data.generators import fhir_builder as fb

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"
BASE_FILE = "Alan10_Clean20_aaaa.json"  # last clinical date 2026-05-10
CODES = fb.load_codes()


@pytest.fixture
def spec() -> dict:
    """mri-0001's clinical story, re-assigned to the tiny fixture patient."""
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    s["base_patient"]["patient_file"] = BASE_FILE
    s["mri_request_date"] = "2026-06-01"
    return s


def build(s: dict) -> dict:
    return fb.build_case(s, FIXTURES, CODES)


def injected(bundle: dict, rtype: str | None = None) -> list[dict]:
    return [e["resource"] for e in fb.injected(bundle)
            if rtype is None or e["resource"]["resourceType"] == rtype]


def codings(node) -> list[dict]:
    out = []
    if isinstance(node, dict):
        if "system" in node and "code" in node:
            out.append(node)
        for v in node.values():
            out += codings(v)
    elif isinstance(node, list):
        for v in node:
            out += codings(v)
    return out


# --- structure and rules -------------------------------------------------------------------------

def test_builds_and_validates(spec):
    bundle = build(spec)
    assert fb.validate(bundle, spec["case_id"], date(2026, 6, 1)) == []
    base_count = len(json.loads((FIXTURES / BASE_FILE).read_text(encoding="utf-8"))["entry"])
    assert len(bundle["entry"]) == base_count + len(fb.injected(bundle))


def test_build_is_deterministic(spec):
    assert build(spec) == build(copy.deepcopy(spec))


def test_ids_are_uuid5_of_case_and_key(spec):
    b = fb.Builder(spec, json.loads((FIXTURES / BASE_FILE).read_text(encoding="utf-8")), CODES)
    assert b.uid("orderer") == fb.Builder(spec, b.base, CODES).uid("orderer")
    other = copy.deepcopy(spec) | {"case_id": "mri-0999"}
    assert fb.Builder(other, b.base, CODES).uid("orderer") != b.uid("orderer")


def test_every_injected_entry_is_tagged_and_has_request(spec):
    bundle = build(spec)
    for e in fb.injected(bundle):
        tags = e["resource"]["meta"]["tag"]
        assert {"system": fb.CASE_SYSTEM, "code": spec["case_id"]} in tags
        assert e["request"]["method"] == "POST" and e["request"]["url"] == e["resource"]["resourceType"]
        assert e["fullUrl"] == f"urn:uuid:{e['resource']['id']}"


def test_shared_resources_are_conditional(spec):
    bundle = build(spec)
    conditional = {e["resource"]["resourceType"] for e in fb.injected(bundle)
                   if "ifNoneExist" in e["request"]}
    assert conditional == {"Practitioner", "PractitionerRole", "Organization"}


def test_standard_codes_only_from_verified_table(spec):
    spec["findings"] = [{"finding": "muscle_weakness", "days_before_request": 7, "value": 3,
                         "documented_in": ["fhir"]}]
    verified = {(CODES["systems"][name], entry["code"])
                for name, entries in CODES.items()
                if name in CODES["systems"] for entry in entries.values()}
    for c in codings(injected(build(spec))):
        if c["system"].startswith("urn:pa-agent:") or c["system"] == "http://unitsofmeasure.org":
            continue
        assert (c["system"], c["code"]) in verified, c


def test_no_injected_date_after_request(spec):
    bundle = build(spec)
    for r in injected(bundle):
        dates: list[str] = []
        fb.walk_dates(r, None, dates, {})
        assert all(d <= "2026-06-01" for d in dates), r["resourceType"]


def test_base_resource_after_request_date_fails(spec):
    spec["mri_request_date"] = "2026-04-01"  # fixture has encounters through 2026-05-10
    with pytest.raises(fb.BuildError, match="base resource date"):
        build(spec)


def test_admin_resources_do_not_block_build(spec):
    # The fixture's EOB billablePeriod runs to 2027 and Provenance is dated 2026-10-28.
    assert build(spec)


def test_unassigned_spec_rejected(spec):
    spec["base_patient"]["patient_file"] = None
    with pytest.raises(fb.BuildError, match="not assigned"):
        fb.Builder(spec, {}, CODES)


# --- content -------------------------------------------------------------------------------------

def test_conditions(spec):
    conds = {c["code"]["coding"][0]["code"]: c for c in injected(build(spec), "Condition")}
    lbp = conds["M54.50"]
    assert [c["code"] for c in lbp["code"]["coding"]] == ["M54.50", "279039007"]
    assert lbp["onsetDateTime"].startswith("2026-02-23")  # 98 days before 2026-06-01
    assert lbp["recordedDate"].startswith("2026-02-26")  # first evaluation, 95 days before
    assert conds["M54.16"]["code"]["text"] == "Lumbar radiculopathy, left"


def test_axial_pain_has_no_radiculopathy(spec):
    spec["episode"]["pain_type"] = "axial"
    codes = {c["code"]["coding"][0]["code"] for c in injected(build(spec), "Condition")}
    assert codes == {"M54.50"}


def test_pt_visits_and_procedures(spec):
    bundle = build(spec)
    procs = sorted(injected(bundle, "Procedure"), key=lambda p: p["performedPeriod"]["start"])
    assert [p["code"]["coding"][0]["code"] for p in procs] == ["97162"] + ["97110"] * 5
    pt_encounters = [e for e in injected(bundle, "Encounter")
                     if e["serviceType"]["text"] == "Physical therapy"]
    assert len(pt_encounters) == 6
    pracs = {p["qualification"][0]["code"]["text"] for p in injected(bundle, "Practitioner")}
    assert "PT" in pracs and pracs - {"PT"} <= {"MD", "DO"}


def test_orderer_does_their_own_specialty_evaluation(spec):
    bundle = build(spec)
    orderer = next(r for r in injected(bundle, "ServiceRequest"))["requester"]["reference"]
    ortho = next(e for e in injected(bundle, "Encounter")
                 if e["serviceType"]["text"] == "Orthopedics")
    assert ortho["participant"][0]["individual"]["reference"] == orderer
    assert len(injected(bundle, "Practitioner")) == 3  # orderer (ortho), PCP, PT


def test_chiropractor_orderer_treats_and_orders(spec):
    spec["order"] = {"orderer_credential": "DC", "orderer_specialty": "chiropractic"}
    spec["rehab_courses"][0]["kind"] = "chiropractic"
    spec["rehab_courses"][0]["visits_days_before_request"].append(7)  # orders within 14 days
    bundle = build(spec)
    orderer = injected(bundle, "ServiceRequest")[0]["requester"]["reference"]
    procs = injected(bundle, "Procedure")
    assert {p["code"]["coding"][0]["code"] for p in procs} == {"98940"}
    assert {p["performer"][0]["actor"]["reference"] for p in procs} == {orderer}
    dc = next(p for p in injected(bundle, "Practitioner") if p["id"] in orderer)
    assert dc["qualification"][0]["code"]["coding"][0] == {
        "system": fb.LOCAL["credential"], "code": "DC", "display": "Doctor of Chiropractic"}


def test_facility_organization(spec):
    spec["rehab_courses"][0]["facility"] = "cospt_back_neck"
    bundle = build(spec)
    orgs = {o["name"]: o for o in injected(bundle, "Organization")}
    cospt = orgs[fb.FACILITY_NAMES["cospt_back_neck"]]
    pt_enc = [e for e in injected(bundle, "Encounter") if e["serviceType"]["text"] == "Physical therapy"]
    assert all(e["serviceProvider"]["reference"] == f"urn:uuid:{cospt['id']}" for e in pt_enc)


def test_no_facility_no_organization(spec):
    assert {o["name"] for o in injected(build(spec), "Organization")} == {"Capital Health Plan"}


def test_coverage_and_order(spec):
    bundle = build(spec)
    cov = injected(bundle, "Coverage")[0]
    payor = injected(bundle, "Organization")[0]
    assert cov["payor"][0]["reference"] == f"urn:uuid:{payor['id']}"
    assert cov["type"]["coding"][0]["code"] == "HIP"
    order = injected(bundle, "ServiceRequest")[0]
    assert order["code"]["coding"][0]["code"] == spec["cpt"]
    assert order["insurance"][0]["reference"] == f"urn:uuid:{cov['id']}"


def test_mri_ordered_at_orderers_latest_visit(spec):
    bundle = build(spec)
    order = injected(bundle, "ServiceRequest")[0]
    ortho = next(e for e in injected(bundle, "Encounter") if e["serviceType"]["text"] == "Orthopedics")
    assert order["encounter"]["reference"] == f"urn:uuid:{ortho['id']}"
    assert order["authoredOn"].startswith("2026-05-25")  # visit 7 days before the PA submission


def test_orderer_without_visit_fails(spec):
    spec["order"]["orderer_specialty"] = "neurology"  # no neurology evaluation in the spec
    with pytest.raises(fb.BuildError, match="no visit at which to order"):
        build(spec)


def test_medications(spec):
    meds = {m["medicationCodeableConcept"]["coding"][0]["code"]: m
            for m in injected(build(spec), "MedicationRequest")}
    assert set(meds) == {"198014", "828348"}
    naproxen, cyclo = meds["198014"], meds["828348"]
    assert naproxen["authoredOn"].startswith("2026-02-26") and "encounter" in naproxen
    assert cyclo["authoredOn"].startswith("2026-04-02") and "encounter" not in cyclo  # no visit
    assert cyclo["requester"] == naproxen["requester"]  # latest evaluation before start: PCP
    assert cyclo["dosageInstruction"][0]["text"] == "PO qHS"


def test_medication_before_any_evaluation_is_patient_reported(spec):
    spec["medication_trials"][0]["start_days_before_request"] = 97  # first evaluation is day 95
    bundle = build(spec)
    naproxen = next(m for m in injected(bundle, "MedicationRequest")
                    if m["medicationCodeableConcept"]["coding"][0]["code"] == "198014")
    assert naproxen["reportedBoolean"] is True and "encounter" not in naproxen
    patient = next(e for e in bundle["entry"] if e["resource"]["resourceType"] == "Patient")
    assert naproxen["requester"]["reference"] == patient["fullUrl"]


def test_unverified_medication_fails(spec):
    spec["medication_trials"][0]["name"] = "diclofenac 75 mg PO BID"
    with pytest.raises(fb.BuildError, match="no verified RxNorm code"):
        build(spec)


def test_spec_rxnorm_must_match_verified(spec):
    spec["medication_trials"][0]["rxnorm"] = "311915"  # delayed-release naproxen
    with pytest.raises(fb.BuildError, match="does not match verified 198014"):
        build(spec)


def test_pain_scores(spec):
    obs = [o for o in injected(build(spec), "Observation") if o["code"]["coding"][0]["code"] == "72514-3"]
    assert sorted((o["effectiveDateTime"][:10], o["valueQuantity"]["value"]) for o in obs) == [
        ("2026-02-26", 7), ("2026-04-22", 7), ("2026-05-25", 6)]
    assert all("encounter" in o for o in obs)


def test_pain_score_without_visit_gets_pcp_telephone_encounter(spec):
    bundle = build(spec)
    by_id = {f"urn:uuid:{r['id']}": r for r in injected(bundle)}
    obs = next(o for o in injected(bundle, "Observation") if o["effectiveDateTime"].startswith("2026-04-22"))
    phone = by_id[obs["encounter"]["reference"]]
    assert phone["class"]["code"] == "VR"
    assert phone["type"][0]["coding"][0]["code"] == "185317003"
    pcp = next(e for e in injected(bundle, "Encounter") if e["serviceType"]["text"] == "Primary care")
    assert phone["participant"] == pcp["participant"]  # the patient's PCP
    assert phone["period"]["start"] <= obs["effectiveDateTime"] <= phone["period"]["end"]


def test_finding_needs_in_person_visit(spec):
    spec["findings"] = [{"finding": "clonus", "days_before_request": 40, "documented_in": ["fhir"]}]
    with pytest.raises(fb.BuildError, match="no in-person visit"):
        build(spec)  # day 40 only has the telephone follow-up


def test_findings_only_when_documented_in_fhir(spec):
    spec["findings"] = [
        {"finding": "muscle_weakness", "days_before_request": 7, "value": 3,
         "detail": "ankle_dorsiflexion", "documented_in": ["fhir", "note"]},
        {"finding": "saddle_anesthesia", "days_before_request": 7, "documented_in": ["note"]},
    ]
    obs = [o for o in injected(build(spec), "Observation") if o["category"][0]["coding"][0]["code"] == "exam"]
    assert len(obs) == 1
    assert obs[0]["valueInteger"] == 3
    assert obs[0]["code"]["text"] == "Ankle dorsiflexion strength (MRC grade)"
    assert obs[0]["code"]["coding"][0] == {"system": "http://snomed.info/sct", "code": "26544005",
                                           "display": "Muscle weakness"}
    assert "note" not in obs[0]


def _role(credential: str) -> str:
    return "physician" if credential in ("MD", "DO") else credential


def _plan(bundle: dict) -> list[tuple[str, str, str]]:
    by_id = {f"urn:uuid:{r['id']}": r for r in injected(bundle)}
    return [(s["date"][:10], s["description"],
             _role(by_id[s["author"][0]["reference"]]["qualification"][0]["code"]["text"]))
            for s in injected(bundle, "DocumentReference")]


def test_note_slot_plan(spec):
    bundle = build(spec)
    assert _plan(bundle) == [
        ("2026-02-26", "PCP progress note", "physician"),
        ("2026-03-09", "PT initial evaluation", "PT"),
        ("2026-04-13", "PT discharge summary", "PT"),
        ("2026-04-22", "PCP telephone follow-up note", "physician"),
        ("2026-05-25", "Orthopedic consult note", "physician"),
    ]
    slots = injected(bundle, "DocumentReference")
    assert [s["identifier"][0]["value"] for s in slots] == [f"mri-0001:note-{i}" for i in range(5)]
    encounters = {f"urn:uuid:{e['id']}": e for e in injected(bundle, "Encounter")}
    for s in slots:
        enc = encounters[s["context"]["encounter"][0]["reference"]]
        assert enc["period"]["start"][:10] == s["date"][:10]


def test_no_discharge_summary_slot_without_discharge_summary(spec):
    spec["rehab_courses"][0]["discharge_summary"] = False
    labels = [p[1] for p in _plan(build(spec))]
    assert "PT discharge summary" not in labels
    assert labels.count("PT progress note") == 1  # the freed slot goes to a progress note


def test_progress_notes_spread_across_course(spec):
    spec["documentation"]["notes_count"] = 7
    dates = [p[0] for p in _plan(build(spec)) if p[1] == "PT progress note"]
    # Middle visits 03-16..04-06; with the initial evaluation (03-09) and discharge summary (04-13)
    # this gives a PT note every two weeks.
    assert dates == ["2026-03-23", "2026-04-06"]


def test_ed_visit_gets_provider_triage_and_nursing_notes(spec):
    spec["order"] = {"orderer_credential": "DO", "orderer_specialty": "emergency_medicine"}
    spec["evaluations"] = [{"specialty": "emergency_medicine", "days_before_request": 0}]
    spec["rehab_courses"], spec["medication_trials"] = [], []
    spec["episode"]["pain_scores"] = [{"days_before_request": 0, "score": 9}]
    spec["documentation"]["notes_count"] = 3
    assert _plan(build(spec)) == [("2026-06-01", "ED provider note", "physician"),
                                  ("2026-06-01", "ED triage note", "RN"),
                                  ("2026-06-01", "ED nursing note", "RN")]


def test_too_many_notes_for_the_visits_fails(spec):
    spec["documentation"]["notes_count"] = 8
    spec["rehab_courses"] = []
    with pytest.raises(fb.BuildError, match="notes_count is 8 but only"):
        build(spec)


def test_empty_note_slots_detected(spec):
    bundle = build(spec)
    assert len(fb.empty_note_slots(bundle)) == spec["documentation"]["notes_count"]
    for s in injected(bundle, "DocumentReference"):
        s["content"][0]["attachment"]["data"] = "dGV4dA=="
    assert fb.empty_note_slots(bundle) == []


# --- validator -----------------------------------------------------------------------------------

def test_validator_catches_problems(spec):
    good = build(spec)
    req = date(2026, 6, 1)

    dup = copy.deepcopy(good)
    dup["entry"].append(copy.deepcopy(dup["entry"][-1]))
    assert any("duplicate fullUrls" in p for p in fb.validate(dup, "mri-0001", req))

    dangling = copy.deepcopy(good)
    order = next(e for e in fb.injected(dangling) if e["resource"]["resourceType"] == "ServiceRequest")
    order["resource"]["requester"] = {"reference": "urn:uuid:not-in-bundle"}
    assert any("unresolved reference urn:uuid:not-in-bundle" in p
               for p in fb.validate(dangling, "mri-0001", req))

    no_request = copy.deepcopy(good)
    del fb.injected(no_request)[0]["request"]
    assert any("missing request" in p for p in fb.validate(no_request, "mri-0001", req))

    late = copy.deepcopy(good)
    order = next(e for e in fb.injected(late) if e["resource"]["resourceType"] == "ServiceRequest")
    order["resource"]["authoredOn"] = "2026-06-02T09:00:00+00:00"
    assert any("after request date" in p for p in fb.validate(late, "mri-0001", req))

    wrong_case = fb.validate(good, "mri-0002", req)
    assert any("without case-id tag mri-0002" in p for p in wrong_case)


def test_validator_accepts_contained_and_conditional_references():
    bundle = {"type": "transaction", "entry": [{
        "fullUrl": "urn:uuid:1", "request": {"method": "POST", "url": "Claim"},
        "resource": {"resourceType": "Claim", "id": "1", "contained": [{"id": "coverage"}],
                     "insurance": [{"coverage": {"reference": "#coverage"}}],
                     "provider": {"reference": "Organization?identifier=https://x|abc"}}}]}
    assert fb.validate(bundle, "mri-0001", date(2026, 6, 1)) == []


# --- real data (local only) ----------------------------------------------------------------------

@pytest.mark.skipif(not (ROOT / "data" / "synthea" / "pool").exists(),
                    reason="needs the local Synthea pool (gitignored)")
def test_mri_0001_builds_from_real_pool():
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    bundle = fb.build_case(s, ROOT / "data" / "synthea" / "pool", CODES)
    counts = Counter(r["resourceType"] for r in injected(bundle))
    assert counts["Procedure"] == 6 and counts["DocumentReference"] == 5


# --- payer relabelling ---------------------------------------------------------------------------

def _with_claims(*resources) -> dict:
    """The fixture base bundle plus extra base Claims/EOBs."""
    base = json.loads((FIXTURES / BASE_FILE).read_text(encoding="utf-8"))
    for i, r in enumerate(resources):
        r = copy.deepcopy(r) | {"id": f"base-claim-{i}"}
        base["entry"].append({"fullUrl": f"urn:uuid:base-claim-{i}", "resource": r,
                              "request": {"method": "POST", "url": r["resourceType"]}})
    return base


def _build_from(spec: dict, base: dict) -> dict:
    built = fb.Builder(spec, base, CODES).build()
    assert fb.validate(built, spec["case_id"], date.fromisoformat(spec["mri_request_date"])) == []
    return built


def test_payers_relabelled_inside_window_only(spec):
    from tests.test_payers import claim, eob
    base = _with_claims(claim("Humana", "2026-03-01"), eob("Humana", "2026-03-01"),
                        claim("Medicaid", "2024-06-01"))  # before the window: left alone
    built = _build_from(spec, base)
    claims = {e["resource"]["id"]: e["resource"] for e in built["entry"]
              if e["resource"]["id"].startswith("base-claim")}
    tag = {"system": fb.TAG_SYSTEM, "code": "payer-relabelled"}
    for cid in ("base-claim-0", "base-claim-1"):
        assert fb.payers.claim_payers(claims[cid]) == {"Capital Health Plan"}
        assert tag in claims[cid]["meta"]["tag"]
    assert fb.payers.claim_payers(claims["base-claim-2"]) == {"Medicaid"}
    assert "meta" not in claims["base-claim-2"]
    assert claims["base-claim-0"]["total"] == {"value": 120.0}  # nothing else changed
    assert base["entry"][-1]["resource"]["insurance"][0]["coverage"]["display"] == "Medicaid"


def test_public_payer_in_window_fails_build(spec):
    from tests.test_payers import claim
    with pytest.raises(fb.BuildError, match="not a private insurer"):
        fb.Builder(spec, _with_claims(claim("Medicare", "2026-03-01")), CODES).build()


def test_validator_flags_other_payer_in_window(spec):
    from tests.test_payers import claim
    built = _build_from(spec, _with_claims(claim("Humana", "2026-03-01")))
    bad = next(e["resource"] for e in built["entry"] if e["resource"]["id"] == "base-claim-0")
    bad["insurance"][0]["coverage"]["display"] = "Humana"
    assert any("names ['Humana']" in p for p in fb.validate(built, "mri-0001", date(2026, 6, 1)))


# --- roster --------------------------------------------------------------------------------------

def test_roster_is_consistent():
    people = fb.load_roster()
    names = {}
    for p in people:
        key = (p["given"], p["family"])
        assert names.setdefault(key, (p["credential"], p["specialty"])) == (p["credential"], p["specialty"])
    assert len({p["id"] for p in people}) == len(people)


def test_roster_rejects_duplicate_names(tmp_path):
    people = fb.load_roster()
    clash = people[:1] + [people[0] | {"id": "dupe", "credential": "DO"}]
    path = tmp_path / "roster.json"
    path.write_text(json.dumps({"people": clash}), encoding="utf-8")
    with pytest.raises(fb.BuildError, match="duplicate names"):
        fb.load_roster(path)


def test_practitioners_come_from_roster_and_are_shared_across_cases(spec):
    roster = {p["id"]: p for p in fb.load_roster()}
    other = copy.deepcopy(spec) | {"case_id": "mri-0999"}
    ids = []
    for s in (spec, other):
        for prac in injected(build(s), "Practitioner"):
            pid = prac["identifier"][0]["value"]
            person = roster[pid]
            assert prac["name"][0]["family"] == person["family"]
            assert prac["qualification"][0]["code"]["text"] == person["credential"]
            ids.append(pid)
    assert all(i in roster for i in ids)  # identifiers are roster ids, so HAPI dedupes across cases


def test_missing_roster_combination_fails(spec):
    spec["order"]["orderer_credential"] = "PA"
    spec["order"]["orderer_specialty"] = "orthopedics"  # the roster has no orthopedic PA
    with pytest.raises(fb.BuildError, match="no roster practitioner for orderer"):
        build(spec)


# --- order timing --------------------------------------------------------------------------------

@pytest.mark.parametrize("day, ok", [(14, True), (15, False)])
def test_ordering_visit_within_14_days(spec, day, ok):
    spec["evaluations"][-1]["days_before_request"] = day  # the orthopedic (orderer) visit
    if ok:
        order = injected(build(spec), "ServiceRequest")[0]
        assert order["authoredOn"].startswith("2026-05-18")
    else:
        with pytest.raises(fb.BuildError, match="15 days before mri_request_date"):
            build(spec)


# --- order diagnosis codes (retired_code trap) ---------------------------------------------------

def test_order_carries_retired_code_while_condition_stays_current(spec):
    spec["order"]["diagnosis_codes"] = ["M54.5"]
    bundle = build(spec)
    order = injected(bundle, "ServiceRequest")[0]
    assert [r["coding"][0]["code"] for r in order["reasonCode"]] == ["M54.5"]
    lbp = next(c for c in injected(bundle, "Condition") if c["code"]["text"] == "Low back pain")
    assert lbp["code"]["coding"][0]["code"] == "M54.50"
    assert CODES["icd10cm"]["low_back_pain_retired"]["billable"] is False


def test_order_without_diagnosis_codes_has_no_reason_code(spec):
    assert "reasonCode" not in injected(build(spec), "ServiceRequest")[0]


def test_unverified_order_diagnosis_code_fails(spec):
    spec["order"]["diagnosis_codes"] = ["M51.26"]
    with pytest.raises(fb.BuildError, match="M51.26 is not in"):
        build(spec)


# --- notes_count up to 15 ------------------------------------------------------------------------

def test_fifteen_note_slots(spec):
    spec["rehab_courses"][0]["visits_days_before_request"] = [84, 80, 77, 73, 70, 66, 63, 59, 56, 52, 49]
    spec["documentation"]["notes_count"] = 15
    assert len(injected(build(spec), "DocumentReference")) == 15


@pytest.mark.parametrize("count, ok", [(15, True), (16, False)])
def test_notes_count_schema_limit(spec, count, ok):
    from jsonschema import Draft202012Validator
    schema = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    spec["documentation"]["notes_count"] = count
    assert (not list(Draft202012Validator(schema).iter_errors(spec))) is ok
