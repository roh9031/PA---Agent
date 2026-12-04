"""The mock payer's prior-authorization logic, in the Da Vinci PAS shape (no web framework here).

A request is a PAS request Bundle: `type` collection with the Claim as its first entry
(`Claim.use` preauthorization). The answer is a PAS response Bundle whose first entry is a
ClaimResponse. The decision for each requested item is its review action
(`ClaimResponse.item.adjudication.extension[reviewAction].extension[reviewActionCode]`, X12 306):
A1 certified in total, A3 not certified, A4 pended. `ClaimResponse.outcome` only says whether
processing finished (`complete`), is still going (`partial`, used here for a pended request) or
failed (`error`); PAS does not use `queued`. Identifiers were checked against the published guide
(hl7.org/fhir/us/davinci-pas, v2.2.1: the reviewAction extensions, the Claim-submit operation, the
request and response bundle profiles and the approval and rejection examples).

This is a MOCK. Its rules are administrative and deliberately simple, they are documented in
mock_payer/README.md, and they never look at the clinical criteria: the payer here must not become a
second copy of the policy engine or of the answer key.

1. A bundle that is not a PAS request (`request_problems`) is refused outright (HTTP 400 upstream).
2. An administrative error gives `outcome: error` with `ClaimResponse.error` and no items: no
   requested service the plan covers under this policy, or a diagnosis code that is not billable.
3. A request with no supporting document is not certified (A3).
4. Anything else is pended (A4), then certified in total (A1) once its status has been read
   `pend_reads` times, so a client has to poll. `pend_reads=0` certifies at once.

`forced` (the X-Mock-Payer-Outcome header upstream) overrides rules 2-4 for tests and demos.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

PAS = "http://hl7.org/fhir/us/davinci-pas"
REQUEST_BUNDLE_PROFILE = f"{PAS}/StructureDefinition/profile-pas-request-bundle"
RESPONSE_BUNDLE_PROFILE = f"{PAS}/StructureDefinition/profile-pas-response-bundle"
CLAIM_RESPONSE_PROFILE = f"{PAS}/StructureDefinition/profile-claimresponse"
REVIEW_ACTION = f"{PAS}/StructureDefinition/extension-reviewAction"
REVIEW_ACTION_CODE = f"{PAS}/StructureDefinition/extension-reviewActionCode"
X12_REVIEW_ACTION = "https://codesystem.x12.org/005010/306"
REVIEW_ACTIONS = {"A1": "Certified in total", "A3": "Not Certified", "A4": "Pended"}
ADJUDICATION = "http://terminology.hl7.org/CodeSystem/adjudication"

CPT = "http://www.ama-assn.org/go/cpt"
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
ERROR_SYSTEM = "urn:pa-agent:mock-payer:error"
# Services this policy covers: lumbar spine MRI without, with, and without then with contrast.
COVERED_CPT = {"72148", "72149", "72158"}
# ICD-10-CM headers a payer rejects as not billable. M54.5 was split into M54.50 / M54.51 / M54.59 on
# 2021-10-01 and has been a non-billable header since (CMS order file; see scripts/load_icd10cm.py).
NON_BILLABLE_ICD10 = {"M54.5"}

OUTCOMES = {"approved": "A1", "denied": "A3", "pended": "A4"}
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/roh9031/PA---Agent/mock_payer")


class InvalidRequest(ValueError):
    """The bundle is not a PAS request; `problems` lists why."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _index(bundle: dict) -> dict[str, dict]:
    """Every way an entry can be referenced -> its resource: fullUrl, Type/id and urn:uuid:id."""
    out = {}
    for e in bundle.get("entry", []):
        r = e.get("resource") or {}
        if e.get("fullUrl"):
            out[e["fullUrl"]] = r
        if r.get("resourceType") and r.get("id"):
            out[f"{r['resourceType']}/{r['id']}"] = r
            out[f"urn:uuid:{r['id']}"] = r
    return out


def _codes(concept: dict | None, system: str) -> list[str]:
    return [c.get("code") for c in (concept or {}).get("coding", []) if c.get("system") == system]


def request_problems(bundle: dict) -> list[str]:
    """Why `bundle` is not a PAS request Bundle (empty list = it is one)."""
    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle":
        return ["the body must be a FHIR Bundle"]
    problems = []
    if bundle.get("type") != "collection":
        problems.append(f"Bundle.type must be 'collection', got {bundle.get('type')!r}")
    entries = bundle.get("entry") or []
    claim = (entries[0].get("resource") or {}) if entries else {}
    if claim.get("resourceType") != "Claim":
        return [*problems, "the first entry must be the Claim (PAS ClaimFirst)"]
    if claim.get("use") != "preauthorization":
        problems.append(f"Claim.use must be 'preauthorization', got {claim.get('use')!r}")
    if claim.get("status") != "active":
        problems.append(f"Claim.status must be 'active', got {claim.get('status')!r}")
    for field in ("patient", "insurer", "provider", "priority", "created"):
        if not claim.get(field):
            problems.append(f"Claim.{field} is required")
    if not claim.get("insurance"):
        problems.append("Claim.insurance is required")
    items = claim.get("item") or []
    if not items:
        problems.append("Claim.item is required: at least one requested service")
    for i, item in enumerate(items):
        if not (item.get("productOrService") or {}).get("coding"):
            problems.append(f"Claim.item[{i}].productOrService needs a coding")

    known = _index(bundle)
    refs = [("patient", (claim.get("patient") or {}).get("reference")),
            ("insurer", (claim.get("insurer") or {}).get("reference")),
            ("provider", (claim.get("provider") or {}).get("reference"))]
    refs += [(f"insurance[{i}].coverage", (ins.get("coverage") or {}).get("reference"))
             for i, ins in enumerate(claim.get("insurance") or [])]
    refs += [(f"supportingInfo[{i}]", (si.get("valueReference") or {}).get("reference"))
             for i, si in enumerate(claim.get("supportingInfo") or []) if "valueReference" in si]
    for where, ref in refs:
        if ref and ref not in known:
            problems.append(f"Claim.{where} references {ref}, which is not in the bundle")
    return problems


def supporting_documents(bundle: dict) -> list[dict]:
    """DocumentReferences the Claim attaches as supporting information that carry some content."""
    claim = bundle["entry"][0]["resource"]
    known = _index(bundle)
    docs = []
    for si in claim.get("supportingInfo") or []:
        doc = known.get((si.get("valueReference") or {}).get("reference") or "")
        if doc and doc.get("resourceType") == "DocumentReference" and any(
                (c.get("attachment") or {}).get("data") or (c.get("attachment") or {}).get("url")
                for c in doc.get("content") or []):
            docs.append(doc)
    return docs


def decide(bundle: dict) -> tuple[str, list[dict], str]:
    """(outcome, errors, disposition) for a valid request: outcome is 'error', 'denied' or 'pended'
    (a pended request is certified later, see MockPayer.read)."""
    claim = bundle["entry"][0]["resource"]
    errors = []
    requested = [c for item in claim["item"] for c in _codes(item.get("productOrService"), CPT)]
    if not set(requested) & COVERED_CPT:
        covered = ", ".join(sorted(COVERED_CPT))
        text = (f"no requested service is covered under this policy (CPT {covered}); "
                f"got {', '.join(requested) or 'no CPT code'}")
        errors.append(("unsupported-service", text))
    for i, dx in enumerate(claim.get("diagnosis") or []):
        for code in _codes(dx.get("diagnosisCodeableConcept"), ICD10CM):
            if code in NON_BILLABLE_ICD10:
                errors.append(("diagnosis-not-billable",
                               f"Claim.diagnosis[{i}] {code} is not a billable ICD-10-CM code"))
    if errors:
        return "error", [{"code": {"coding": [{"system": ERROR_SYSTEM, "code": code}], "text": text}}
                         for code, text in errors], "Rejected: " + "; ".join(t for _, t in errors)
    if not supporting_documents(bundle):
        return "denied", [], "Not certified: no supporting documentation was attached"
    return "pended", [], "Pended for review"


def _review_action(code: str, number: str | None = None) -> dict:
    ext = [{"url": "number", "valueString": number}] if number else []
    ext.append({"url": REVIEW_ACTION_CODE, "valueCodeableConcept": {"coding": [
        {"system": X12_REVIEW_ACTION, "code": code, "display": REVIEW_ACTIONS[code]}]}})
    return {"extension": [{"url": REVIEW_ACTION, "extension": ext}],
            "category": {"coding": [{"system": ADJUDICATION, "code": "submitted"}]}}


class MockPayer:
    """In-memory payer. `submit` adjudicates a request bundle; `read` returns a stored ClaimResponse
    and moves a pended one towards its final decision."""

    def __init__(self, pend_reads: int = 1, clock: Callable[[], str] = _now):
        self.pend_reads = pend_reads
        self.clock = clock
        self._records: dict[str, dict] = {}

    # --- building responses ----------------------------------------------------------------------

    def _claim_response(self, rec: dict) -> dict:
        claim, outcome = rec["claim"], rec["outcome"]
        cr = {"resourceType": "ClaimResponse", "id": rec["id"],
              "meta": {"profile": [CLAIM_RESPONSE_PROFILE], "lastUpdated": rec["updated"]},
              "status": "active", "use": "preauthorization", "patient": claim["patient"],
              "created": rec["created"], "insurer": claim["insurer"], "requestor": claim["provider"],
              "request": {"reference": rec["claim_ref"]},
              "outcome": {"error": "error", "pended": "partial"}.get(outcome, "complete"),
              "disposition": rec["disposition"]}
        if claim.get("type"):
            cr["type"] = claim["type"]
        if outcome == "error":
            cr["error"] = rec["errors"]
            return cr
        number = rec["auth_number"] if outcome == "approved" else None
        if number:
            cr["preAuthRef"] = number
        cr["item"] = [{"itemSequence": item.get("sequence", i + 1),
                       "adjudication": [_review_action(OUTCOMES[outcome], number)]}
                      for i, item in enumerate(claim["item"])]
        return cr

    def _response_bundle(self, rec: dict) -> dict:
        entries = [{"fullUrl": f"urn:uuid:{rec['id']}", "resource": self._claim_response(rec)}]
        entries += copy.deepcopy(rec["echo"])
        out = {"resourceType": "Bundle", "meta": {"profile": [RESPONSE_BUNDLE_PROFILE]},
               "type": "collection", "timestamp": rec["updated"], "entry": entries}
        if rec["identifier"]:
            out["identifier"] = rec["identifier"]
        return out

    # --- operations ------------------------------------------------------------------------------

    def submit(self, bundle: dict, forced: str | None = None) -> dict:
        """Claim/$submit: the PAS response Bundle for a request Bundle. Submitting the same Claim
        again returns the stored answer, so a retried submission never creates a second request."""
        problems = request_problems(bundle)
        if problems:
            raise InvalidRequest(problems)
        if forced is not None and forced not in (*OUTCOMES, "error"):
            raise InvalidRequest([f"unknown forced outcome {forced!r} (approved, denied, pended, error)"])
        first = bundle["entry"][0]
        claim = first["resource"]
        claim_ref = first.get("fullUrl") or f"Claim/{claim.get('id')}"
        ident = bundle.get("identifier") or {}
        key = "|".join([claim_ref, ident.get("system", ""), ident.get("value", "")])
        rid = str(uuid.uuid5(NAMESPACE, key))
        if rid in self._records:
            return self._response_bundle(self._records[rid])

        outcome, errors, disposition = decide(bundle)
        if forced == "error" and outcome != "error":
            outcome, disposition = "error", "Rejected (forced by the test hook)"
            errors = [{"code": {"coding": [{"system": ERROR_SYSTEM, "code": "forced"}],
                                "text": "forced error"}}]
        elif forced in OUTCOMES:
            outcome, errors = forced, []
            disposition = {"approved": "Certified in total", "denied": "Not certified",
                           "pended": "Pended for review"}[forced]
        elif outcome == "pended" and self.pend_reads <= 0:
            outcome, disposition = "approved", "Certified in total"

        known = _index(bundle)
        echo = []
        for ref in ((claim.get("patient") or {}).get("reference"),
                    (claim.get("insurer") or {}).get("reference")):
            entry = next((e for e in bundle["entry"] if e.get("resource") is known.get(ref)), None)
            if entry:
                echo.append(entry)
        now = self.clock()
        self._records[rid] = {
            "id": rid, "claim": copy.deepcopy(claim), "claim_ref": claim_ref, "identifier": ident,
            "outcome": outcome, "errors": errors, "disposition": disposition, "echo": echo,
            "auth_number": "AUTH-" + rid.replace("-", "")[:10].upper(), "reads": 0,
            # a forced "pended" stays pended: that is how a test holds a request open
            "auto_certify": forced is None and outcome == "pended",
            "created": now, "updated": now}
        return self._response_bundle(self._records[rid])

    def read(self, claim_response_id: str) -> dict | None:
        """GET ClaimResponse/{id}. Reading a pended request counts as one poll; after `pend_reads`
        polls it is certified in total."""
        rec = self._records.get(claim_response_id)
        if rec is None:
            return None
        if rec["outcome"] == "pended" and rec["auto_certify"]:
            rec["reads"] += 1
            if rec["reads"] >= self.pend_reads:
                rec.update(outcome="approved", disposition="Certified in total",
                           updated=self.clock())
        return self._claim_response(rec)


def operation_outcome(problems: list[str], code: str = "invalid") -> dict:
    return {"resourceType": "OperationOutcome",
            "issue": [{"severity": "error", "code": code, "diagnostics": p} for p in problems]}
