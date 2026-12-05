"""EHR MCP: sanitizing, paging and the five tools, against an in-memory fake HAPI.

The live check against a running HAPI with the data-v1 cases is tests/test_ehr_mcp_live.py.
"""

import asyncio
import base64
import json
import re

import pytest

from mcp_servers.ehr import hapi_client
from mcp_servers.ehr.hapi_client import HapiClient, HapiError
from mcp_servers.ehr.sanitize import OpaqueIds, sanitize
from mcp_servers.ehr.service import OBSERVATION_CATEGORIES, EHRService, UnknownPatient

PATIENT = "42fdae00-1158-f714-5751-8f3726a0e404"
INJECTED_ID = "9f0b9268-03e4-5a79-82e9-b722c81e93d6"  # uuid5, like every injected resource
BASE_ID = "1c2d3e4f-aaaa-bbbb-cccc-000000000001"
LOAD_TIME = "2026-11-23T01:26:39.334+00:00"
INJECTED_META = {"versionId": "1", "lastUpdated": LOAD_TIME,
                 "tag": [{"system": "urn:pa-agent:case-id", "code": "mri-0001"},
                         {"system": "urn:pa-agent:tag", "code": "injected"}]}
SUBJECT = {"reference": f"Patient/{PATIENT}"}
NOTE_TEXT = "Pt c/o LBP x 8 wks.\r\nNaproxen: no relief — PT 5/6 visits. \nPlan: MRI L-spine.  \n"


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def injected_condition() -> dict:
    return {
        "resourceType": "Condition", "id": INJECTED_ID, "meta": INJECTED_META,
        "identifier": [{"system": "urn:pa-agent:note-slot", "value": "mri-0001:note-0"},
                       {"system": "http://example.org/real", "value": "keep-me"}],
        "subject": SUBJECT,
        "encounter": {"reference": "http://localhost:8080/fhir/Encounter/enc-9/_history/1"},
        "code": {"text": "Low back pain"},
        "onsetDateTime": "2025-11-24T09:00:00+00:00",
    }


def base_condition() -> dict:
    return {
        "resourceType": "Condition", "id": BASE_ID,
        "meta": {"versionId": "1", "lastUpdated": LOAD_TIME},
        "subject": SUBJECT, "code": {"text": "Hypertension"},
        "onsetDateTime": "2019-03-01T09:00:00+00:00",
    }


def med_request(rid: str, authored: str, **drug) -> dict:
    return {"resourceType": "MedicationRequest", "id": rid, "meta": INJECTED_META,
            "status": "completed", "intent": "order", "subject": SUBJECT,
            "authoredOn": authored, "requester": {"reference": "Practitioner/5368"}, **drug}


def medication(rid: str, name: str) -> dict:
    return {"resourceType": "Medication", "id": rid,
            "meta": {"lastUpdated": LOAD_TIME, "profile": ["http://hl7.org/fhir/us/core/x"]},
            "code": {"text": name}}


def observation(rid: str, category: str, day: str, code: dict) -> dict:
    return {"resourceType": "Observation", "id": rid, "meta": INJECTED_META, "status": "final",
            "category": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                "code": category}]}],
            "code": code, "subject": SUBJECT, "effectiveDateTime": f"{day}T09:00:00+00:00"}


def document(rid: str, day: str, text: str | None, **extra) -> dict:
    attachment = {"contentType": "text/plain; charset=utf-8", "title": "PCP progress note"}
    if text is not None:
        attachment["data"] = b64(text)
    return {"resourceType": "DocumentReference", "id": rid, "meta": INJECTED_META,
            "status": "current", "subject": SUBJECT, "date": f"{day}T12:00:00+00:00",
            "type": {"text": "Progress note"}, "content": [{"attachment": attachment}], **extra}


DATE_FIELD = {"Observation": "effectiveDateTime", "DocumentReference": "date"}


class FakeHapi:
    """Answers the service's searches and reads from a fixed list, like HapiClient. The test
    patient always exists (every tool checks the patient first)."""

    def __init__(self, resources: list[dict]):
        has_patient = any(r["resourceType"] == "Patient" and r["id"] == PATIENT for r in resources)
        self.resources = [*([] if has_patient else [{"resourceType": "Patient", "id": PATIENT}]),
                          *resources]
        self.searches: list[tuple[str, dict]] = []
        self.reads: list[tuple[str, str]] = []

    def non_patient_reads(self) -> list[tuple[str, str]]:
        return [r for r in self.reads if r[0] != "Patient"]

    def fingerprint(self, rtype: str) -> tuple:
        mine = [r for r in self.resources if r["resourceType"] == rtype]
        return len(mine), max((r.get("meta", {}).get("lastUpdated", "") for r in mine), default=None)

    def everything(self, patient_id: str) -> list[dict]:
        """The patient plus every resource whose subject or patient is them (no practitioners)."""
        self.searches.append(("$everything", {"patient": patient_id}))
        me = f"Patient/{patient_id}"
        return [r for r in self.resources
                if (r["resourceType"] == "Patient" and r["id"] == patient_id)
                or (r.get("subject") or r.get("patient") or r.get("beneficiary")
                    or {}).get("reference") == me]

    def search(self, rtype: str, params: dict) -> list[dict]:
        self.searches.append((rtype, params))
        out = [r for r in self.resources if r["resourceType"] == rtype]
        if "subject" in params:
            out = [r for r in out if r.get("subject", {}).get("reference") == params["subject"]]
        if "practitioner" in params:
            out = [r for r in out
                   if (r.get("practitioner") or {}).get("reference") == params["practitioner"]]
        if "identifier" in params:
            system, value = params["identifier"].split("|", 1)
            out = [r for r in out if {"system": system, "value": value} in r.get("identifier", [])]
        if "category" in params:
            code = params["category"].split("|")[-1]
            out = [r for r in out if any(c.get("code") == code for cat in r.get("category", [])
                                         for c in cat.get("coding", []))]
        if "date" in params:
            day = params["date"].removeprefix("ge")
            out = [r for r in out if r[DATE_FIELD[rtype]][:10] >= day]
        return out

    def read(self, rtype: str, rid: str) -> dict:
        self.reads.append((rtype, rid))
        for r in self.resources:
            if r["resourceType"] == rtype and r["id"] == rid:
                return r
        raise HapiError(f"HAPI answered 404 for {rtype}/{rid}", status=404)


def assert_no_leak(output: dict, *real_ids: str) -> None:
    text = json.dumps(output)
    assert "pa-agent" not in text
    assert not re.search(r"mri-\d{4}", text)
    for rid in real_ids:
        assert rid not in text


def service(*resources: dict) -> EHRService:
    return EHRService(FakeHapi(list(resources)), OpaqueIds(b"secret"))


# --- sanitize ------------------------------------------------------------------------------------

def test_sanitize_drops_meta_local_tags_and_identifiers_and_keeps_the_rest():
    clean = sanitize(injected_condition(), ids=None)
    assert "meta" not in clean
    assert clean["identifier"] == [{"system": "http://example.org/real", "value": "keep-me"}]
    assert clean["id"] == INJECTED_ID  # ids=None keeps real ids
    assert clean["code"] == {"text": "Low back pain"}
    assert_no_leak(clean)


def test_sanitize_strips_local_marks_nested_anywhere():
    r = {"resourceType": "DocumentReference", "id": "d1",
         "content": [{"attachment": {"contentType": "text/plain"},
                      "format": {"tag": [{"system": "urn:pa-agent:tag", "code": "injected"}]}}],
         "author": [{"identifier": [{"system": "urn:pa-agent:roster", "value": "dr-07"}]}]}
    clean = sanitize(r, ids=None)
    assert clean["content"][0] == {"attachment": {"contentType": "text/plain"}, "format": {}}
    assert clean["author"] == [{}]


def test_sanitize_drops_local_codings_but_keeps_standard_ones():
    code = {"coding": [{"system": "urn:pa-agent:finding", "code": "pain_worse_standing"},
                       {"system": "http://snomed.info/sct", "code": "1234"}],
            "text": "Pain worse on standing"}
    clean = sanitize(observation("o1", "exam", "2026-01-01", code), ids=None)
    assert clean["code"] == {"coding": [{"system": "http://snomed.info/sct", "code": "1234"}],
                             "text": "Pain worse on standing"}
    only_local = sanitize(observation("o2", "exam", "2026-01-01", {
        "coding": [{"system": "urn:pa-agent:finding", "code": "x"}], "text": "t"}), ids=None)
    assert only_local["code"] == {"text": "t"}


def test_local_credential_coding_goes_but_its_text_stays():
    """The builder codes PT / DC credentials with a urn:pa-agent system; load_chart reads the text."""
    pt = {"resourceType": "Practitioner", "id": "p1", "qualification": [{"code": {
        "coding": [{"system": "urn:pa-agent:credential", "code": "PT"}], "text": "PT"}}]}
    clean = sanitize(pt)
    assert clean["qualification"] == [{"code": {"text": "PT"}}]
    assert_no_leak(clean)


def test_local_identifier_in_a_single_reference_is_dropped():
    r = {"resourceType": "Encounter", "id": "e1", "participant": [{"individual": {
        "identifier": {"system": "urn:pa-agent:roster", "value": "dr-07"}, "display": "Dr. A"}}]}
    assert sanitize(r)["participant"] == [{"individual": {"display": "Dr. A"}}]


def test_sanitizer_is_the_extractors_own():
    from agent.extraction import chart
    from mcp_servers.ehr import sanitize as ehr_sanitize

    assert ehr_sanitize.strip_local is chart.sanitize
    assert ehr_sanitize.LOCAL_PREFIX == chart.LOCAL_PREFIX


def test_uuid_identifiers_go_only_when_ids_are_opaque():
    doc = document(BASE_ID, "2026-01-01", "x", identifier=[
        {"system": "urn:ietf:rfc:3986", "value": f"urn:uuid:{BASE_ID}"},
        {"system": "http://hospital.example/mrn", "value": "A-17"}])
    assert sanitize(doc, OpaqueIds(b"k"))["identifier"] == [
        {"system": "http://hospital.example/mrn", "value": "A-17"}]
    assert len(sanitize(doc, ids=None)["identifier"]) == 2


def test_sanitize_never_changes_the_input():
    original = injected_condition()
    sanitize(original, OpaqueIds(b"k"))
    assert original == injected_condition()


def test_opaque_ids_are_uniform_stable_and_reversible_only_inside():
    ids = OpaqueIds(b"secret")
    a = ids.to_opaque("Condition", INJECTED_ID)
    b = ids.to_opaque("Condition", BASE_ID)
    assert a == ids.to_opaque("Condition", INJECTED_ID)  # stable within a run
    assert re.fullmatch(r"x[0-9a-f]{20}", a) and re.fullmatch(r"x[0-9a-f]{20}", b)
    assert ids.to_real("Condition", a) == INJECTED_ID
    assert ids.to_real("Condition", "x" + "0" * 20) is None
    assert OpaqueIds(b"other").to_opaque("Condition", INJECTED_ID) != a  # keyed per server


def test_references_are_rewritten_with_the_same_opaque_ids():
    ids = OpaqueIds(b"secret")
    clean = sanitize(injected_condition(), ids)
    assert clean["subject"]["reference"] == f"Patient/{ids.to_opaque('Patient', PATIENT)}"
    assert clean["encounter"]["reference"] == f"Encounter/{ids.to_opaque('Encounter', 'enc-9')}"
    assert_no_leak(clean, INJECTED_ID, PATIENT, "enc-9")


# --- get_conditions ------------------------------------------------------------------------------

def test_get_conditions_returns_clean_records_oldest_first():
    fake = FakeHapi([injected_condition(), base_condition()])
    svc = EHRService(fake, OpaqueIds(b"secret"))
    out = svc.get_conditions(PATIENT)

    assert fake.searches == [("Condition", {"subject": f"Patient/{PATIENT}"})]
    assert out["count"] == 2
    assert [c["resource"]["code"]["text"] for c in out["conditions"]] == [
        "Hypertension", "Low back pain"]  # by onset, not by load order
    for rec in out["conditions"]:
        assert set(rec) == {"resource_id", "source_system", "last_updated", "resource"}
        assert rec["source_system"] == "hapi-fhir"
        assert rec["last_updated"] == LOAD_TIME
        assert rec["resource_id"] == f"Condition/{rec['resource']['id']}"
        assert rec["resource"]["subject"]["reference"] == out["patient_id"]
    assert_no_leak(out, INJECTED_ID, BASE_ID, PATIENT)


def test_get_conditions_accepts_the_opaque_patient_id_it_handed_out():
    fake = FakeHapi([injected_condition(), base_condition()])
    svc = EHRService(fake, OpaqueIds(b"secret"))
    first = svc.get_conditions(f"Patient/{PATIENT}")
    again = svc.get_conditions(first["patient_id"])
    assert again == first
    assert fake.searches[1] == ("Condition", {"subject": f"Patient/{PATIENT}"})


def test_real_ids_by_default_with_tags_still_stripped_and_references_normalised():
    svc = EHRService(FakeHapi([injected_condition()]))
    assert svc.ids is None
    out = svc.get_conditions(PATIENT)
    assert out["patient_id"] == f"Patient/{PATIENT}"
    rec = out["conditions"][0]
    assert rec["resource_id"] == f"Condition/{INJECTED_ID}"
    # an absolute, versioned reference comes back as plain Type/id
    assert rec["resource"]["encounter"] == {"reference": "Encounter/enc-9"}
    assert rec["resource"]["subject"] == {"reference": f"Patient/{PATIENT}"}
    assert_no_leak(out)


def test_opaque_ids_can_be_switched_on():
    assert EHRService(FakeHapi([]), opaque_ids=True).ids is not None


def test_unknown_patient_raises_instead_of_returning_nothing():
    fake = FakeHapi([injected_condition()])
    svc = EHRService(fake)
    for call in (svc.get_conditions, svc.get_medications, svc.get_observations,
                 svc.get_documents):
        with pytest.raises(UnknownPatient, match="nobody"):
            call("Patient/nobody")
    assert fake.searches == []  # never searched for a patient that isn't there


def test_unknown_opaque_patient_id_raises_without_asking_hapi():
    fake = FakeHapi([injected_condition()])
    svc = EHRService(fake, OpaqueIds(b"k"))
    with pytest.raises(UnknownPatient, match="handed out"):
        svc.get_conditions("Patient/x" + "0" * 20)
    assert fake.reads == [] and fake.searches == []


def test_other_hapi_errors_on_the_patient_check_pass_through():
    class Down(FakeHapi):
        def read(self, rtype, rid):
            raise HapiError("cannot reach HAPI")

    with pytest.raises(HapiError):
        EHRService(Down([])).get_conditions(PATIENT)


# --- get_medications -----------------------------------------------------------------------------

def test_get_medications_sorts_by_authored_date_and_resolves_medication_references():
    fake = FakeHapi([
        med_request("mr-late", "2026-01-01T09:00:00+00:00",
                    medicationCodeableConcept={"text": "naproxen 500 MG Oral Tablet"}),
        med_request("mr-early", "2020-11-02T01:17:53+00:00",
                    medicationReference={"reference": "Medication/med-1"}),
        med_request("mr-gone", "2021-05-05T01:00:00+00:00",
                    medicationReference={"reference": "Medication/missing"}),
        medication("med-1", "sodium fluoride 0.0272 MG/MG Oral Gel"),
    ])
    svc = EHRService(fake, OpaqueIds(b"secret"))
    out = svc.get_medications(PATIENT)

    assert out["count"] == 3
    assert [m["resource"]["authoredOn"][:4] for m in out["medications"]] == ["2020", "2021", "2026"]
    early, gone, late = out["medications"]
    assert early["medication"]["code"] == {"text": "sodium fluoride 0.0272 MG/MG Oral Gel"}
    assert "meta" not in early["medication"]
    assert early["resource"]["medicationReference"]["reference"] == \
        f"Medication/{early['medication']['id']}"  # the opaque ids line up
    assert gone["medication"] is None
    assert late["medication"] is None
    assert fake.non_patient_reads() == [("Medication", "med-1"), ("Medication", "missing")]
    assert_no_leak(out, PATIENT, "med-1", "mr-early", "5368")


def test_get_medications_reads_each_medication_once_whatever_the_reference_form():
    fake = FakeHapi([
        med_request("a", "2020-01-01", medicationReference={"reference": "Medication/med-1"}),
        med_request("b", "2021-01-01", medicationReference={
            "reference": "http://hapi:8080/fhir/Medication/med-1/_history/3"}),
        medication("med-1", "x")])
    out = EHRService(fake).get_medications(PATIENT)
    assert fake.non_patient_reads() == [("Medication", "med-1")]
    assert [m["resource"]["medicationReference"] for m in out["medications"]] == [
        {"reference": "Medication/med-1"}] * 2


def test_get_medications_lets_other_hapi_errors_through():
    class Broken(FakeHapi):
        def read(self, rtype, rid):
            if rtype == "Patient":
                return super().read(rtype, rid)
            raise HapiError("cannot reach HAPI")

    fake = Broken([med_request("a", "2020-01-01", medicationReference={
        "reference": "Medication/med-1"})])
    with pytest.raises(HapiError):
        EHRService(fake, OpaqueIds(b"k")).get_medications(PATIENT)


# --- get_observations ----------------------------------------------------------------------------

def observations() -> list[dict]:
    return [
        observation("o-bp", "vital-signs", "2026-01-10", {"text": "Blood pressure"}),
        observation("o-esr", "laboratory", "2025-12-01", {"text": "ESR"}),
        observation("o-old", "laboratory", "2019-06-01", {"text": "Hemoglobin"}),
        observation("o-exam", "exam", "2026-01-12", {
            "coding": [{"system": "urn:pa-agent:finding", "code": "pain_worse_standing"}],
            "text": "Pain worse on standing"}),
    ]


def test_get_observations_all_sorted_and_clean():
    out = service(*observations()).get_observations(PATIENT)
    assert out["count"] == 4
    assert [o["resource"]["code"]["text"] for o in out["observations"]] == [
        "Hemoglobin", "ESR", "Blood pressure", "Pain worse on standing"]
    assert_no_leak(out, PATIENT, "o-esr")


def test_get_observations_filters_by_category_and_since():
    fake = FakeHapi(observations())
    svc = EHRService(fake, OpaqueIds(b"k"))
    labs = svc.get_observations(PATIENT, category="laboratory")
    assert [o["resource"]["code"]["text"] for o in labs["observations"]] == ["Hemoglobin", "ESR"]
    recent_labs = svc.get_observations(PATIENT, category="laboratory", since="2025-01-01")
    assert [o["resource"]["code"]["text"] for o in recent_labs["observations"]] == ["ESR"]
    assert fake.searches[-1] == ("Observation", {
        "subject": f"Patient/{PATIENT}",
        "category": "http://terminology.hl7.org/CodeSystem/observation-category|laboratory",
        "date": "ge2025-01-01"})


@pytest.mark.parametrize("bad", [{"category": "labs"}, {"category": "laboratory|x"},
                                 {"category": "urn:pa-agent:tag|injected"},
                                 {"since": "last year"}, {"since": "2026-13-01"},
                                 {"since": "2026-01-01T00:00:00"}])
def test_get_observations_rejects_bad_filters_without_querying(bad):
    fake = FakeHapi(observations())
    out = EHRService(fake, OpaqueIds(b"k")).get_observations(PATIENT, **bad)
    assert out["error"] and out["count"] == 0 and out["observations"] == []
    assert fake.searches == []


def test_server_docstring_lists_every_allowed_category():
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install 'mcp>=2,<3')")
    from mcp_servers.ehr.server import build_server

    tools = {t.name: t for t in asyncio.run(build_server(service()).list_tools())}
    described = tools["get_observations"].description
    assert all(cat in described for cat in OBSERVATION_CATEGORIES)


# --- get_documents and get_document_text ---------------------------------------------------------

def documents() -> list[dict]:
    return [
        document("doc-new", "2026-01-20", NOTE_TEXT, description="PCP progress note",
                 identifier=[{"system": "urn:pa-agent:note-slot", "value": "mri-0001:note-0"}]),
        document("doc-old", "2018-04-02", "Annual exam. No complaints.\n",
                 identifier=[{"system": "urn:ietf:rfc:3986", "value": "urn:uuid:doc-old"}]),
        document("doc-empty", "2025-02-02", None),
    ]


def test_get_documents_lists_metadata_only_oldest_first():
    out = service(*documents()).get_documents(PATIENT)
    assert out["count"] == 3
    assert [d["has_text"] for d in out["documents"]] == [True, False, True]
    for d in out["documents"]:
        for content in d["resource"]["content"]:
            assert "data" not in content["attachment"] and "url" not in content["attachment"]
    assert "No complaints" not in json.dumps(out) and "LBP" not in json.dumps(out)
    assert_no_leak(out, PATIENT, "doc-new", "doc-old")


def test_get_documents_since_and_bad_since():
    fake = FakeHapi(documents())
    svc = EHRService(fake, OpaqueIds(b"k"))
    recent = svc.get_documents(PATIENT, since="2025-01-01")
    assert recent["count"] == 2
    assert fake.searches[-1] == ("DocumentReference",
                                 {"subject": f"Patient/{PATIENT}", "date": "ge2025-01-01"})
    bad = svc.get_documents(PATIENT, since="yesterday")
    assert bad["error"] and bad["documents"] == [] and len(fake.searches) == 1


def test_get_document_text_returns_the_exact_text():
    svc = service(*documents())
    listed = svc.get_documents(PATIENT)["documents"]
    newest = listed[-1]
    out = svc.get_document_text(newest["resource_id"])
    assert out["found"] is True
    assert out["text"] == NOTE_TEXT  # \r\n, unicode dash and trailing spaces all kept
    assert out["resource_id"] == newest["resource_id"]
    assert out["content_type"] == "text/plain; charset=utf-8"
    assert out["last_updated"] == LOAD_TIME
    # the bare opaque id works too
    assert svc.get_document_text(newest["resource_id"].split("/", 1)[1])["text"] == NOTE_TEXT
    assert_no_leak(out, PATIENT, "doc-new")


def test_get_document_text_refuses_ids_it_never_handed_out():
    fake = FakeHapi(documents())
    svc = EHRService(fake, OpaqueIds(b"k"))
    for given in ("doc-new", "DocumentReference/doc-new", "DocumentReference/x" + "0" * 20):
        out = svc.get_document_text(given)
        assert out["found"] is False and out["error"]
    assert fake.reads == []  # a real id is never looked up when ids are opaque


def test_get_document_text_without_text_or_with_real_ids():
    svc = service(*documents())
    empty = next(d for d in svc.get_documents(PATIENT)["documents"] if not d["has_text"])
    assert svc.get_document_text(empty["resource_id"])["found"] is False

    plain = EHRService(FakeHapi(documents()), opaque_ids=False)
    assert plain.get_document_text("DocumentReference/doc-new")["text"] == NOTE_TEXT
    gone = plain.get_document_text("no-such-doc")
    assert gone["found"] is False and gone["error"] == "document not found"


# --- get_chart -----------------------------------------------------------------------------------

NPI = "http://hl7.org/fhir/sid/us-npi"
SYNTHEA_ID = "https://github.com/synthetichealth/synthea"


def chart_resources() -> list[dict]:
    """A small chart with every join get_chart has to make (as load_chart reads it)."""
    roster = {"resourceType": "Practitioner", "id": "5365", "meta": INJECTED_META,
              "name": [{"prefix": ["Dr."], "given": ["Ian"], "family": "McAllister"}],
              "identifier": [{"system": "urn:pa-agent:practitioner", "value": "ortho-md-03"}],
              "qualification": [{"code": {"coding": [
                  {"system": "http://terminology.hl7.org/CodeSystem/v2-0360", "code": "MD"}],
                  "text": "MD"}}]}
    synthea = {"resourceType": "Practitioner", "id": "4005",
               "name": [{"prefix": ["Dr."], "given": ["Mica978"], "family": "Lemke654"}],
               "identifier": [{"system": NPI, "value": "9999998997"}]}
    return [
        {"resourceType": "Patient", "id": PATIENT, "birthDate": "1980-10-12", "gender": "male"},
        roster, synthea,
        {"resourceType": "PractitionerRole", "id": "role-ortho", "meta": INJECTED_META,
         "practitioner": {"reference": "Practitioner/5365"},
         "specialty": [{"text": "Orthopedics"}]},
        {"resourceType": "PractitionerRole", "id": "role-gp",  # Synthea: by NPI only
         "practitioner": {"identifier": {"system": NPI, "value": "9999998997"},
                          "display": "Dr. Mica978 Lemke654"},
         "organization": {"identifier": {"system": SYNTHEA_ID, "value": "org-uuid-1"},
                          "display": "BETH ISRAEL PLYMOUTH"},
         "location": [{"identifier": {"system": SYNTHEA_ID, "value": "loc-uuid-1"},
                       "display": "BETH ISRAEL PLYMOUTH"}],
         "specialty": [{"text": "General Practice Physician"}]},
        {"resourceType": "PractitionerRole", "id": "role-other",  # someone else's role
         "practitioner": {"identifier": {"system": NPI, "value": "1111111111"}},
         "specialty": [{"text": "Dermatology"}]},
        {"resourceType": "Encounter", "id": "enc-ortho", "meta": INJECTED_META, "subject": SUBJECT,
         "period": {"start": "2026-02-23T09:00:00+00:00"},
         "serviceType": {"text": "Orthopedics"},
         "participant": [{"individual": {"reference": "Practitioner/5365"}}]},
        {"resourceType": "ServiceRequest", "id": "sr-mri", "meta": INJECTED_META,
         "subject": SUBJECT, "authoredOn": "2026-02-23T09:30:00+00:00",
         "code": {"coding": [{"system": "http://www.ama-assn.org/go/cpt", "code": "72148"}]},
         "requester": {"reference": "http://localhost:8080/fhir/Practitioner/5365/_history/2"}},
        document("doc-ortho", "2026-02-23", NOTE_TEXT,
                 author=[{"reference": "Practitioner/5365"}],
                 context={"encounter": [{"reference": "Encounter/enc-ortho"}]}),
        document("doc-gp", "2026-02-01", "Seen at urgent care.\n",
                 author=[{"reference": f"Practitioner?identifier={NPI}|9999998997"}]),
        med_request("mr-1", "2026-01-01T09:00:00+00:00",
                    medicationReference={"reference": "Medication/med-1"}),
        medication("med-1", "naproxen sodium 500 MG Oral Tablet"),
        {"resourceType": "Provenance", "id": "prov", "patient": SUBJECT,
         "target": [{"reference": "Condition/" + BASE_ID}]},
        # the payer: Coverage.payor -> the CHP Organization, which $everything leaves out
        {"resourceType": "Coverage", "id": "cov", "meta": INJECTED_META, "beneficiary": SUBJECT,
         "status": "active", "payor": [{"reference": "Organization/chp"}]},
        {"resourceType": "Organization", "id": "chp", "meta": INJECTED_META,
         "name": "Capital Health Plan",
         "identifier": [{"system": "urn:pa-agent:payer", "value": "chp"}]},
        # Synthea's hospital and clinic, reached only by identifier
        {"resourceType": "Organization", "id": "org-bidmc", "name": "BETH ISRAEL PLYMOUTH",
         "identifier": [{"system": SYNTHEA_ID, "value": "org-uuid-1"}]},
        {"resourceType": "Location", "id": "loc-bidmc", "name": "BETH ISRAEL PLYMOUTH",
         "identifier": [{"system": SYNTHEA_ID, "value": "loc-uuid-1"}],
         "managingOrganization": {"identifier": {"system": SYNTHEA_ID, "value": "org-uuid-1"},
                                  "display": "BETH ISRAEL PLYMOUTH"}},
        {"resourceType": "Encounter", "id": "enc-er", "subject": SUBJECT,
         "period": {"start": "2026-01-18T09:00:00+00:00"},
         "location": [{"location": {"reference": "Location/loc-bidmc"}}]},
        # an identifier nobody has: left as it is
        {"resourceType": "Location", "id": "loc-orphan", "subject": SUBJECT,
         "managingOrganization": {"identifier": {"system": SYNTHEA_ID, "value": "nobody"}}},
    ]


def test_get_chart_is_a_bundle_load_chart_reads_as_is():
    from agent.extraction.chart import load_chart

    bundle = EHRService(FakeHapi(chart_resources())).get_chart(PATIENT)  # FakeHapi adds Patient
    assert bundle["resourceType"] == "Bundle" and bundle["type"] == "collection"
    assert "total" not in bundle  # FHIR allows total only on searchset / history bundles
    types = [e["resource"]["resourceType"] for e in bundle["entry"]]
    assert "Provenance" not in types
    assert types == sorted(types)  # by type, never load order

    chart = load_chart(bundle)
    assert chart.patient_id == f"Patient/{PATIENT}"
    assert str(chart.birth_date) == "1980-10-12" and chart.sex == "male"
    assert str(chart.order_date) == "2026-02-23"
    notes = {n.ref: n for n in chart.notes}
    ortho = notes["DocumentReference/doc-ortho"]
    assert (ortho.author, ortho.credential, ortho.specialty, ortho.service) == (
        "Dr. Ian McAllister", "MD", "Orthopedics", "Orthopedics")
    assert ortho.text == NOTE_TEXT  # attachment byte-exact
    gp = notes["DocumentReference/doc-gp"]  # conditional author resolved, Synthea role by NPI
    assert (gp.author, gp.specialty) == ("Dr. Mica978 Lemke654", "General Practice Physician")
    assert_no_leak(bundle)


def test_get_chart_adds_what_everything_leaves_out_and_rewrites_synthea_roles():
    fake = FakeHapi(chart_resources())
    bundle = EHRService(fake).get_chart(PATIENT)
    by_ref = {f"{e['resource']['resourceType']}/{e['resource']['id']}": e["resource"]
              for e in bundle["entry"]}
    for ref in ("Practitioner/5365", "Practitioner/4005", "Medication/med-1",
                "PractitionerRole/role-ortho", "PractitionerRole/role-gp"):
        assert ref in by_ref
    assert "PractitionerRole/role-other" not in by_ref
    assert by_ref["PractitionerRole/role-gp"]["practitioner"] == {
        "reference": "Practitioner/4005", "display": "Dr. Mica978 Lemke654"}
    assert by_ref["ServiceRequest/sr-mri"]["requester"] == {"reference": "Practitioner/5365"}
    assert by_ref["DocumentReference/doc-gp"]["author"] == [{"reference": "Practitioner/4005"}]
    assert by_ref["Practitioner/5365"]["qualification"][0]["code"]["text"] == "MD"


def test_get_chart_includes_the_payer_organization_and_locations():
    bundle = EHRService(FakeHapi(chart_resources())).get_chart(PATIENT)
    by_ref = {f"{e['resource']['resourceType']}/{e['resource']['id']}": e["resource"]
              for e in bundle["entry"]}
    # the payer name the packet needs, reached through Coverage.payor
    cov = by_ref["Coverage/cov"]
    assert by_ref[cov["payor"][0]["reference"]]["name"] == "Capital Health Plan"
    assert "identifier" not in by_ref["Organization/chp"]  # its pa-agent identifier is stripped
    # Synthea's identifier-only references become plain Type/id, and their targets are added
    assert by_ref["Location/loc-bidmc"]["managingOrganization"] == {
        "reference": "Organization/org-bidmc", "display": "BETH ISRAEL PLYMOUTH"}
    role = by_ref["PractitionerRole/role-gp"]
    assert role["organization"] == {"reference": "Organization/org-bidmc",
                                    "display": "BETH ISRAEL PLYMOUTH"}
    assert role["location"] == [{"reference": "Location/loc-bidmc",
                                 "display": "BETH ISRAEL PLYMOUTH"}]
    # an identifier no resource carries stays as it was
    assert by_ref["Location/loc-orphan"]["managingOrganization"] == {
        "identifier": {"system": SYNTHEA_ID, "value": "nobody"}}
    # no Organization or Location reference points at a resource the bundle lacks
    from mcp_servers.ehr.service import _literal_references
    missing = _literal_references(by_ref.values()) - set(by_ref)
    assert not {r for r in missing if r.split("/")[0] in ("Organization", "Location")}
    assert_no_leak(bundle)


def test_get_chart_identifier_lookups_are_not_kept_between_calls():
    fake = FakeHapi(chart_resources())
    svc = EHRService(fake)
    svc.get_chart(PATIENT)
    first = [s for s in fake.searches if s[0] in ("Organization", "Location")]
    assert first and len(first) == len(set(map(str, first)))  # each identifier looked up once
    svc.get_chart(PATIENT)
    again = [s for s in fake.searches if s[0] in ("Organization", "Location")]
    assert len(again) == 2 * len(first)  # looked up again: a reload can't leave them stale


def test_from_env_reads_the_hapi_url():
    assert EHRService.from_env({"HAPI_BASE_URL": "http://ehr.test/fhir/"}).client.base == \
        "http://ehr.test/fhir"
    svc = EHRService.from_env({})
    assert svc.client.base == "http://localhost:8080/fhir" and svc.ids is None  # real ids


def test_get_chart_keeps_the_npi_role_index_until_hapi_changes():
    fake = FakeHapi(chart_resources())
    svc = EHRService(fake)
    svc.get_chart(PATIENT)
    svc.get_chart(PATIENT)
    assert fake.searches.count(("PractitionerRole", {})) == 1  # reused while HAPI is unchanged

    # HAPI reloaded: the Synthea role now carries another specialty
    role = next(r for r in fake.resources if r.get("id") == "role-gp")
    role["specialty"] = [{"text": "Family Medicine"}]
    role["meta"] = {"lastUpdated": "2026-12-04T00:00:00+00:00"}
    bundle = svc.get_chart(PATIENT)
    assert fake.searches.count(("PractitionerRole", {})) == 2  # rebuilt
    gp = next(e["resource"] for e in bundle["entry"] if e["resource"].get("id") == "role-gp")
    assert gp["specialty"] == [{"text": "Family Medicine"}]


def test_get_chart_unknown_patient_raises():
    with pytest.raises(UnknownPatient):
        EHRService(FakeHapi(chart_resources())).get_chart("nobody")


def test_get_chart_in_opaque_mode_still_joins():
    from agent.extraction.chart import load_chart

    bundle = EHRService(FakeHapi(chart_resources()), OpaqueIds(b"k")).get_chart(PATIENT)
    assert_no_leak(bundle, PATIENT, "5365", "4005", "doc-ortho", "sr-mri")
    ortho = next(n for n in load_chart(bundle).notes if n.text == NOTE_TEXT)
    assert (ortho.credential, ortho.specialty) == ("MD", "Orthopedics")


# --- the HAPI client -----------------------------------------------------------------------------

def paged(first_self: str, page2_url: str):
    """Two pages as HAPI writes them: page 1 with self and next links, page 2 the last."""
    return {
        "first": {"entry": [{"resource": {"id": "1"}, "search": {"mode": "match"}},
                            {"resource": {"id": "2"}}],
                  "link": [{"relation": "self", "url": first_self},
                           {"relation": "next", "url": page2_url}]},
        "page-2": {"entry": [{"resource": {"id": "3"}, "search": {"mode": "match"}},
                             {"resource": {"id": "inc"}, "search": {"mode": "include"}},
                             {"resource": {"resourceType": "OperationOutcome"},
                              "search": {"mode": "outcome"}}],
                   "link": [{"relation": "self"}]},
    }


def run_paging(monkeypatch, base: str, pages: dict, call):
    seen = []

    def fake_get(self, url):
        seen.append(url)
        return pages["first"] if len(seen) == 1 else pages["page-2"]

    monkeypatch.setattr(HapiClient, "_get", fake_get)
    return call(HapiClient(base)), seen


def test_search_follows_every_next_page_on_its_own_base(monkeypatch):
    # HAPI in Docker writes its links with its container hostname; the client must not follow it
    pages = paged("http://hapi-fhir:8080/fhir/Condition?_count=200&subject=Patient%2Fp1",
                  "http://hapi-fhir:8080/fhir?_getpages=abc&_getpagesoffset=200&_count=200")
    found, seen = run_paging(monkeypatch, "http://localhost:8080/fhir/", pages,
                             lambda c: c.search("Condition", {"subject": "Patient/p1"}))
    assert [r.get("id") for r in found] == ["1", "2", "3", "inc"]  # no outcome entry
    assert seen == ["http://localhost:8080/fhir/Condition?subject=Patient%2Fp1&_count=200",
                    "http://localhost:8080/fhir?_getpages=abc&_getpagesoffset=200&_count=200"]


def test_paging_behind_a_proxy_keeps_the_proxys_path_prefix(monkeypatch):
    # we reach HAPI as https://gw.example/ehr/fhir; HAPI thinks its base is http://hapi:8080/fhir
    pages = paged("http://hapi:8080/fhir/Observation?_count=200&subject=Patient%2Fp1",
                  "http://hapi:8080/fhir?_getpages=xyz&_getpagesoffset=200&_count=200")
    found, seen = run_paging(monkeypatch, "https://gw.example/ehr/fhir", pages,
                             lambda c: c.search("Observation", {"subject": "Patient/p1"}))
    assert len(found) == 4
    assert seen[1] == "https://gw.example/ehr/fhir?_getpages=xyz&_getpagesoffset=200&_count=200"

    # $everything too (its self link carries the operation's own path)
    pages = paged("http://hapi:8080/fhir/Patient/p1/$everything?_count=200",
                  "http://hapi:8080/fhir?_getpages=evt&_getpagesoffset=200&_count=200")
    _, seen = run_paging(monkeypatch, "https://gw.example/ehr/fhir", pages,
                         lambda c: c.everything("p1"))
    assert seen == ["https://gw.example/ehr/fhir/Patient/p1/$everything?_count=200",
                    "https://gw.example/ehr/fhir?_getpages=evt&_getpagesoffset=200&_count=200"]


def test_paging_without_a_self_link_assumes_links_at_the_base(monkeypatch):
    pages = paged("", "http://hapi:8080/other/fhir?_getpages=q")
    pages["first"]["link"] = [link for link in pages["first"]["link"] if link["relation"] != "self"]
    _, seen = run_paging(monkeypatch, "https://gw.example/ehr/fhir", pages,
                         lambda c: c.search("Condition", {}))
    assert seen[1] == "https://gw.example/ehr/fhir?_getpages=q"


class FakeResponse:
    def __init__(self, body: bytes | Exception):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest.mark.parametrize("reply,match", [
    (b"<html>gateway error</html>", "not JSON"),
    (b"\xff\xfe\x00", "not JSON"),
    (TimeoutError("timed out"), "request failed"),
])
def test_bad_replies_and_timeouts_become_hapi_errors(monkeypatch, reply, match):
    monkeypatch.setattr(hapi_client.urllib.request, "urlopen",
                        lambda req, timeout: FakeResponse(reply))
    with pytest.raises(HapiError, match=match):
        HapiClient("http://hapi.test/fhir").read("Patient", "p1")


def test_a_timeout_while_connecting_is_a_hapi_error(monkeypatch):
    def boom(req, timeout):
        raise TimeoutError("timed out")

    monkeypatch.setattr(hapi_client.urllib.request, "urlopen", boom)
    with pytest.raises(HapiError, match="request failed"):
        HapiClient("http://hapi.test/fhir").search("Condition", {})


def test_unreachable_hapi_raises_a_clear_error():
    client = HapiClient("http://127.0.0.1:9/fhir", timeout=1)
    with pytest.raises(hapi_client.HapiError, match="cannot reach HAPI") as err:
        client.search("Condition", {"subject": "Patient/p1"})
    assert err.value.status is None


# --- the MCP server ------------------------------------------------------------------------------

def test_mcp_tools_wrap_the_service():
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install 'mcp>=2,<3')")
    from mcp_servers.ehr.server import build_server

    svc = service(injected_condition(), base_condition(), *observations(), *documents(),
                  med_request("a", "2020-01-01", medicationCodeableConcept={"text": "naproxen"}))
    server = build_server(svc)
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert set(tools) == {"get_conditions", "get_medications", "get_observations",
                          "get_documents", "get_document_text", "get_chart"}
    assert all(t.description for t in tools.values())

    def call(name, args):
        result = asyncio.run(server.call_tool(name, args))
        assert not result.is_error
        assert_no_leak(result.structured_content, PATIENT, INJECTED_ID)
        return result.structured_content

    assert call("get_conditions", {"patient_id": PATIENT})["count"] == 2
    assert call("get_medications", {"patient_id": PATIENT})["count"] == 1
    assert call("get_observations", {"patient_id": PATIENT, "category": "exam"})["count"] == 1
    docs = call("get_documents", {"patient_id": PATIENT, "since": "2026-01-01"})["documents"]
    assert call("get_document_text", {"document_id": docs[0]["resource_id"]})["text"] == NOTE_TEXT
    assert call("get_chart", {"patient_id": PATIENT})["resourceType"] == "Bundle"

    # an unknown patient is a tool error the agent reads (ToolError), not a crash or an empty list
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match="no patient 'nobody'"):
        asyncio.run(server.call_tool("get_conditions", {"patient_id": "nobody"}))
