"""Intake + nurse review API (FastAPI). The rules are in api/review.py; this file is the wiring.

    POST /intake                          register an order for the agent to work on
    PUT  /cases/{case_id}/packet          the orchestrator delivers (or revises) a review packet
    GET  /cases[?status=...]              the nurse's queue (summaries)
    GET  /cases/{case_id}                 one case: packet, integrity check, review, submission
    POST /cases/{case_id}/review          approve | return | request_info | escalate, for one revision
    GET  /cases/{case_id}/approval        the nurse's approval record (what the Submission gate checks)
    POST /cases/{case_id}/submit          send an approved case to the payer
    POST /cases/{case_id}/submission/refresh   poll the payer while the request is pended
    GET  /cases/{case_id}/audit           the case's audit trail
    GET  /health

Run it locally:

    uvicorn mock_payer.app:app --port 8090
    uvicorn api.app:app --port 8000       # PAYER_BASE_URL defaults to http://localhost:8090

Submission goes through mcp_servers.submission.service.SubmissionService, the same code behind the
Submission MCP tools, so its nurse-approval gate applies here too. That gate does not take a
request's word for the approval: it looks the approval up in this API's review records
(`approvals_from(store)` here, `GET /cases/{case_id}/approval` for the MCP server's own process).
There is no authentication yet: `reviewer` is whatever the client sends (see
docs/design/api-ui-submission.md).
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, date, datetime

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api import review
from api.store import MemoryStore
from mcp_servers.submission import pas_bundle
from mcp_servers.submission.payer_client import PayerClient
from mcp_servers.submission.service import SubmissionService

DEFAULT_PAYER_URL = "http://localhost:8090"
DEFAULT_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"


class Intake(BaseModel):
    patient_id: str = Field(min_length=1)
    service_request_id: str = Field(min_length=1)
    requested_by: str = Field(min_length=1)
    case_id: str = ""
    # the PA submission date: the orchestrator's as_of (the evidence window ends that day).
    # Optional; without it the agent uses the chart's latest clinical date.
    submission_date: date | None = None


class Review(BaseModel):
    action: str
    reviewer: str = ""
    comment: str = ""
    letter_text: str | None = None
    revision: int | None = None  # the packet revision this decision is about (required)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def summary(case: dict) -> dict:
    packet = case.get("packet") or {}
    rec = packet.get("recommendation") or {}
    order = packet.get("order") or {}
    patient = packet.get("patient") or {}
    return {
        "case_id": case["case_id"], "status": case["status"], "revision": case["revision"],
        "received_at": case["received_at"], "updated_at": case["updated_at"],
        "decision": rec.get("decision"), "denial_reason": rec.get("denial_reason"),
        "flags": rec.get("flags") or [],
        "cpt": order.get("cpt"), "order_description": order.get("description"),
        "ordered_on": order.get("authored_on"),
        "orderer": (packet.get("orderer") or {}).get("name"),
        "patient": {k: patient.get(k) for k in ("id", "name", "birth_date", "gender")},
        "integrity_ok": (case.get("integrity") or {}).get("ok"),
        "produced_by": (packet.get("produced_by") or {}).get("kind"),
        "reviewer": (case.get("review") or {}).get("reviewer"),
        "payer_status": (case.get("submission") or {}).get("status"),
        "pre_auth_ref": (case.get("submission") or {}).get("pre_auth_ref"),
    }


def approvals_from(store: MemoryStore):
    """The Submission service's lookup of a case's approval, read from this API's review records."""
    return lambda case_id: review.approval_record(store.get(case_id))


def create_app(store: MemoryStore | None = None, submission: SubmissionService | None = None,
               clock=_now) -> FastAPI:
    store = store or MemoryStore(os.environ.get("API_AUDIT_LOG") or None)
    submission = submission or SubmissionService(
        PayerClient(os.environ.get("PAYER_BASE_URL", DEFAULT_PAYER_URL)),
        approvals=approvals_from(store), audit=store.audit)
    # A packet delivery and a review each read a case, decide and write it back. One at a time, so
    # a review can never be applied to a packet that arrived in between.
    writing = threading.Lock()
    app = FastAPI(title="PA Agent nurse review API", version="0.1.0")
    app.state.store = store
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in
                       os.environ.get("API_CORS_ORIGINS", DEFAULT_ORIGINS).split(",") if o.strip()],
        allow_methods=["*"], allow_headers=["*"])

    def problem(status: int, error: str, problems: list[str] | None = None) -> JSONResponse:
        return JSONResponse({"error": error, "problems": problems or []}, status_code=status)

    def audit(action: str, case: dict, **fields) -> None:
        store.audit({"at": clock(), "action": action, "case_id": case["case_id"],
                     "status": case["status"], "revision": case["revision"]} | fields)

    def save(case: dict) -> dict:
        case["updated_at"] = clock()
        store.put(case)
        return case

    def apply_payer_answer(case: dict, answer: dict) -> None:
        case["submission"] = answer
        case["status"] = review.PAYER_STATUS.get(answer["status"], "payer_pended")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "nurse-api", "cases": len(store.list())}

    @app.post("/intake", status_code=201)
    def intake(body: Intake):
        case_id = body.case_id
        problems = pas_bundle.case_id_problems(case_id)
        if problems:
            return problem(422, "invalid_case_id", problems)
        if store.get(case_id) is not None:
            return problem(409, "case_exists", [f"case {case_id} already exists"])
        now = clock()
        case = {"case_id": case_id, "status": "received", "revision": 0,
                "intake": body.model_dump(mode="json") | {"at": now}, "packet": None, "integrity": None,
                "review": None, "submission": None, "received_at": now, "updated_at": now}
        store.put(case)
        audit("case_received", case, requested_by=body.requested_by)
        return summary(case)

    @app.put("/cases/{case_id}/packet")
    def deliver_packet(case_id: str, packet: dict):
        problems = review.packet_problems(packet)
        if not problems and packet["case_id"] != case_id:
            problems = [f"the packet is for {packet['case_id']}, not {case_id}"]
        if problems:
            return problem(422, "invalid_packet", problems)
        with writing:
            now = clock()
            case = store.get(case_id) or {
                "case_id": case_id, "status": "received", "revision": 0, "intake": None,
                "review": None, "submission": None, "received_at": now, "updated_at": now}
            if case["status"] not in review.ACCEPTS_PACKET:
                return problem(409, "not_accepting_packets",
                               [f"a case in status {case['status']!r} cannot take a new packet"])
            check = review.integrity(packet)
            case |= {"packet": packet, "integrity": check, "review": None, "submission": None,
                     "revision": case["revision"] + 1,
                     "status": "in_review" if check["ok"] else "blocked"}
            save(case)
        audit("packet_received", case, integrity_ok=check["ok"],
              letter_sha256=check["letter_sha256"], facts=len(packet["facts"]),
              produced_by=(packet.get("produced_by") or {}).get("kind", "agent"))
        return summary(case)

    @app.get("/cases")
    def list_cases(status: str | None = None) -> list[dict]:
        cases = [c for c in store.list() if status is None or c["status"] == status]
        return [summary(c) for c in sorted(cases, key=lambda c: (c["received_at"], c["case_id"]))]

    @app.get("/cases/{case_id}")
    def get_case(case_id: str):
        case = store.get(case_id)
        if case is None:
            return problem(404, "not_found", [f"no case {case_id}"])
        return case | {"summary": summary(case)}

    @app.post("/cases/{case_id}/review")
    def review_case(case_id: str, body: Review):
        with writing:
            case = store.get(case_id)
            if case is None:
                return problem(404, "not_found", [f"no case {case_id}"])
            # the decision must be about the packet that is there now, not one it replaced
            stale = review.stale_problems(case, body.revision)
            if stale:
                audit("review_refused", case, attempted=body.action, reviewer=body.reviewer,
                      reviewed_revision=body.revision, problems=len(stale))
                return problem(422 if body.revision is None else 409,
                               "revision_required" if body.revision is None else "stale_revision",
                               stale)
            problems = review.review_problems(case, body.action, body.reviewer, body.comment,
                                              body.letter_text)
            if problems:
                audit("review_refused", case, attempted=body.action, reviewer=body.reviewer,
                      problems=len(problems))
                return problem(409, "review_not_allowed", problems)
            packet_letter = case["packet"]["letter"]["text"]
            letter = packet_letter if body.letter_text is None else body.letter_text
            case["review"] = {
                "action": body.action, "reviewer": body.reviewer.strip(),
                "comment": body.comment.strip(), "at": clock(), "revision": case["revision"],
                "letter_text": letter, "letter_sha256": review.letter_sha256(letter),
                "letter_edited": letter != packet_letter,
                "agent_decision": case["packet"]["recommendation"]["decision"]}
            case["status"] = review.STATUS_AFTER[body.action]
            if body.action == "approve":
                case["integrity"] = review.integrity(case["packet"], letter)
            save(case)
        audit(f"review_{body.action}", case, reviewer=case["review"]["reviewer"],
              letter_sha256=case["review"]["letter_sha256"],
              letter_edited=case["review"]["letter_edited"],
              agent_decision=case["review"]["agent_decision"])
        return case | {"summary": summary(case)}

    @app.get("/cases/{case_id}/approval")
    def case_approval(case_id: str):
        """The nurse's approval of this case's current packet: who, when and the SHA-256 of the
        approved letter. The Submission MCP server reads this before it sends anything."""
        case = store.get(case_id)
        if case is None:
            return problem(404, "not_found", [f"no case {case_id}"])
        record = review.approval_record(case)
        if record is None:
            return problem(409, "not_approved",
                           [f"case {case_id} has no nurse approval (status {case['status']!r})"])
        return {"case_id": case_id, "revision": case["revision"]} | record

    @app.post("/cases/{case_id}/submit")
    def submit_case(case_id: str):
        case = store.get(case_id)
        if case is None:
            return problem(404, "not_found", [f"no case {case_id}"])
        if case["status"] != "approved":
            return problem(409, "not_approved",
                           [f"only an approved case can be submitted (status {case['status']!r})"])
        answer = submission.submit(review.submission_request(case))
        if not answer["submitted"]:
            audit("submission_refused", case, reason=answer["refused"])
            return problem(502 if answer["refused"] == "payer_error" else 409, answer["refused"],
                           answer["problems"])
        apply_payer_answer(case, answer)
        save(case)
        audit("case_submitted", case, submission_id=answer["submission_id"],
              payer_status=answer["status"])
        return case | {"summary": summary(case)}

    @app.post("/cases/{case_id}/submission/refresh")
    def refresh_submission(case_id: str):
        case = store.get(case_id)
        if case is None:
            return problem(404, "not_found", [f"no case {case_id}"])
        if not case.get("submission"):
            return problem(409, "not_submitted", ["this case has not been submitted"])
        if not case["submission"].get("final"):
            answer = submission.status(case["submission"]["submission_id"])
            if not answer["found"]:
                return problem(502, "payer_error", answer["problems"])
            answer.pop("found")
            apply_payer_answer(case, case["submission"] | answer)
            save(case)
            audit("submission_refreshed", case, payer_status=answer["status"])
        return case | {"summary": summary(case)}

    @app.get("/cases/{case_id}/audit")
    def case_audit(case_id: str):
        if store.get(case_id) is None:
            return problem(404, "not_found", [f"no case {case_id}"])
        return store.audit_events(case_id)

    return app


app = create_app()
