"""Build the Da Vinci PAS request Bundle for one nurse-approved case (pure, no I/O).

Input is a *submission request*: the contract in schemas/submission_request.schema.json, checked
here by `request_problems`. Output is a PAS request Bundle (`type` collection, the Claim first,
`Claim.use` preauthorization) holding the Claim and everything it references: patient, insurer,
coverage, the ordering practitioner, the MRI ServiceRequest and the medical-necessity letter as a
DocumentReference (with the cited evidence as a second attachment).

Ids are uuid5 of the case id and a local key, so building the same request twice gives the same
bundle and a retried submission is recognised by the payer. `Bundle.identifier` also carries the
letter's SHA-256: an edited, re-approved letter is a new submission.

PAS identifiers were checked against the published guide (hl7.org/fhir/us/davinci-pas, v2.2.1).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid

PAS = "http://hl7.org/fhir/us/davinci-pas"
REQUEST_BUNDLE_PROFILE = f"{PAS}/StructureDefinition/profile-pas-request-bundle"
CLAIM_PROFILE = f"{PAS}/StructureDefinition/profile-claim"
REQUESTED_SERVICE = f"{PAS}/StructureDefinition/extension-requestedService"
SUPPORTING_INFO_TYPE = f"{PAS}/CodeSystem/PASTempCodes"
CLAIM_TYPE = "http://terminology.hl7.org/CodeSystem/claim-type"
PRIORITY = "http://terminology.hl7.org/CodeSystem/processpriority"
CPT = "http://www.ama-assn.org/go/cpt"
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
SUBMISSION_SYSTEM = "urn:pa-agent:submission"
CASE_SYSTEM = "urn:pa-agent:case-id"
CREDENTIAL_SYSTEM = "urn:pa-agent:credential"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/roh9031/PA---Agent/submission")

CASE_ID = re.compile(r"mri-[0-9]{4}")  # always used with fullmatch: "$" would allow a newline
SHA256 = re.compile(r"[0-9a-f]{64}")
ICD = re.compile(r"[A-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?")
FACT_ID = re.compile(r"F[0-9]+")
TYPE_NAME = {str: "text", list: "a list", bool: "true or false", dict: "an object"}
# section -> field -> (type, required). Shared with the nurse API's packet check (api/review.py).
PARTY_FIELDS = {
    "patient": {"id": (str, True), "birth_date": (str, True), "gender": (str, True),
                "name": (str, False)},
    "coverage": {"id": (str, True), "payer_name": (str, True), "member_id": (str, True)},
    "order": {"service_request_id": (str, True), "cpt": (str, True),
              "diagnosis_codes": (list, True), "authored_on": (str, True),
              "description": (str, False), "priority": (str, False)},
    "orderer": {"id": (str, True), "name": (str, True), "credential": (str, True),
                "specialty": (str, False), "npi": (str, False)},
    "letter": {"text": (str, True)},
}
FIELDS = PARTY_FIELDS | {
    "approval": {"nurse_approved": (bool, True), "approved_by": (str, True),
                 "approved_at": (str, True), "letter_sha256": (str, True)},
}


def letter_sha256(text: str) -> str:
    """The hash a nurse's approval is bound to: SHA-256 of the letter's UTF-8 text, unchanged."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def case_id_problems(case_id) -> list[str]:
    """Case ids are mri-NNNN. They go into URLs, uuid5 keys and the audit log, so nothing else is
    taken."""
    if not isinstance(case_id, str) or not case_id:
        return ["case_id is required"]
    if not CASE_ID.fullmatch(case_id):
        return ["case_id must look like mri-0001 (mri- and four digits)"]
    return []


def section_problems(obj: dict, sections: dict) -> list[str]:
    """Missing sections, missing required fields and fields of the wrong type (a list where text
    is expected must be refused here, not crash later)."""
    problems = []
    for section, fields in sections.items():
        part = obj.get(section)
        if not isinstance(part, dict):
            problems.append(f"{section} is required")
            continue
        for name, (kind, required) in fields.items():
            value = part.get(name)
            if value is None or value == "" or value == []:
                if required:
                    problems.append(f"{section}.{name} is required")
            elif not isinstance(value, kind) or (kind is not bool and isinstance(value, bool)):
                problems.append(f"{section}.{name} must be {TYPE_NAME[kind]}")
    return problems


def order_problems(order) -> list[str]:
    order = order if isinstance(order, dict) else {}
    problems = []
    codes = order.get("diagnosis_codes")
    if isinstance(codes, list) and codes and not all(
            isinstance(c, str) and ICD.fullmatch(c) for c in codes):
        problems.append("order.diagnosis_codes must be dotted ICD-10-CM codes, e.g. M54.50")
    if order.get("priority", "normal") not in ("normal", "stat"):
        problems.append("order.priority must be 'normal' or 'stat'")
    return problems


def _whole(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool)


def evidence_problems(evidence) -> list[str]:
    """Each cited fact is a note quote ({doc_id, char_start, char_end}, 0 <= start < end) or a
    structured record ({resource_id, path}); both carry fact_id and quote."""
    if evidence is None:
        return []
    if not isinstance(evidence, list):
        return ["evidence must be a list"]
    problems = []
    for i, ev in enumerate(evidence):
        if not isinstance(ev, dict):
            problems.append(f"evidence[{i}] must be an object")
            continue
        keys = (("fact_id", "resource_id", "path", "quote") if "resource_id" in ev
                else ("fact_id", "doc_id", "quote", "char_start", "char_end"))
        missing = [k for k in keys if ev.get(k) in (None, "")]
        if missing:
            problems.append(f"evidence[{i}] is missing {missing}")
            continue
        texts = [k for k in keys if not k.startswith("char_")]
        if (not all(isinstance(ev[k], str) for k in texts)
                or not FACT_ID.fullmatch(ev["fact_id"])):
            problems.append(f"evidence[{i}]: {', '.join(texts)} must be text, fact_id like F1")
        elif "resource_id" not in ev and not (
                _whole(ev["char_start"]) and _whole(ev["char_end"])
                and 0 <= ev["char_start"] < ev["char_end"]):
            problems.append(f"evidence[{i}]: char_start and char_end must be whole numbers with "
                            "0 <= char_start < char_end")
    return problems


def request_problems(req: dict) -> list[str]:
    """Why `req` is not a well-formed submission request (empty list = it is). Shape only: whether
    the nurse actually approved it is decided in service.approval_problems."""
    if not isinstance(req, dict):
        return ["the submission request must be an object"]
    problems = case_id_problems(req.get("case_id")) + section_problems(req, FIELDS)
    problems += order_problems(req.get("order"))
    approval = req.get("approval") if isinstance(req.get("approval"), dict) else {}
    sha = approval.get("letter_sha256")
    if isinstance(sha, str) and sha and not SHA256.fullmatch(sha):
        problems.append("approval.letter_sha256 must be 64 lowercase hex characters")
    return problems + evidence_problems(req.get("evidence"))


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def build_request_bundle(req: dict) -> dict:
    """The PAS request Bundle for a well-formed submission request."""
    problems = request_problems(req)
    if problems:
        raise ValueError("not a submission request: " + "; ".join(problems))
    case = req["case_id"]
    patient, coverage, order, orderer = req["patient"], req["coverage"], req["order"], req["orderer"]
    letter, approval = req["letter"]["text"], req["approval"]

    def uid(key: str) -> str:
        return str(uuid.uuid5(NAMESPACE, f"{case}:{key}"))

    def ref(key: str) -> dict:
        return {"reference": f"urn:uuid:{uid(key)}"}

    def entry(key: str, resource: dict) -> dict:
        return {"fullUrl": f"urn:uuid:{uid(key)}", "resource": {**resource, "id": uid(key)}}

    patient_res = {"resourceType": "Patient",
                   "identifier": [{"system": "urn:pa-agent:ehr-patient", "value": patient["id"]}],
                   "gender": patient["gender"], "birthDate": patient["birth_date"]}
    if patient.get("name"):
        patient_res["name"] = [{"text": patient["name"]}]
    insurer = {"resourceType": "Organization", "name": coverage["payer_name"], "active": True}
    coverage_res = {"resourceType": "Coverage", "status": "active",
                    "identifier": [{"system": "urn:pa-agent:ehr-coverage", "value": coverage["id"]}],
                    "subscriberId": coverage["member_id"], "beneficiary": ref("patient"),
                    "payor": [ref("insurer")]}
    practitioner = {"resourceType": "Practitioner",
                    "identifier": [{"system": "urn:pa-agent:ehr-practitioner", "value": orderer["id"]}],
                    "name": [{"text": orderer["name"]}],
                    "qualification": [{"code": {"coding": [
                        {"system": CREDENTIAL_SYSTEM, "code": orderer["credential"]}],
                        "text": orderer["credential"]}}]}
    if orderer.get("npi"):
        practitioner["identifier"].append({"system": "http://hl7.org/fhir/sid/us-npi",
                                           "value": orderer["npi"]})
    service = {"coding": [{"system": CPT, "code": order["cpt"]}]}
    if order.get("description"):
        service["text"] = order["description"]
    diagnoses = [{"coding": [{"system": ICD10CM, "code": code}]} for code in order["diagnosis_codes"]]
    service_request = {"resourceType": "ServiceRequest", "status": "active", "intent": "order",
                       "identifier": [{"system": "urn:pa-agent:ehr-service-request",
                                       "value": order["service_request_id"]}],
                       "code": service, "subject": ref("patient"), "authoredOn": order["authored_on"],
                       "requester": ref("orderer"), "reasonCode": diagnoses,
                       "insurance": [ref("coverage")]}
    contents = [{"attachment": {"contentType": "text/plain", "title": "Medical necessity letter",
                                "data": _b64(letter), "hash": approval["letter_sha256"]}}]
    if req.get("evidence"):
        contents.append({"attachment": {
            "contentType": "application/json", "title": "Cited evidence",
            "data": _b64(json.dumps(req["evidence"], sort_keys=True))}})
    document = {"resourceType": "DocumentReference", "status": "current",
                "type": {"text": "Prior authorization medical necessity letter"},
                "subject": ref("patient"), "date": approval["approved_at"],
                "description": f"Approved for submission by {approval['approved_by']}",
                "content": contents}
    claim = {
        "resourceType": "Claim", "meta": {"profile": [CLAIM_PROFILE]},
        "identifier": [{"system": CASE_SYSTEM, "value": case}],
        "status": "active",
        "type": {"coding": [{"system": CLAIM_TYPE, "code": "professional"}]},
        "use": "preauthorization", "patient": ref("patient"), "created": approval["approved_at"],
        "insurer": ref("insurer"), "provider": ref("orderer"),
        "priority": {"coding": [{"system": PRIORITY, "code": order.get("priority", "normal")}]},
        "supportingInfo": [{"sequence": 1,
                            "category": {"coding": [{"system": SUPPORTING_INFO_TYPE,
                                                     "code": "additionalInformation"}]},
                            "valueReference": ref("letter")}],
        "diagnosis": [{"sequence": i + 1, "diagnosisCodeableConcept": dx}
                      for i, dx in enumerate(diagnoses)],
        "insurance": [{"sequence": 1, "focal": True, "coverage": ref("coverage")}],
        "item": [{"sequence": 1,
                  "extension": [{"url": REQUESTED_SERVICE, "valueReference": ref("service-request")}],
                  "diagnosisSequence": list(range(1, len(diagnoses) + 1)),
                  "productOrService": service}],
    }
    return {
        "resourceType": "Bundle", "meta": {"profile": [REQUEST_BUNDLE_PROFILE]},
        "identifier": {"system": SUBMISSION_SYSTEM,
                       "value": f"{case}:{approval['letter_sha256'][:16]}"},
        "type": "collection", "timestamp": approval["approved_at"],
        "entry": [entry("claim", claim), entry("insurer", insurer), entry("coverage", coverage_res),
                  entry("patient", patient_res), entry("service-request", service_request),
                  entry("orderer", practitioner), entry("letter", document)],
    }
