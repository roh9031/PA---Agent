"""Submission service: the nurse-approval gate, the PAS request, and the payer's answer.

This is the code behind the Submission MCP tools (server.py) and what the nurse API calls directly.
The rule it exists to enforce: **nothing reaches a payer without a nurse's approval of the exact
letter being sent.** `approval_problems` is checked before a bundle is even built, and the approval
is bound to the letter by SHA-256, so a letter edited after approval is refused.

Every attempt is reported to `audit` (a callable; the caller owns the append-only log). Audit
events carry ids, the approver, hashes and outcomes, never note text or the letter itself.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from mcp_servers.submission.pas_bundle import (
    build_request_bundle,
    letter_sha256,
    request_problems,
)
from mcp_servers.submission.payer_client import PayerClient, PayerError

REVIEW_ACTION = "http://hl7.org/fhir/us/davinci-pas/StructureDefinition/extension-reviewAction"
REVIEW_ACTION_CODE = "http://hl7.org/fhir/us/davinci-pas/StructureDefinition/extension-reviewActionCode"
# X12 306 review action -> the status this service reports
STATUS_OF_ACTION = {"A1": "approved", "A2": "approved_in_part", "A3": "denied", "A4": "pended",
                    "A6": "modified"}
FINAL = {"approved", "approved_in_part", "denied", "modified", "error"}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def approval_problems(req: dict) -> list[str]:
    """Why this request may not be submitted (empty list = a nurse approved exactly this letter)."""
    approval = req.get("approval") if isinstance(req.get("approval"), dict) else {}
    problems = []
    if approval.get("nurse_approved") is not True:
        problems.append("nurse_approved is not true: a nurse must approve the packet first")
    if not approval.get("approved_by"):
        problems.append("approved_by is missing: the approval must name the nurse")
    if not approval.get("approved_at"):
        problems.append("approved_at is missing")
    letter = (req.get("letter") or {}).get("text") if isinstance(req.get("letter"), dict) else None
    if not isinstance(letter, str) or not letter.strip():
        problems.append("there is no letter to submit")
    elif approval.get("letter_sha256") != letter_sha256(letter):
        problems.append("the approval does not match this letter (letter_sha256 differs): the "
                        "letter changed after it was approved and must be reviewed again")
    return problems


def review_actions(claim_response: dict) -> list[str]:
    """The X12 306 review action code of each adjudicated item, in order."""
    codes = []
    for item in claim_response.get("item") or []:
        for adj in item.get("adjudication") or []:
            for ext in adj.get("extension") or []:
                if ext.get("url") != REVIEW_ACTION:
                    continue
                for sub in ext.get("extension") or []:
                    if sub.get("url") == REVIEW_ACTION_CODE:
                        codes += [c.get("code") for c in
                                  (sub.get("valueCodeableConcept") or {}).get("coding", [])]
    return [c for c in codes if c]


def parse_claim_response(cr: dict, source_system: str) -> dict:
    """The payer's answer as the flat record the agent, API and UI use. The decision is read from
    the items' review actions, never from `outcome` alone (a pended request is not an error)."""
    actions = review_actions(cr)
    if cr.get("outcome") == "error" or cr.get("error"):
        status = "error"
    elif not actions:
        status = "unknown"
    elif len(set(actions)) > 1:
        status = "pended" if "A4" in actions else "approved_in_part"
    else:
        status = STATUS_OF_ACTION.get(actions[0], "unknown")
    return {
        "submission_id": cr.get("id"),
        "status": status,
        "final": status in FINAL,
        "review_actions": actions,
        "pre_auth_ref": cr.get("preAuthRef"),
        "disposition": cr.get("disposition"),
        "errors": [(e.get("code") or {}).get("text")
                   or ((e.get("code") or {}).get("coding") or [{}])[0].get("code")
                   for e in cr.get("error") or []],
        "resource_id": f"ClaimResponse/{cr.get('id')}",
        "source_system": source_system,
        "last_updated": (cr.get("meta") or {}).get("lastUpdated") or cr.get("created"),
    }


class SubmissionService:
    def __init__(self, client: PayerClient, *, source_system: str = "mock-payer",
                 audit: Callable[[dict], None] | None = None, clock: Callable[[], str] = _now):
        self.client = client
        self.source_system = source_system
        self._audit = audit or (lambda event: None)
        self._clock = clock

    def _log(self, action: str, req: dict | None = None, **fields) -> None:
        event = {"at": self._clock(), "action": action, "source_system": self.source_system}
        if isinstance(req, dict):
            approval = req.get("approval") if isinstance(req.get("approval"), dict) else {}
            event |= {"case_id": req.get("case_id"), "approved_by": approval.get("approved_by"),
                      "letter_sha256": approval.get("letter_sha256")}
        self._audit(event | fields)

    def submit(self, req: dict) -> dict:
        """Submit one approved case. Returns the payer's answer (`parse_claim_response`) with
        `submitted: true`, or `{"submitted": false, "refused": <reason>, "problems": [...]}` when the
        request is malformed, not approved, or the payer could not take it. Never raises for those:
        a refusal is an answer the caller has to handle, not a crash."""
        problems = request_problems(req)
        if problems:
            self._log("submission_refused", req, reason="invalid_request", problems=problems)
            return {"submitted": False, "refused": "invalid_request", "problems": problems}
        problems = approval_problems(req)
        if problems:
            self._log("submission_refused", req, reason="nurse_approval_required", problems=problems)
            return {"submitted": False, "refused": "nurse_approval_required", "problems": problems}
        bundle = build_request_bundle(req)
        self._log("submission_sent", req, bundle_identifier=bundle["identifier"]["value"])
        try:
            claim_response = self.client.submit(bundle)
        except PayerError as exc:
            self._log("submission_failed", req, reason="payer_error", http_status=exc.status)
            return {"submitted": False, "refused": "payer_error",
                    "problems": exc.issues or [str(exc)]}
        result = parse_claim_response(claim_response, self.source_system)
        self._log("submission_result", req, submission_id=result["submission_id"],
                  status=result["status"], pre_auth_ref=result["pre_auth_ref"])
        return {"submitted": True, "case_id": req["case_id"],
                "bundle_identifier": bundle["identifier"]["value"], **result}

    def status(self, submission_id: str) -> dict:
        """The current answer for an earlier submission (poll this while it is pended)."""
        try:
            claim_response = self.client.claim_response(submission_id)
        except PayerError as exc:
            return {"found": False, "submission_id": submission_id,
                    "problems": exc.issues or [str(exc)]}
        result = parse_claim_response(claim_response, self.source_system)
        self._log("submission_status", submission_id=submission_id, status=result["status"])
        return {"found": True, **result}
