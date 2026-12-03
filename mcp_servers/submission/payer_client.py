"""HTTP client for the payer's PAS endpoints (standard library only, like agent/llm/client.py).

`send(method, url, body)` does the request and returns (status, parsed JSON); tests replace it, so
no test needs a running payer.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

FHIR_JSON = "application/fhir+json"
Send = Callable[[str, str, dict | None], tuple[int, dict]]


class PayerError(Exception):
    """The payer could not be reached, or answered with something that is not a PAS response."""

    def __init__(self, message: str, status: int | None = None, issues: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.issues = issues or []


def http_send(method: str, url: str, body: dict | None, timeout: float = 60) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Accept": FHIR_JSON, "Content-Type": FHIR_JSON})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"{}")
        except ValueError:
            return exc.code, {"resourceType": "OperationOutcome", "issue": [
                {"severity": "error", "diagnostics": raw.decode("utf-8", "replace")[:300]}]}
    except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
        raise PayerError(f"could not reach the payer at {url.split('/')[2]}: {exc}") from None


def _issues(body: dict) -> list[str]:
    return [i.get("diagnostics") or (i.get("details") or {}).get("text") or i.get("code", "error")
            for i in body.get("issue", [])]


class PayerClient:
    def __init__(self, base_url: str, send: Send = http_send):
        self.base_url = base_url.rstrip("/")
        self._send = send

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        status, data = self._send(method, f"{self.base_url}/{path}", body)
        if status >= 400:
            issues = _issues(data) if isinstance(data, dict) else []
            raise PayerError(f"payer answered HTTP {status}: {'; '.join(issues) or 'no detail'}",
                             status, issues)
        return data

    def submit(self, bundle: dict) -> dict:
        """POST Claim/$submit; returns the ClaimResponse from the PAS response Bundle."""
        data = self._call("POST", "Claim/$submit", bundle)
        entries = data.get("entry") or [] if data.get("resourceType") == "Bundle" else []
        first = (entries[0].get("resource") or {}) if entries else {}
        if first.get("resourceType") != "ClaimResponse":
            raise PayerError("the payer's answer is not a PAS response Bundle (ClaimResponse first)")
        return first

    def claim_response(self, claim_response_id: str) -> dict:
        data = self._call("GET", f"ClaimResponse/{urllib.parse.quote(claim_response_id, safe='')}")
        if data.get("resourceType") != "ClaimResponse":
            raise PayerError("the payer's answer is not a ClaimResponse")
        return data
