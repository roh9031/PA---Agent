import copy
import json
import pathlib

import pytest

pytest.importorskip("fastapi", reason="service tests need fastapi (pip install -e '.[services]')")
pytest.importorskip("httpx", reason="service tests need httpx (pip install -e '.[services]')")

from fastapi.testclient import TestClient

from mcp_servers.submission.pas_bundle import build_request_bundle
from mock_payer import pas
from mock_payer.app import create_app

ROOT = pathlib.Path(__file__).resolve().parent.parent
REQUEST = json.loads((ROOT / "schemas" / "examples" / "submission_request.example.json")
                     .read_text(encoding="utf-8"))


@pytest.fixture
def bundle() -> dict:
    return build_request_bundle(copy.deepcopy(REQUEST))


def claim(b: dict) -> dict:
    return b["entry"][0]["resource"]


def actions(claim_response: dict) -> list[str]:
    return [sub["valueCodeableConcept"]["coding"][0]["code"]
            for item in claim_response.get("item", []) for adj in item["adjudication"]
            for ext in adj["extension"] if ext["url"] == pas.REVIEW_ACTION
            for sub in ext["extension"] if sub["url"] == pas.REVIEW_ACTION_CODE]


# --- request validation --------------------------------------------------------------------------

def test_a_built_request_is_a_valid_pas_request(bundle):
    assert pas.request_problems(bundle) == []
    assert bundle["meta"]["profile"] == [pas.REQUEST_BUNDLE_PROFILE]


@pytest.mark.parametrize("change, message", [
    (lambda b: b.update(type="transaction"), "Bundle.type must be 'collection'"),
    (lambda b: b["entry"].reverse(), "first entry must be the Claim"),
    (lambda b: claim(b).update(use="claim"), "Claim.use must be 'preauthorization'"),
    (lambda b: claim(b).update(status="draft"), "Claim.status must be 'active'"),
    (lambda b: claim(b).pop("insurer"), "Claim.insurer is required"),
    (lambda b: claim(b).update(item=[]), "Claim.item is required"),
    (lambda b: claim(b)["patient"].update(reference="urn:uuid:nobody"), "not in the bundle"),
    (lambda b: claim(b)["supportingInfo"][0]["valueReference"].update(reference="DocumentReference/x"),
     "not in the bundle"),
])
def test_malformed_requests_are_named(bundle, change, message):
    change(bundle)
    assert any(message in p for p in pas.request_problems(bundle)), pas.request_problems(bundle)


def test_not_a_bundle():
    assert pas.request_problems({"resourceType": "Claim"}) == ["the body must be a FHIR Bundle"]
    assert pas.request_problems([]) == ["the body must be a FHIR Bundle"]


# --- adjudication rules --------------------------------------------------------------------------

def test_documented_request_is_pended_then_certified_after_a_poll(bundle):
    payer = pas.MockPayer(pend_reads=2, clock=lambda: "2026-03-02T15:05:00+00:00")
    response = payer.submit(bundle)
    assert response["type"] == "collection"
    assert response["meta"]["profile"] == [pas.RESPONSE_BUNDLE_PROFILE]
    assert response["identifier"] == bundle["identifier"]
    first = response["entry"][0]["resource"]
    assert first["resourceType"] == "ClaimResponse"  # PAS ClaimResponseFirst
    assert (first["outcome"], actions(first)) == ("partial", ["A4"])
    assert "preAuthRef" not in first
    assert first["request"]["reference"] == bundle["entry"][0]["fullUrl"]
    assert actions(payer.read(first["id"])) == ["A4"]  # first poll: still pended
    final = payer.read(first["id"])
    assert (final["outcome"], actions(final)) == ("complete", ["A1"])
    assert final["preAuthRef"].startswith("AUTH-")
    number = final["item"][0]["adjudication"][0]["extension"][0]["extension"][0]
    assert number == {"url": "number", "valueString": final["preAuthRef"]}
    assert actions(payer.read(first["id"])) == ["A1"]  # a final answer never changes


def test_pend_reads_zero_certifies_at_once(bundle):
    first = pas.MockPayer(pend_reads=0).submit(bundle)["entry"][0]["resource"]
    assert (first["outcome"], actions(first)) == ("complete", ["A1"])


def test_request_without_supporting_documentation_is_not_certified(bundle):
    claim(bundle).pop("supportingInfo")
    first = pas.MockPayer().submit(bundle)["entry"][0]["resource"]
    assert (first["outcome"], actions(first)) == ("complete", ["A3"])
    assert "no supporting documentation" in first["disposition"]


def test_empty_document_does_not_count_as_documentation(bundle):
    doc = next(e["resource"] for e in bundle["entry"]
               if e["resource"]["resourceType"] == "DocumentReference")
    doc["content"] = [{"attachment": {"contentType": "text/plain"}}]
    assert actions(pas.MockPayer().submit(bundle)["entry"][0]["resource"]) == ["A3"]


def test_retired_diagnosis_code_is_an_administrative_error(bundle):
    claim(bundle)["diagnosis"][0]["diagnosisCodeableConcept"]["coding"][0]["code"] = "M54.5"
    first = pas.MockPayer().submit(bundle)["entry"][0]["resource"]
    assert first["outcome"] == "error" and "item" not in first
    assert first["error"][0]["code"]["coding"][0]["code"] == "diagnosis-not-billable"
    assert "M54.5 is not a billable" in first["error"][0]["code"]["text"]


def test_service_outside_the_policy_is_an_administrative_error(bundle):
    claim(bundle)["item"][0]["productOrService"]["coding"][0]["code"] = "70551"  # brain MRI
    first = pas.MockPayer().submit(bundle)["entry"][0]["resource"]
    assert first["error"][0]["code"]["coding"][0]["code"] == "unsupported-service"


def test_resubmitting_the_same_request_returns_the_same_answer(bundle):
    payer = pas.MockPayer(pend_reads=1)
    first = payer.submit(bundle)["entry"][0]["resource"]
    payer.read(first["id"])  # certified
    again = payer.submit(copy.deepcopy(bundle))["entry"][0]["resource"]
    assert again["id"] == first["id"] and actions(again) == ["A1"]


def test_the_mock_never_reads_the_answer_key():
    for path in (ROOT / "mock_payer").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "ground_truth" not in text and "data.generators" not in text, path.name


# --- HTTP ----------------------------------------------------------------------------------------

@pytest.fixture
def http() -> TestClient:
    return TestClient(create_app(pas.MockPayer(pend_reads=1)))


def test_submit_and_poll_over_http(http, bundle):
    r = http.post("/Claim/$submit", json=bundle)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/fhir+json")
    first = r.json()["entry"][0]["resource"]
    assert actions(first) == ["A4"]
    polled = http.get(f"/ClaimResponse/{first['id']}").json()
    assert actions(polled) == ["A1"] and polled["preAuthRef"]


def test_http_errors_are_operation_outcomes(http, bundle):
    bad = http.post("/Claim/$submit", json={"resourceType": "Bundle", "type": "collection"})
    assert bad.status_code == 400 and bad.json()["resourceType"] == "OperationOutcome"
    not_json = http.post("/Claim/$submit", content=b"{", headers={"content-type": "application/json"})
    assert not_json.status_code == 400
    missing = http.get("/ClaimResponse/nope")
    assert missing.status_code == 404 and missing.json()["issue"][0]["code"] == "not-found"
    assert http.get("/health").json()["status"] == "ok"


@pytest.mark.parametrize("forced, outcome, codes", [
    ("approved", "complete", ["A1"]), ("denied", "complete", ["A3"]),
    ("pended", "partial", ["A4"]), ("error", "error", []),
])
def test_forced_outcome_header(http, bundle, forced, outcome, codes):
    first = http.post("/Claim/$submit", json=bundle,
                      headers={"X-Mock-Payer-Outcome": forced}).json()["entry"][0]["resource"]
    assert (first["outcome"], actions(first)) == (outcome, codes)
    if forced == "pended":  # a forced pend is held open however often it is polled
        assert actions(http.get(f"/ClaimResponse/{first['id']}").json()) == ["A4"]


def test_unknown_forced_outcome_is_refused(bundle):
    with pytest.raises(pas.InvalidRequest, match="unknown forced outcome"):
        pas.MockPayer().submit(bundle, forced="maybe")
