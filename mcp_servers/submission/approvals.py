"""Where the Submission MCP server reads nurse approvals from: the nurse API's review records.

    GET {NURSE_API_URL}/cases/{case_id}/approval
        200 {"case_id", "approved_by", "approved_at", "letter_sha256"}   the case is approved
        404 / 409                                                         no approval on record

The MCP server runs as its own process and has no access to the API's store, so it asks over HTTP.
Anything but a clear answer (the API is down, an unexpected status or body) raises
`ApprovalUnavailable`, which the service turns into a refusal: an approval that cannot be confirmed
is not an approval.
"""

from __future__ import annotations

import urllib.parse

from mcp_servers.submission.payer_client import PayerError, Send, http_send
from mcp_servers.submission.service import RECORD_FIELDS, ApprovalUnavailable


class NurseApiApprovals:
    def __init__(self, base_url: str, send: Send = http_send):
        self.base_url = base_url.rstrip("/")
        self._send = send

    def __call__(self, case_id: str) -> dict | None:
        url = f"{self.base_url}/cases/{urllib.parse.quote(case_id, safe='')}/approval"
        try:
            status, body = self._send("GET", url, None)
        except PayerError as exc:  # http_send's "could not reach" error
            raise ApprovalUnavailable(str(exc).replace("the payer", "the nurse API")) from None
        if status in (404, 409):
            return None
        if status != 200 or not isinstance(body, dict) or body.get("case_id") != case_id \
                or not all(isinstance(body.get(k), str) and body[k] for k in RECORD_FIELDS):
            raise ApprovalUnavailable(f"the nurse API answered HTTP {status} without an approval "
                                      "record")
        return {k: body[k] for k in RECORD_FIELDS}
