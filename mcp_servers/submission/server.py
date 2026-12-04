"""Submission MCP server: two tools over service.SubmissionService.

    submit_prior_auth(request)          submit one nurse-approved case to the payer
    get_submission_status(submission_id) poll an earlier submission

Run it over stdio (the orchestrator starts it as a subprocess):

    PAYER_BASE_URL=http://localhost:8090 NURSE_API_URL=http://localhost:8000 \\
        python -m mcp_servers.submission.server

The approval gate lives in the service, not here, so it holds for every caller. The agent that
calls `submit_prior_auth` cannot approve its own request: the service looks the approval up in the
nurse API's review records (approvals.py) and refuses a request whose `approval` block is not that
record, or whose letter is not the one the nurse approved. A refusal comes back as a normal tool
result (`submitted: false` with the reason), so the calling agent has to read it rather than see an
exception it might retry.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer

from mcp_servers.submission.approvals import NurseApiApprovals
from mcp_servers.submission.payer_client import PayerClient
from mcp_servers.submission.service import SubmissionService

DEFAULT_PAYER_URL = "http://localhost:8090"
DEFAULT_NURSE_API_URL = "http://localhost:8000"
INSTRUCTIONS = (
    "Submits prior-authorization requests to the payer in the Da Vinci PAS shape. A request is "
    "refused unless a nurse has approved the case in the nurse review step and the letter being "
    "sent is exactly the letter that nurse approved. The approval block must be the review step's "
    "record (approved_by, approved_at, letter_sha256): the service checks it against that record, "
    "so a block you write yourself is refused.")


def build_server(service: SubmissionService | None = None) -> MCPServer:
    service = service or SubmissionService(
        PayerClient(os.environ.get("PAYER_BASE_URL", DEFAULT_PAYER_URL)),
        approvals=NurseApiApprovals(os.environ.get("NURSE_API_URL", DEFAULT_NURSE_API_URL)))
    server = MCPServer("submission", instructions=INSTRUCTIONS)

    @server.tool()
    def submit_prior_auth(request: dict[str, Any]) -> dict[str, Any]:
        """Submit one nurse-approved case to the payer.

        `request` follows schemas/submission_request.schema.json: case_id, patient, coverage, order,
        orderer, letter.text, evidence and approval (nurse_approved, approved_by, approved_at,
        letter_sha256). The approval is checked against the nurse review step's own record for
        the case, so it cannot be written by the caller. Returns submitted=true with the payer's
        status (approved, denied, pended, error) and submission_id, or submitted=false with
        `refused` and `problems`."""
        return service.submit(request)

    @server.tool()
    def get_submission_status(submission_id: str) -> dict[str, Any]:
        """The payer's current answer for an earlier submission. Poll while status is 'pended'."""
        return service.status(submission_id)

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
