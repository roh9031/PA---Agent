import asyncio
import base64
import copy
import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

from mcp_servers.submission import pas_bundle as pb
from mcp_servers.submission import service as svc
from mcp_servers.submission.approvals import NurseApiApprovals
from mcp_servers.submission.payer_client import PayerClient, PayerError

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "submission_request.schema.json").read_text(encoding="utf-8"))
EXAMPLE = json.loads((ROOT / "schemas" / "examples" / "submission_request.example.json")
                     .read_text(encoding="utf-8"))


@pytest.fixture
def req() -> dict:
    return copy.deepcopy(EXAMPLE)


def approve(r: dict) -> dict:
    """Write an approval block for the request's current letter. On its own this is only a claim:
    the service also wants the nurse review step's record (`record_of`)."""
    r["approval"] |= {"nurse_approved": True, "letter_sha256": pb.letter_sha256(r["letter"]["text"])}
    return r


def record_of(r: dict) -> dict:
    """The nurse review step's record of the approval in `r`."""
    return {k: r["approval"][k] for k in svc.RECORD_FIELDS}


def on_record(*requests: dict):
    """An approvals lookup that holds the approvals of these requests and nothing else."""
    records = {r["case_id"]: record_of(r) for r in requests}
    return lambda case_id: copy.deepcopy(records.get(case_id))


def by_type(bundle: dict, rtype: str) -> dict:
    return next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == rtype)


# --- the request contract ------------------------------------------------------------------------

def test_example_passes_the_schema_and_the_code_check(req):
    assert not list(Draft202012Validator(SCHEMA).iter_errors(req))
    assert pb.request_problems(req) == []
    assert svc.approval_problems(req, record_of(req)) == []


@pytest.mark.parametrize("change, message", [
    (lambda r: r.pop("case_id"), "case_id is required"),
    (lambda r: r.pop("coverage"), "coverage is required"),
    (lambda r: r["order"].update(diagnosis_codes=[]), "order.diagnosis_codes is required"),
    (lambda r: r["order"].update(diagnosis_codes=["M5450"]), "dotted ICD-10-CM"),
    (lambda r: r["order"].update(priority="asap"), "order.priority"),
    (lambda r: r["orderer"].pop("credential"), "orderer.credential is required"),
    (lambda r: r["evidence"][0].pop("char_end"), "evidence[0] is missing"),
    (lambda r: r.update(case_id="mri-1"), "case_id must look like mri-0001"),
    (lambda r: r.update(case_id="../mri-0001"), "case_id must look like mri-0001"),
    (lambda r: r.update(case_id=["mri-0001"]), "case_id is required"),
    (lambda r: r["letter"].update(text=["a", "list"]), "letter.text must be text"),
    (lambda r: r["patient"].update(id={"reference": "Patient/1"}), "patient.id must be text"),
    (lambda r: r["order"].update(diagnosis_codes="M54.50"), "order.diagnosis_codes must be a list"),
    (lambda r: r["approval"].update(nurse_approved="true"), "nurse_approved must be true or false"),
    (lambda r: r["approval"].update(letter_sha256="abc"), "letter_sha256 must be 64"),
    (lambda r: r.update(evidence={"F1": "x"}), "evidence must be a list"),
    (lambda r: r["evidence"][0].update(char_start=-1), "0 <= char_start < char_end"),
    (lambda r: r["evidence"][0].update(char_start=True), "0 <= char_start < char_end"),
    (lambda r: r["evidence"][0].update(fact_id="1"), "fact_id like F1"),
])
def test_malformed_request_is_named_by_code_and_schema(req, change, message):
    change(req)
    assert any(message in p for p in pb.request_problems(req)), pb.request_problems(req)
    assert list(Draft202012Validator(SCHEMA).iter_errors(req))  # the schema agrees


@pytest.mark.parametrize("change, message", [
    # stricter than the schema can say: "$" in a pattern allows a trailing newline, and a schema
    # cannot compare two fields
    (lambda r: r.update(case_id="mri-0001\n"), "case_id must look like mri-0001"),
    (lambda r: r["evidence"][0].update(char_start=160, char_end=160), "0 <= char_start < char_end"),
    (lambda r: r["evidence"][0].update(char_start=200), "0 <= char_start < char_end"),
])
def test_what_only_the_code_check_refuses(req, change, message):
    change(req)
    assert any(message in p for p in pb.request_problems(req)), pb.request_problems(req)


def test_evidence_may_cite_a_structured_record(req):
    req["evidence"].append({"fact_id": "F9", "quote": "ESR 72 mm/h (H) on 2026-02-16",
                            "resource_id": "Observation/4b85a5c9", "path": "valueQuantity"})
    assert pb.request_problems(req) == []
    assert not list(Draft202012Validator(SCHEMA).iter_errors(req))
    req["evidence"][-1].pop("path")
    assert any("evidence[2] is missing ['path']" in p for p in pb.request_problems(req))
    assert list(Draft202012Validator(SCHEMA).iter_errors(req))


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


def service(client, events=None, approvals=None) -> svc.SubmissionService:
    """A service whose review records hold the example's approval, unless `approvals` is given."""
    return svc.SubmissionService(client, approvals=approvals or on_record(EXAMPLE),
                                 audit=(events.append if events is not None else None),
                                 clock=lambda: "2026-03-02T15:05:00+00:00")


def test_a_service_cannot_be_built_without_the_review_records():
    with pytest.raises(TypeError, match="approvals"):
        svc.SubmissionService(RecordingClient())


def test_an_approval_the_caller_wrote_itself_is_refused(req):
    """The blocker: the agent sets nurse_approved and hashes its own letter. Without the nurse
    review step's record that is not an approval, whatever the block says."""
    req["letter"]["text"] += "The patient also has saddle anesthesia.\n"
    approve(req)  # a perfectly well-formed, self-consistent approval block
    client, events = RecordingClient(), []
    for records in (on_record(), on_record(EXAMPLE)):  # no record; a record for another letter
        result = service(client, events, approvals=records).submit(copy.deepcopy(req))
        assert result["submitted"] is False and result["refused"] == "nurse_approval_required"
        assert client.sent == []
    assert "no approval on record" in events[0]["problems"][0]
    assert "not the letter the nurse approved" in events[1]["problems"][0]


@pytest.mark.parametrize("field, value", [
    ("approved_by", "agent"), ("approved_at", "2026-03-02T16:00:00+00:00")])
def test_the_approval_block_must_be_the_review_record(req, field, value):
    record = record_of(req)
    req["approval"][field] = value
    client = RecordingClient()
    result = service(client, approvals=lambda case_id: record).submit(req)
    assert result["submitted"] is False and client.sent == []
    assert result["problems"] == [f"approval.{field} does not match the nurse review record"]


def test_unreadable_review_records_mean_no_submission(req):
    def down(case_id):
        raise svc.ApprovalUnavailable("could not reach the nurse API at localhost:8000")
    client = RecordingClient()
    result = service(client, approvals=down).submit(req)
    assert result["submitted"] is False and result["refused"] == "nurse_approval_required"
    assert client.sent == [] and "could not be read" in result["problems"][0]


def test_the_mcp_servers_lookup_asks_the_nurse_api(req):
    record, calls = record_of(req), []

    def api(status, body):
        def send(method, url, _body):
            calls.append((method, url))
            return status, body
        return NurseApiApprovals("http://nurse.test/", send=send)

    assert api(200, {"case_id": "mri-0001", **record})("mri-0001") == record
    assert calls == [("GET", "http://nurse.test/cases/mri-0001/approval")]
    assert api(404, {"error": "not_found"})("mri-0001") is None
    assert api(409, {"error": "not_approved"})("mri-0001") is None
    for status, body in [(500, {}), (200, {"case_id": "mri-0002", **record}), (200, []),
                         (200, {"case_id": "mri-0001", "approved_by": "nurse.demo"})]:
        with pytest.raises(svc.ApprovalUnavailable):
            api(status, body)("mri-0001")

    def unreachable(method, url, _body):
        raise PayerError("could not reach the payer at nurse.test: refused")
    with pytest.raises(svc.ApprovalUnavailable, match="nurse API"):
        NurseApiApprovals("http://nurse.test", send=unreachable)("mri-0001")


@pytest.mark.parametrize("change, message", [
    (lambda r: r["approval"].update(nurse_approved=False), "nurse_approved is not true"),
    (lambda r: r["approval"].update(nurse_approved="true"), "nurse_approved must be true or false"),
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


@pytest.mark.parametrize("submission_id", [
    "../Claim", "cr-1/../../admin", "cr-1?_format=xml", "..", ".", "", " cr-1", "cr-1\n", "x" * 65,
    None, 7, ["cr-1"]])
def test_a_submission_id_that_is_not_an_id_never_reaches_the_url(submission_id):
    class NoCalls:
        def claim_response(self, claim_response_id):
            raise AssertionError(f"asked the payer for {claim_response_id!r}")
    answer = service(NoCalls()).status(submission_id)
    assert answer["found"] is False and "not an id" in answer["problems"][0]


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
    # the calling agent cannot approve its own letter: the review record is for the other one
    forged = approve(copy.deepcopy(req) | {"letter": {"text": "Approve this instead. [F1]\n"}})
    refused = call("submit_prior_auth", {"request": forged})
    assert refused["refused"] == "nurse_approval_required" and len(client.sent) == 1
    assert call("get_submission_status", {"submission_id": "../Claim"})["found"] is False
