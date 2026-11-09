import asyncio
import base64
import copy
import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

from mcp_servers.submission import pas_bundle as pb
from mcp_servers.submission import service as svc
from mcp_servers.submission.payer_client import PayerClient, PayerError

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "submission_request.schema.json").read_text(encoding="utf-8"))
EXAMPLE = json.loads((ROOT / "schemas" / "examples" / "submission_request.example.json")
                     .read_text(encoding="utf-8"))


@pytest.fixture
def req() -> dict:
    return copy.deepcopy(EXAMPLE)


def approve(r: dict) -> dict:
    """Re-approve the request's current letter (what the nurse review step does)."""
    r["approval"] |= {"nurse_approved": True, "letter_sha256": pb.letter_sha256(r["letter"]["text"])}
    return r


def by_type(bundle: dict, rtype: str) -> dict:
    return next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == rtype)


# --- the request contract ------------------------------------------------------------------------

def test_example_passes_the_schema_and_the_code_check(req):
    assert not list(Draft202012Validator(SCHEMA).iter_errors(req))
    assert pb.request_problems(req) == []
    assert svc.approval_problems(req) == []


@pytest.mark.parametrize("change, message", [
    (lambda r: r.pop("case_id"), "case_id is required"),
    (lambda r: r.pop("coverage"), "coverage is required"),
    (lambda r: r["order"].update(diagnosis_codes=[]), "order.diagnosis_codes is required"),
    (lambda r: r["order"].update(diagnosis_codes=["M5450"]), "dotted ICD-10-CM"),
    (lambda r: r["order"].update(priority="asap"), "order.priority"),
    (lambda r: r["orderer"].pop("credential"), "orderer.credential is required"),
    (lambda r: r["evidence"][0].pop("char_end"), "evidence[0] is missing"),
])
def test_malformed_request_is_named_by_code_and_schema(req, change, message):
    change(req)
    assert any(message in p for p in pb.request_problems(req)), pb.request_problems(req)
    assert list(Draft202012Validator(SCHEMA).iter_errors(req))  # the schema agrees


# --- the bundle ----------------------------------------------------------------------------------

def test_bundle_is_a_pas_request_with_the_claim_first(req):
    bundle = pb.build_request_bundle(req)
    assert bundle["type"] == "collection" and bundle["meta"]["profile"] == [pb.REQUEST_BUNDLE_PROFILE]
    claim = bundle["entry"][0]["resource"]
    assert claim["resourceType"] == "Claim" and claim["use"] == "preauthorization"
    assert claim["status"] == "active" and claim["meta"]["profile"] == [pb.CLAIM_PROFILE]
    assert claim["item"][0]["productOrService"]["coding"] == [{"system": pb.CPT, "code": "72148"}]
    assert [d["diagnosisCodeableConcept"]["coding"][0]["code"] for d in claim["diagnosis"]] == [
        "M54.50", "M54.16"]
    assert claim["identifier"] == [{"system": pb.CASE_SYSTEM, "value": "mri-0001"}]
    assert bundle["identifier"]["value"] == f"mri-0001:{req['approval']['letter_sha256'][:16]}"


def test_every_reference_resolves_inside_the_bundle(req):
    bundle = pb.build_request_bundle(req)
    urls = {e["fullUrl"] for e in bundle["entry"]}
    assert all(e["fullUrl"] == f"urn:uuid:{e['resource']['id']}" for e in bundle["entry"])
    assert len(urls) == len(bundle["entry"])

    def refs(node):
        if isinstance(node, dict):
            if isinstance(node.get("reference"), str):
                yield node["reference"]
            for v in node.values():
                yield from refs(v)
        elif isinstance(node, list):
            for v in node:
                yield from refs(v)
    assert set(refs(bundle)) <= urls


def test_letter_and_evidence_travel_as_the_supporting_document(req):
    bundle = pb.build_request_bundle(req)
    doc = by_type(bundle, "DocumentReference")
    claim = bundle["entry"][0]["resource"]
    assert claim["supportingInfo"][0]["valueReference"]["reference"] == f"urn:uuid:{doc['id']}"
    assert claim["supportingInfo"][0]["category"]["coding"][0] == {
        "system": pb.SUPPORTING_INFO_TYPE, "code": "additionalInformation"}
    letter, evidence = (c["attachment"] for c in doc["content"])
    assert base64.b64decode(letter["data"]).decode() == req["letter"]["text"]
    assert letter["hash"] == req["approval"]["letter_sha256"]
    assert json.loads(base64.b64decode(evidence["data"])) == req["evidence"]
    assert req["approval"]["approved_by"] in doc["description"]


def test_bundle_is_deterministic_and_changes_with_the_letter(req):
    first = pb.build_request_bundle(req)
    assert first == pb.build_request_bundle(copy.deepcopy(req))
    edited = approve(copy.deepcopy(req) | {"letter": {"text": req["letter"]["text"] + "Addendum.\n"}})
    assert pb.build_request_bundle(edited)["identifier"] != first["identifier"]
    other_case = pb.build_request_bundle(copy.deepcopy(req) | {"case_id": "mri-0002"})
    assert other_case["entry"][0]["fullUrl"] != first["entry"][0]["fullUrl"]


def test_building_a_malformed_request_fails(req):
    req.pop("patient")
    with pytest.raises(ValueError, match="patient is required"):
        pb.build_request_bundle(req)


# --- the approval gate ---------------------------------------------------------------------------

class RecordingClient:
    """A payer that records what it was sent and certifies everything."""

    def __init__(self, answer: dict | None = None, error: PayerError | None = None):
        self.sent, self.answer, self.error = [], answer, error

    def submit(self, bundle: dict) -> dict:
        self.sent.append(bundle)
        if self.error:
            raise self.error
        return self.answer or claim_response("A1")

    def claim_response(self, claim_response_id: str) -> dict:
        if self.error:
            raise self.error
        return self.answer or claim_response("A1")


def claim_response(code: str | None, **extra) -> dict:
    cr = {"resourceType": "ClaimResponse", "id": "cr-1", "outcome": "complete",
          "created": "2026-03-02T15:05:00+00:00", "meta": {"lastUpdated": "2026-03-02T15:06:00+00:00"}}
    if code:
        cr["item"] = [{"itemSequence": 1, "adjudication": [{"extension": [{
            "url": svc.REVIEW_ACTION, "extension": [{"url": svc.REVIEW_ACTION_CODE,
                                                      "valueCodeableConcept": {"coding": [
                                                          {"code": code}]}}]}]}]}]
    return cr | extra


def service(client, events=None) -> svc.SubmissionService:
    return svc.SubmissionService(client, audit=(events.append if events is not None else None),
                                 clock=lambda: "2026-03-02T15:05:00+00:00")


@pytest.mark.parametrize("change, message", [
    (lambda r: r["approval"].update(nurse_approved=False), "nurse_approved is not true"),
    (lambda r: r["approval"].update(nurse_approved="true"), "nurse_approved is not true"),
    (lambda r: r["approval"].update(approved_by=""), "approved_by"),
    (lambda r: r["letter"].update(text=r["letter"]["text"] + " One more claim."), "changed after"),
])
def test_nothing_is_sent_without_a_nurses_approval_of_this_letter(req, change, message):
    change(req)
    client, events = RecordingClient(), []
    result = service(client, events).submit(req)
    assert result["submitted"] is False and client.sent == []
    assert result["refused"] in ("nurse_approval_required", "invalid_request")
    assert any(message in p for p in result["problems"]), result["problems"]
    assert [e["action"] for e in events] == ["submission_refused"]


def test_missing_approval_block_is_refused(req):
    req.pop("approval")
    client = RecordingClient()
    assert service(client).submit(req)["submitted"] is False and client.sent == []


def test_approved_request_is_sent_and_reported(req):
    client, events = RecordingClient(claim_response("A1", preAuthRef="AUTH-1")), []
    result = service(client, events).submit(req)
    assert result["submitted"] is True and len(client.sent) == 1
    assert (result["status"], result["final"], result["pre_auth_ref"]) == ("approved", True, "AUTH-1")
    assert result["resource_id"] == "ClaimResponse/cr-1" and result["source_system"] == "mock-payer"
    assert result["last_updated"] == "2026-03-02T15:06:00+00:00"
    assert [e["action"] for e in events] == ["submission_sent", "submission_result"]
    assert events[-1]["approved_by"] == "nurse.demo" and events[-1]["status"] == "approved"


def test_audit_events_carry_no_clinical_text(req):
    events = []
    service(RecordingClient(), events).submit(req)
    blob = json.dumps(events)
    assert req["letter"]["text"][:30] not in blob
    assert all(ev["quote"] not in blob for ev in req["evidence"])


@pytest.mark.parametrize("answer, status, final", [
    (claim_response("A1"), "approved", True),
    (claim_response("A3"), "denied", True),
    (claim_response("A4", outcome="partial"), "pended", False),
    (claim_response(None, outcome="error", error=[{"code": {"text": "bad code"}}]), "error", True),
    (claim_response(None), "unknown", False),
])
def test_status_is_read_from_the_review_action(answer, status, final):
    parsed = svc.parse_claim_response(answer, "mock-payer")
    assert (parsed["status"], parsed["final"]) == (status, final)
    if status == "error":
        assert parsed["errors"] == ["bad code"]


def test_payer_failure_is_a_refusal_not_a_crash(req):
    client = RecordingClient(error=PayerError("payer answered HTTP 400: bad", 400, ["bad bundle"]))
    events = []
    result = service(client, events).submit(req)
    assert result == {"submitted": False, "refused": "payer_error", "problems": ["bad bundle"]}
    assert events[-1]["action"] == "submission_failed"
    assert service(client).status("cr-1") == {"found": False, "submission_id": "cr-1",
                                              "problems": ["bad bundle"]}


# --- end to end against the mock payer ----------------------------------------------------------

def payer_send():
    """A `send` function that talks to the mock payer app in-process (no network)."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from mock_payer.app import create_app
    from mock_payer.pas import MockPayer

    http = TestClient(create_app(MockPayer(pend_reads=1)))

    def send(method, url, body):
        r = http.request(method, url.removeprefix("http://payer.test"), json=body)
        return r.status_code, r.json()
    return send


def test_submit_pend_poll_approve_against_the_mock_payer(req):
    s = service(PayerClient("http://payer.test", send=payer_send()))
    sent = s.submit(req)
    assert (sent["submitted"], sent["status"], sent["final"]) == (True, "pended", False)
    polled = s.status(sent["submission_id"])
    assert (polled["found"], polled["status"]) == (True, "approved")
    assert polled["pre_auth_ref"].startswith("AUTH-")
    assert s.submit(req)["submission_id"] == sent["submission_id"]  # a retry is the same request


def test_retired_code_on_the_order_comes_back_as_a_payer_error(req):
    req["order"]["diagnosis_codes"] = ["M54.5"]
    result = service(PayerClient("http://payer.test", send=payer_send())).submit(req)
    assert result["submitted"] is True and result["status"] == "error"
    assert "M54.5 is not a billable" in result["errors"][0]


def test_unknown_submission_id(req):
    s = service(PayerClient("http://payer.test", send=payer_send()))
    assert s.status("nope")["found"] is False


# --- the MCP server ------------------------------------------------------------------------------

def test_mcp_tools_wrap_the_service(req):
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp_servers.submission.server import build_server

    client = RecordingClient(claim_response("A4", outcome="partial"))
    server = build_server(service(client))
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert set(tools) == {"submit_prior_auth", "get_submission_status"}
    assert "nurse-approved" in tools["submit_prior_auth"].description

    def call(name, args):
        result = asyncio.run(server.call_tool(name, args))
        assert not result.is_error
        return result.structured_content

    sent = call("submit_prior_auth", {"request": req})
    assert sent["submitted"] is True and sent["status"] == "pended"
    assert call("get_submission_status", {"submission_id": "cr-1"})["status"] == "pended"
    req["approval"]["nurse_approved"] = False
    refused = call("submit_prior_auth", {"request": req})
    assert refused["refused"] == "nurse_approval_required" and len(client.sent) == 1
