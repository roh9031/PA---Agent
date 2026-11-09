import copy
import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

pytest.importorskip("fastapi", reason="service tests need fastapi (pip install -e '.[services]')")
pytest.importorskip("httpx", reason="service tests need httpx (pip install -e '.[services]')")

from fastapi.testclient import TestClient

from api import review
from api.app import create_app
from api.store import MemoryStore
from mcp_servers.submission.payer_client import PayerClient
from mcp_servers.submission.service import SubmissionService
from mock_payer.app import create_app as create_payer
from mock_payer.pas import MockPayer
from scripts import load_demo_cases as demo

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "review_packet.schema.json").read_text(encoding="utf-8"))
SUBMISSION_SCHEMA = json.loads((ROOT / "schemas" / "submission_request.schema.json")
                               .read_text(encoding="utf-8"))
EXAMPLE = json.loads((ROOT / "schemas" / "examples" / "review_packet.example.json")
                     .read_text(encoding="utf-8"))
NOW = "2026-03-02T15:04:05+00:00"


@pytest.fixture
def packet() -> dict:
    return copy.deepcopy(EXAMPLE)


class Env:
    """The API wired to an in-process mock payer (no network)."""

    def __init__(self, pend_reads: int = 1):
        payer = TestClient(create_payer(MockPayer(pend_reads=pend_reads)))

        def send(method, url, body):
            r = payer.request(method, url.removeprefix("http://payer.test"), json=body)
            return r.status_code, r.json()
        self.store = MemoryStore()
        submission = SubmissionService(PayerClient("http://payer.test", send=send),
                                       audit=self.store.audit, clock=lambda: NOW)
        self.http = TestClient(create_app(self.store, submission, clock=lambda: NOW))

    def deliver(self, packet: dict):
        return self.http.put(f"/cases/{packet['case_id']}/packet", json=packet)

    def review(self, case_id: str, action: str, **body):
        return self.http.post(f"/cases/{case_id}/review",
                              json={"action": action, "reviewer": "nurse.kim"} | body)


@pytest.fixture
def env() -> Env:
    return Env()


# --- the packet contract and the integrity check -------------------------------------------------

def test_example_passes_schema_and_code_check(packet):
    assert not list(Draft202012Validator(SCHEMA).iter_errors(packet))
    assert review.packet_problems(packet) == []
    check = review.integrity(packet)
    assert check["ok"] and check["cited"] == ["F1", "F2", "F3"]
    assert set(check["facts"].values()) == {"verified"}


@pytest.mark.parametrize("change, message", [
    (lambda p: p.pop("case_id"), "case_id is required"),
    (lambda p: p.pop("recommendation"), "recommendation is required"),
    (lambda p: p["recommendation"].update(decision="MAYBE"), "recommendation.decision"),
    (lambda p: p["order"].pop("cpt"), "order.cpt is required"),
    (lambda p: p.update(facts="none"), "facts must be a list"),
    (lambda p: p["facts"][0].pop("source"), "facts[0] needs"),
    (lambda p: p["facts"].append(copy.deepcopy(p["facts"][0])), "appears more than once"),
    (lambda p: p["documents"][0].pop("text"), "documents[0] needs"),
])
def test_malformed_packets_are_named(packet, change, message):
    change(packet)
    assert any(message in p for p in review.packet_problems(packet)), review.packet_problems(packet)


def test_a_quote_that_is_not_the_cited_span_blocks_the_letter(packet):
    packet["facts"][0]["quote"] = "Onset 11/24/25, so x3 weeks now"  # one word changed
    check = review.integrity(packet)
    assert check["facts"]["F1"] == "quote_mismatch" and not check["ok"]
    assert "F1" in check["blocking"][0]


def test_shifted_offsets_and_unknown_documents_fail(packet):
    packet["facts"][1]["source"]["char_start"] += 1
    packet["facts"][2]["source"]["doc_id"] = "DocumentReference/elsewhere"
    check = review.integrity(packet)
    assert (check["facts"]["F2"], check["facts"]["F3"]) == ("quote_mismatch", "unknown_document")


def test_letter_tags_must_resolve(packet):
    assert not review.integrity(packet, "Pain since November [F9].")["ok"]
    assert review.integrity(packet, "No citations at all.")["blocking"] == [
        "The letter cites no facts."]
    assert review.cited("a [F2] b [F1] c [F2]") == ["F2", "F1"]


def test_unverified_fact_that_is_not_cited_is_only_a_warning(packet):
    packet["facts"][2]["quote"] = "PT x9 visits"
    check = review.integrity(packet, "Onset [F1], naproxen [F2].")
    assert check["ok"] and "F3" in check["warnings"][0]


# --- delivery ------------------------------------------------------------------------------------

def test_delivered_packet_enters_the_queue(env, packet):
    r = env.deliver(packet)
    assert r.status_code == 200
    assert r.json() | {"status": "in_review", "decision": "APPROVED", "revision": 1,
                       "integrity_ok": True, "cpt": "72148", "ordered_on": "2026-02-23"} == r.json()
    assert [c["case_id"] for c in env.http.get("/cases").json()] == ["mri-0001"]
    assert env.http.get("/cases", params={"status": "approved"}).json() == []
    full = env.http.get("/cases/mri-0001").json()
    assert full["packet"] == packet and full["integrity"]["ok"] and full["review"] is None


def test_packet_citing_an_unverified_quote_is_blocked(env, packet):
    packet["facts"][0]["quote"] = "Onset 11/24/25, so x3 weeks now"
    assert env.deliver(packet).json()["status"] == "blocked"
    r = env.review("mri-0001", "approve")
    assert r.status_code == 409 and "cannot be reviewed" in r.json()["problems"][0]


def test_invalid_packets_are_refused(env, packet):
    bad = copy.deepcopy(packet)
    bad.pop("letter")
    r = env.deliver(bad)
    assert r.status_code == 422 and r.json()["error"] == "invalid_packet"
    r = env.http.put("/cases/mri-0002/packet", json=packet)
    assert r.status_code == 422 and "not mri-0002" in r.json()["problems"][0]
    assert env.http.get("/cases/nope").status_code == 404


def test_intake_then_packet(env, packet):
    r = env.http.post("/intake", json={"patient_id": "Patient/1", "service_request_id": "SR/1",
                                       "requested_by": "clinic.frontdesk", "case_id": "mri-0001"})
    assert r.status_code == 201 and r.json()["status"] == "received"
    again = env.http.post("/intake", json={"patient_id": "Patient/1", "service_request_id": "SR/1",
                                           "requested_by": "x", "case_id": "mri-0001"})
    assert again.status_code == 409
    assert env.deliver(packet).json()["status"] == "in_review"
    assert env.http.get("/cases/mri-0001").json()["intake"]["requested_by"] == "clinic.frontdesk"


# --- the nurse's decision ------------------------------------------------------------------------

def test_approve_binds_the_approval_to_the_letter(env, packet):
    env.deliver(packet)
    case = env.review("mri-0001", "approve").json()
    assert case["status"] == "approved"
    assert case["review"] | {"reviewer": "nurse.kim", "letter_edited": False, "at": NOW,
                             "agent_decision": "APPROVED"} == case["review"]
    assert case["review"]["letter_sha256"] == review.letter_sha256(packet["letter"]["text"])
    assert env.review("mri-0001", "approve").status_code == 409  # decided once


@pytest.mark.parametrize("body, message", [
    ({"reviewer": " "}, "reviewer is required"),
    ({"action": "shred"}, "unknown action"),
])
def test_review_needs_a_named_reviewer_and_a_known_action(env, packet, body, message):
    env.deliver(packet)
    r = env.http.post("/cases/mri-0001/review", json={"action": "approve", "reviewer": "n"} | body)
    assert r.status_code == 409 and any(message in p for p in r.json()["problems"])


@pytest.mark.parametrize("action, status", [("return", "returned"), ("request_info", "needs_info"),
                                            ("escalate", "escalated")])
def test_other_actions_need_a_comment(env, packet, action, status):
    env.deliver(packet)
    assert "needs a comment" in env.review("mri-0001", action).json()["problems"][0]
    done = env.review("mri-0001", action, comment="PT discharge summary is missing").json()
    assert done["status"] == status and done["review"]["comment"].startswith("PT discharge")


def test_approving_against_the_agents_recommendation_needs_a_reason(env, packet):
    packet["recommendation"]["decision"] = "DENIED"
    packet["recommendation"]["denial_reason"] = "criteria_not_met"
    env.deliver(packet)
    r = env.review("mri-0001", "approve")
    assert r.status_code == 409 and "did not recommend approval" in r.json()["problems"][0]
    ok = env.review("mri-0001", "approve", comment="Red flag documented in the ortho note").json()
    assert ok["status"] == "approved" and ok["review"]["agent_decision"] == "DENIED"


def test_edited_letter_is_rechecked_and_rehashed(env, packet):
    env.deliver(packet)
    r = env.review("mri-0001", "approve", letter_text="Pain since November [F7].")
    assert r.status_code == 409 and "F7" in r.json()["problems"][0]
    edited = "Low back pain since 11/24/25 [F1]. Naproxen started [F2].\n"
    case = env.review("mri-0001", "approve", letter_text=edited).json()
    assert case["review"]["letter_edited"] and case["review"]["letter_text"] == edited
    assert case["review"]["letter_sha256"] == review.letter_sha256(edited)
    assert case["integrity"]["cited"] == ["F1", "F2"]
    r = env.review("mri-0001", "return", comment="x", letter_text="y")  # already decided
    assert r.status_code == 409


def test_returned_case_takes_a_revised_packet(env, packet):
    env.deliver(packet)
    env.review("mri-0001", "return", comment="letter overstates PT")
    revised = copy.deepcopy(packet)
    revised["letter"]["text"] = "Low back pain since 11/24/25 [F1].\n"
    s = env.deliver(revised).json()
    assert (s["status"], s["revision"], s["reviewer"]) == ("in_review", 2, None)
    env.review("mri-0001", "approve")
    assert env.deliver(revised).status_code == 409  # an approved case is closed to new packets


# --- submission ----------------------------------------------------------------------------------

def test_only_an_approved_case_is_submitted(env, packet):
    env.deliver(packet)
    r = env.http.post("/cases/mri-0001/submit")
    assert r.status_code == 409 and r.json()["error"] == "not_approved"
    assert env.http.post("/cases/mri-0001/submission/refresh").json()["error"] == "not_submitted"


def test_approve_submit_pend_refresh_approved(env, packet):
    env.deliver(packet)
    env.review("mri-0001", "approve")
    case = env.http.post("/cases/mri-0001/submit").json()
    assert case["status"] == "payer_pended" and case["submission"]["status"] == "pended"
    case = env.http.post("/cases/mri-0001/submission/refresh").json()
    assert case["status"] == "payer_approved" and case["submission"]["final"] is True
    assert case["summary"]["pre_auth_ref"].startswith("AUTH-")
    again = env.http.post("/cases/mri-0001/submission/refresh").json()
    assert again["submission"] == case["submission"]  # a final answer is not polled again
    assert env.http.post("/cases/mri-0001/submit").status_code == 409


def test_submission_request_carries_the_approved_letter_and_its_cited_facts(env, packet):
    env.deliver(packet)
    edited = "Low back pain since 11/24/25 [F1]. PT without relief [F3].\n"
    case = env.review("mri-0001", "approve", letter_text=edited).json()
    req = review.submission_request(case)
    assert not list(Draft202012Validator(SUBMISSION_SCHEMA).iter_errors(req))
    assert req["letter"]["text"] == edited
    assert [e["fact_id"] for e in req["evidence"]] == ["F1", "F3"]
    assert req["approval"] == {"nurse_approved": True, "approved_by": "nurse.kim",
                               "approved_at": NOW, "letter_sha256": review.letter_sha256(edited)}


def test_payer_rejection_is_recorded_on_the_case(env, packet):
    packet["order"]["diagnosis_codes"] = ["M54.5"]  # the retired, non-billable code
    env.deliver(packet)
    env.review("mri-0001", "approve")
    case = env.http.post("/cases/mri-0001/submit").json()
    assert case["status"] == "payer_error"
    assert "M54.5 is not a billable" in case["submission"]["errors"][0]


def test_audit_trail_names_actors_and_carries_no_clinical_text(env, packet):
    env.deliver(packet)
    env.review("mri-0001", "approve")
    env.http.post("/cases/mri-0001/submit")
    events = env.http.get("/cases/mri-0001/audit").json()
    assert [e["action"] for e in events] == [
        "packet_received", "review_approve", "submission_sent", "submission_result",
        "case_submitted"]
    assert events[1]["reviewer"] == "nurse.kim" and events[2]["approved_by"] == "nurse.kim"
    blob = json.dumps(events)
    assert packet["letter"]["text"][:25] not in blob
    assert all(f["quote"] not in blob for f in packet["facts"])
    assert all(d["text"][:25] not in blob for d in packet["documents"])


def test_audit_file_is_appended(tmp_path):
    store = MemoryStore(tmp_path / "audit" / "log.jsonl")
    store.audit({"action": "a", "case_id": "c1"})
    store.audit({"action": "b", "case_id": "c2"})
    lines = (tmp_path / "audit" / "log.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["action"] for line in lines] == ["a", "b"]
    assert store.audit_events("c2") == [{"action": "b", "case_id": "c2"}]


def test_the_api_never_reads_specs_or_the_answer_key():
    for path in (ROOT / "api").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "ground_truth" not in text and "data/scenarios" not in text, path.name
        assert "data.generators" not in text, path.name


# --- demo packets from the dev cases -------------------------------------------------------------

def test_demo_packets_are_valid_and_every_citation_verifies():
    cases = demo.dev_cases()
    assert "mri-0001" in cases
    for case_id in cases:
        packet = demo.build_packet(case_id)
        assert not list(Draft202012Validator(SCHEMA).iter_errors(packet)), case_id
        assert review.packet_problems(packet) == [], case_id
        check = review.integrity(packet)
        assert check["ok"] and set(check["facts"].values()) == {"verified"}, case_id
        assert packet["produced_by"]["kind"] == "demo_fixture"
        assert packet["orderer"]["credential"] in demo.ORDERER_CREDENTIALS, case_id


def test_demo_refuses_test_split_cases(tmp_path):
    spec = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    (tmp_path / "mri-0001.json").write_text(json.dumps(spec | {"split": "test"}), encoding="utf-8")
    with pytest.raises(demo.DemoError, match="test-split"):
        demo.build_packet("mri-0001", scenarios=tmp_path)
    assert demo.dev_cases(scenarios=tmp_path) == []
    with pytest.raises(demo.DemoError, match="no spec"):
        demo.build_packet("mri-9999")


def test_demo_cases_load_into_the_api_and_one_goes_end_to_end(env):
    def put(url, body):
        r = env.http.put(url.removeprefix("http://api.test"), json=body)
        return r.status_code, r.json()
    packets = [demo.build_packet(c) for c in ("mri-0001", "mri-0002", "mri-0003")]
    lines = []
    assert demo.deliver(packets, "http://api.test", put=put, log=lines.append) == 0
    assert [(c["case_id"], c["decision"]) for c in env.http.get("/cases").json()] == [
        ("mri-0001", "APPROVED"), ("mri-0002", "DENIED"), ("mri-0003", "NEEDS_INFO")]
    env.review("mri-0001", "approve")
    env.http.post("/cases/mri-0001/submit")
    assert env.http.post("/cases/mri-0001/submission/refresh").json()["status"] == "payer_approved"
    broken = copy.deepcopy(packets[0]) | {"case_id": "mri-0002"}
    broken.pop("letter")
    assert demo.deliver([broken], "http://api.test", put=put, log=lines.append) == 1
    assert lines[-1].startswith("FAIL mri-0002: HTTP 422 invalid_packet")
