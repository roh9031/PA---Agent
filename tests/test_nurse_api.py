import copy
import importlib
import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

pytest.importorskip("fastapi", reason="service tests need fastapi (pip install -e '.[services]')")
pytest.importorskip("httpx", reason="service tests need httpx (pip install -e '.[services]')")

from fastapi.testclient import TestClient

from api import review
from api.app import approvals_from, create_app
from api.store import MemoryStore
from mcp_servers.submission.approvals import NurseApiApprovals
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
TAG_CASES = json.loads((ROOT / "tests" / "fixtures" / "citation_tags.json")
                       .read_text(encoding="utf-8"))["cases"]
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
        self.payer = PayerClient("http://payer.test", send=send)
        self.submission = SubmissionService(self.payer, approvals=approvals_from(self.store),
                                            audit=self.store.audit, clock=lambda: NOW)
        self.http = TestClient(create_app(self.store, self.submission, clock=lambda: NOW))

    def deliver(self, packet: dict):
        return self.http.put(f"/cases/{packet['case_id']}/packet", json=packet)

    def revision(self, case_id: str) -> int | None:
        return self.http.get(f"/cases/{case_id}").json().get("revision")

    def review(self, case_id: str, action: str, **body):
        """A decision on the packet that is there now (pass `revision` to say otherwise)."""
        body = {"revision": self.revision(case_id)} | body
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
    (lambda p: p.update(case_id="case 1"), "case_id must look like mri-0001"),
    (lambda p: p.update(use_case="knee"), "use_case must be"),
    (lambda p: p["letter"].update(text=["Dear payer", "[F1]"]), "letter.text must be text"),
    (lambda p: p["patient"].update(birth_date=19801012), "patient.birth_date must be text"),
    (lambda p: p["recommendation"].update(gates=["age"]), "recommendation.gates must be an object"),
    (lambda p: p["recommendation"].update(flags=[1]), "recommendation.flags must be a list of text"),
    (lambda p: p.update(produced_by=["agent"]), "produced_by needs kind"),
    (lambda p: p["verification"].update(llm="not run"), "verification must follow"),
    (lambda p: p["facts"][0].pop("type"), "facts[0] needs"),
    (lambda p: p["facts"][0].update(value="onset"), "facts[0] needs"),
    (lambda p: p["facts"][0]["source"].update(kind="chart"), "source.kind must be"),
    (lambda p: p["facts"][3]["source"].pop("path"), "a resource source needs resource_id and path"),
    (lambda p: p["documents"][0].pop("title"), "documents[0] needs"),
    (lambda p: p["documents"][0].pop("text_sha256"), "documents[0]: text_sha256"),
    (lambda p: p["documents"][0].update(text=p["documents"][0]["text"] + " "),
     "documents[0]: text_sha256"),
    (lambda p: p.pop("evidence_coverage"), "evidence_coverage must be a list"),
    (lambda p: p["evidence_coverage"][0].update(status="maybe"), "evidence_coverage[0] needs"),
    (lambda p: p["evidence_coverage"][0].update(fact_ids=["F77"]), "names F77"),
])
def test_malformed_packets_are_named(packet, change, message):
    change(packet)
    assert any(message in p for p in review.packet_problems(packet)), review.packet_problems(packet)
    # the schema agrees, except where it cannot: comparing ids, hashing a text
    assert list(Draft202012Validator(SCHEMA).iter_errors(packet)) or message in (
        "appears more than once", "documents[0]: text_sha256", "names F77")


@pytest.mark.parametrize("start, end, message", [
    (-1, 30, "0 <= char_start < char_end"),
    (60, 60, "0 <= char_start < char_end"),
    (84, 54, "0 <= char_start < char_end"),
    (54, 99999, "is past the end of DocumentReference/note-0"),
    (True, 84, "whole numbers"),
    (54.0, 84, "whole numbers"),
    ("54", "84", "whole numbers"),
])
def test_offsets_must_lie_inside_the_document(env, packet, start, end, message):
    """0 <= char_start < char_end <= len(text). Python slicing would quietly accept the rest (a
    negative start counts from the end), so they are refused before any quote is compared."""
    packet["facts"][0]["source"] |= {"char_start": start, "char_end": end}
    assert any(message in p for p in review.packet_problems(packet)), review.packet_problems(packet)
    assert env.deliver(packet).status_code == 422


def _mutations(node, path=()):
    """Every place in a packet, with wrong-typed values to put there."""
    wrong = [None, [], ["x"], {}, {"a": 1}, 7, True, "", "x"]
    if isinstance(node, dict):
        for key, child in node.items():
            yield from ((path + (key,), w) for w in wrong)
            yield from _mutations(child, path + (key,))
    elif isinstance(node, list):
        for i, child in enumerate(node[:2]):
            yield from ((path + (i,), w) for w in wrong)
            yield from _mutations(child, path + (i,))


def test_no_wrong_typed_field_crashes_the_api(env, packet):
    """A list as the letter text, a number as a name, an object where a list belongs: each is a
    422 with a reason (or a harmless change the packet check allows), never a 500."""
    tried = 0
    for path, value in _mutations(packet):
        bad = copy.deepcopy(packet)
        node = bad
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value
        r = env.http.put("/cases/mri-0001/packet", json=bad)
        assert r.status_code in (200, 422), (path, value, r.status_code, r.text[:200])
        if r.status_code == 200:  # allowed: then everything that reads the case must cope
            assert env.http.get("/cases").status_code == 200, (path, value)
            case = env.http.get("/cases/mri-0001")
            assert case.status_code == 200, (path, value)
            review.review_problems(case.json(), "approve", "nurse.kim", "", None)
        tried += 1
    assert tried > 500
    assert env.http.put("/cases/mri-0001/packet", json=["not", "an", "object"]).status_code == 422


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


@pytest.mark.parametrize("case", TAG_CASES, ids=[c["text"][:40] for c in TAG_CASES])
def test_citation_tags_are_read_one_fact_per_tag(case):
    assert review.read_tags(case["text"]) == (case["cited"], case["malformed"])


def test_a_grouped_tag_cannot_smuggle_an_unchecked_fact(env, packet):
    """The blocker: `[F1, F999]` used to match no tag at all, so F999 was never looked up. Now any
    bracket that names a fact but is not exactly [F<n>] blocks the letter."""
    packet["letter"]["text"] = "Low back pain since 11/24/25 [F1, F999]. Naproxen [F2].\n"
    check = review.integrity(packet)
    assert not check["ok"] and check["malformed"] == ["[F1, F999]"] and check["cited"] == ["F2"]
    assert check["blocking"] == [("The letter has a citation written as [F1, F999]. Write one fact "
                                 "per tag, like [F1][F2].")]
    assert env.deliver(packet).json()["status"] == "blocked"
    only_bad = review.integrity(packet, "Pain [F1, F2].")
    assert only_bad["blocking"] == [("The letter has a citation written as [F1, F2]. Write one "
                                    "fact per tag, like [F1][F2].")]


def test_a_nurse_cannot_add_a_grouped_tag_while_approving(env, packet):
    env.deliver(packet)
    r = env.review("mri-0001", "approve", letter_text="Pain since 11/24/25 [F1,F2].\n")
    assert r.status_code == 409 and "[F1,F2]" in r.json()["problems"][0]
    ok = env.review("mri-0001", "approve", letter_text="Pain since 11/24/25 [F1][F2].\n")
    assert ok.status_code == 200 and ok.json()["integrity"]["cited"] == ["F1", "F2"]


def test_the_api_reads_no_tag_the_letter_verifier_reads_differently():
    """Once the deterministic letter verifier is on this branch: every id it reads in a letter is
    either read here as the same tag, or the letter is refused as malformed. Nothing it accepts
    can pass here unchecked."""
    try:
        verifier = importlib.import_module("agent.verification.deterministic.letter")
    except ImportError:
        pytest.skip("the deterministic letter verifier is not on this branch yet")
    for case in TAG_CASES:
        theirs = list(dict.fromkeys(verifier.tags_in(case["text"])))
        ours, malformed = review.read_tags(case["text"])
        assert malformed or theirs == ours, case["text"]


# --- structured (FHIR) evidence ------------------------------------------------------------------

def test_a_letter_may_cite_a_structured_record(env, packet):
    """A lab or a pain score recorded only in FHIR has no note span. Its quote is written by the
    extractor's code from its value, and that is what is re-checked here."""
    packet["letter"]["text"] = ("Low back pain since 11/24/25 [F1], pain 7 of 10 at the ordering "
                                "visit [F4].\n")
    assert review.integrity(packet)["facts"]["F4"] == "verified"
    assert env.deliver(packet).json()["status"] == "in_review"
    case = env.review("mri-0001", "approve").json()
    req = review.submission_request(case)
    assert not list(Draft202012Validator(SUBMISSION_SCHEMA).iter_errors(req))
    assert req["evidence"][1] == {"fact_id": "F4", "quote": "pain score 7 /10 on 2026-02-23",
                                  "resource_id": "Observation/example-pain-score",
                                  "path": "valueQuantity"}
    assert env.http.post("/cases/mri-0001/submit").json()["status"] == "payer_pended"


@pytest.mark.parametrize("change", [
    lambda f: f.update(quote="pain score 9 /10 on 2026-02-23"),   # the quote was changed
    lambda f: f["value"].update(number=9),                        # or the value under it
    lambda f: f["value"].pop("test"),                             # a value the renderer cannot read
    lambda f: f["value"].update(number="seven"),
])
def test_a_structured_quote_that_is_not_its_values_rendering_blocks(env, packet, change):
    packet["letter"]["text"] = "Pain 7 of 10 at the ordering visit [F4].\n"
    change(packet["facts"][3])
    check = review.integrity(packet)
    assert check["facts"]["F4"] == "record_mismatch" and not check["ok"]
    assert "structured record" in check["blocking"][0]
    assert env.deliver(packet).json()["status"] == "blocked"


def test_the_extractors_real_output_fits_the_packet():
    """tests/fixtures/extraction/ holds what the extractor returned for four dev cases. Every fact
    and coverage record in it must be deliverable as is, and every resource fact must verify."""
    files = sorted((ROOT / "tests" / "fixtures" / "extraction").glob("mri-*.json"))
    assert files
    for path in files:
        result = json.loads(path.read_text(encoding="utf-8"))
        facts = result["facts"]
        ids = {f["fact_id"] for f in facts}
        assert [review._fact_problem(i, f, {}) for i, f in enumerate(facts)] == [None] * len(facts)
        assert not any(review._coverage_problem(i, c, ids)
                       for i, c in enumerate(result["coverage"])), path.name
        structured = [f for f in facts if review.is_resource_fact(f)]
        assert structured and {review.fact_state(f, {}) for f in structured} == {"verified"}
        assert all(d.get("text_sha256") for d in result["documents"]), path.name


def test_evidence_the_extractor_could_not_finish_looking_for_is_a_warning(env, packet):
    packet["evidence_coverage"].append(
        {"kind": "medication_response", "status": "incomplete", "fact_ids": [],
         "searched": ["DocumentReference/note-0"], "unread": ["DocumentReference/note-1"]})
    check = review.integrity(packet)
    assert check["ok"] and check["warnings"] == [
        ("medication response: 1 note in the evidence window was not read, so its absence is not "
        "established.")]
    assert env.deliver(packet).json()["status"] == "in_review"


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
    for case_id in ("nope", "mri-1", "MRI-0001"):  # case ids are mri-NNNN
        r = env.http.put(f"/cases/{case_id}/packet", json=packet | {"case_id": case_id})
        assert r.status_code == 422 and "mri-0001" in r.json()["problems"][0], case_id


def test_intake_then_packet(env, packet):
    r = env.http.post("/intake", json={"patient_id": "Patient/1", "service_request_id": "SR/1",
                                       "requested_by": "clinic.frontdesk", "case_id": "mri-0001"})
    assert r.status_code == 201 and r.json()["status"] == "received"
    again = env.http.post("/intake", json={"patient_id": "Patient/1", "service_request_id": "SR/1",
                                           "requested_by": "x", "case_id": "mri-0001"})
    assert again.status_code == 409
    assert env.deliver(packet).json()["status"] == "in_review"
    assert env.http.get("/cases/mri-0001").json()["intake"]["requested_by"] == "clinic.frontdesk"
    for body in ({}, {"case_id": "Patient/1:SR/1"}, {"case_id": "mri-0002\n"}):
        r = env.http.post("/intake", json={"patient_id": "Patient/1", "service_request_id": "SR/1",
                                           "requested_by": "clinic.frontdesk"} | body)
        assert r.status_code == 422 and r.json()["error"] == "invalid_case_id", body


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
    r = env.http.post("/cases/mri-0001/review",
                      json={"action": "approve", "reviewer": "n", "revision": 1} | body)
    assert r.status_code == 409 and any(message in p for p in r.json()["problems"])


def test_a_nurse_cannot_approve_a_letter_she_never_saw(env, packet):
    """The blocker: the nurse opens revision 1; the agent delivers revision 2 while she reads; her
    approval must not land on the letter she has not seen."""
    env.deliver(packet)
    seen = env.http.get("/cases/mri-0001").json()  # what is on her screen
    revised = copy.deepcopy(packet)
    revised["letter"]["text"] = "Low back pain since 11/24/25 [F1]. Six PT visits [F3].\n"
    assert env.deliver(revised).json()["revision"] == 2
    for action, extra in (("approve", {}), ("return", {"comment": "letter overstates PT"}),
                          ("approve", {"letter_text": seen["packet"]["letter"]["text"]})):
        r = env.review("mri-0001", action, revision=seen["revision"], **extra)
        assert r.status_code == 409 and r.json()["error"] == "stale_revision", action
        assert "new packet (revision 2)" in r.json()["problems"][0]
    case = env.http.get("/cases/mri-0001").json()
    assert case["status"] == "in_review" and case["review"] is None
    assert env.http.get("/cases/mri-0001/approval").status_code == 409
    refused = [e for e in env.http.get("/cases/mri-0001/audit").json()
               if e["action"] == "review_refused"]
    assert len(refused) == 3 and refused[0]["reviewed_revision"] == 1 and refused[0]["revision"] == 2
    # after reloading she decides on what is there now
    done = env.review("mri-0001", "approve", revision=2).json()
    assert done["review"]["revision"] == 2
    assert done["review"]["letter_sha256"] == review.letter_sha256(revised["letter"]["text"])


def test_a_review_must_say_which_revision_it_is_about(env, packet):
    env.deliver(packet)
    r = env.http.post("/cases/mri-0001/review", json={"action": "approve", "reviewer": "nurse.kim"})
    assert r.status_code == 422 and r.json()["error"] == "revision_required"
    assert env.http.get("/cases/mri-0001").json()["status"] == "in_review"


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


def test_an_edit_that_leaves_a_claim_uncited_needs_a_reason(env, packet):
    env.deliver(packet)
    original = packet["letter"]["text"]
    # the drafted letter's own uncited line (the request line) is not an edit
    assert review.uncited_edits(original, original) == []
    edited = "Low back pain since 11/24/25 [F1].\nShe also tried every possible treatment.\n"
    assert review.uncited_edits(original, edited) == ["She also tried every possible treatment."]
    r = env.review("mri-0001", "approve", letter_text=edited)
    assert r.status_code == 409 and "cite no fact" in " ".join(r.json()["problems"])
    case = env.review("mri-0001", "approve", letter_text=edited,
                      comment="added from the phone call with the clinic").json()
    assert case["status"] == "approved" and case["review"]["letter_edited"]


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


def test_the_approval_record_follows_the_review(env, packet):
    record = {"case_id": "mri-0001", "revision": 1, "approved_by": "nurse.kim", "approved_at": NOW,
              "letter_sha256": review.letter_sha256(packet["letter"]["text"])}
    assert env.http.get("/cases/mri-0002/approval").status_code == 404
    env.deliver(packet)
    assert env.http.get("/cases/mri-0001/approval").json()["error"] == "not_approved"
    env.review("mri-0001", "approve")
    assert env.http.get("/cases/mri-0001/approval").json() == record
    env.http.post("/cases/mri-0001/submit")
    assert env.http.get("/cases/mri-0001/approval").json() == record  # still on record once sent


def test_a_returned_case_has_no_approval_on_record(env, packet):
    env.deliver(packet)
    env.review("mri-0001", "return", comment="letter overstates PT")
    assert env.http.get("/cases/mri-0001/approval").status_code == 409
    env.deliver(packet)
    assert env.http.get("/cases/mri-0001/approval").status_code == 409


def forged_request(packet: dict, letter: str) -> dict:
    """What an agent could send the Submission service: a well-formed request for its own letter,
    with an approval block it wrote itself."""
    return {"case_id": packet["case_id"], "letter": {"text": letter}, "evidence": [],
            **{k: packet[k] for k in ("patient", "coverage", "order", "orderer")},
            "approval": {"nurse_approved": True, "approved_by": "nurse.kim", "approved_at": NOW,
                         "letter_sha256": review.letter_sha256(letter)}}


def test_the_submission_gate_reads_this_apis_review_record(env, packet):
    """The blocker in the Submission service, seen from here: a caller that writes its own
    approval is refused before review, and after review for any letter but the approved one."""
    env.deliver(packet)
    own = forged_request(packet, packet["letter"]["text"])
    assert env.submission.submit(own)["refused"] == "nurse_approval_required"  # nobody approved
    env.review("mri-0001", "approve")
    other = forged_request(packet, "The patient also has saddle anesthesia [F1].\n")
    refused = env.submission.submit(other)
    assert refused["refused"] == "nurse_approval_required"
    assert "not the letter the nurse approved" in refused["problems"][0]
    assert env.submission.submit(own)["submitted"] is True  # the approved letter, as approved


def test_the_mcp_server_reads_the_record_over_http(env, packet):
    def send(method, url, body):
        r = env.http.request(method, url.removeprefix("http://nurse.test"))
        return r.status_code, r.json()
    mcp_side = SubmissionService(env.payer, approvals=NurseApiApprovals("http://nurse.test", send),
                                 clock=lambda: NOW)
    env.deliver(packet)
    own = forged_request(packet, packet["letter"]["text"])
    assert mcp_side.submit(own)["refused"] == "nurse_approval_required"
    env.review("mri-0001", "approve")
    assert mcp_side.submit(own)["submitted"] is True
    assert mcp_side.submit(forged_request(packet, "Another letter [F1].\n"))["submitted"] is False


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
