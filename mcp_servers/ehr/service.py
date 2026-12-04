"""The EHR MCP's logic, kept apart from the MCP layer so it can be tested without the MCP SDK.

Reads only from HAPI (never data/scenarios/, data/notes/ or data/synthea/built/: those are the answer
key). Every search is a fixed query built here; there is no pass-through search, because a `_tag`
query would find the planted resources directly. Caller-supplied filters (`category`, `since`) are
validated against a fixed allowlist or format before they reach HAPI.

Every returned record carries `resource_id`, `source_system` and `last_updated` (README), plus the
sanitized FHIR resource. Results are sorted by date, then id, so the order HAPI stored them in
(injected resources were loaded last) never shows. A bad argument returns an `error` result rather
than raising, so the calling agent reads it instead of retrying an exception.
"""

from __future__ import annotations

import base64
from datetime import date

from mcp_servers.ehr.hapi_client import HapiClient, HapiError
from mcp_servers.ehr.sanitize import OpaqueIds, parse_reference, sanitize

SOURCE_SYSTEM = "hapi-fhir"


class UnknownPatient(LookupError):
    """The patient id is not in HAPI (or is an opaque id this server never handed out).

    Raised rather than returning zero records: an empty list would read as "nothing documented"."""

# FHIR observation-category codes (http://terminology.hl7.org/CodeSystem/observation-category).
# data-v1 holds laboratory, vital-signs, survey, social-history, procedure and exam.
OBSERVATION_CATEGORIES = frozenset({
    "social-history", "vital-signs", "imaging", "laboratory", "procedure", "survey", "exam",
    "therapy", "activity"})
OBSERVATION_CATEGORY_SYSTEM = "http://terminology.hl7.org/CodeSystem/observation-category"


class EHRService:
    def __init__(self, client: HapiClient, ids: OpaqueIds | None = None,
                 opaque_ids: bool = False):
        self.client = client
        # Real ids by default (team decision): facts cite real resource ids so the verifier and
        # the nurse UI can open them, and the LLM never sees ids. Passing `ids` (or
        # opaque_ids=True) turns opaque ids on for a caller that shows records to a model.
        self.ids = ids if ids is not None else (OpaqueIds() if opaque_ids else None)

    # --- ids ---------------------------------------------------------------------------------

    def _real_id(self, rtype: str, given: str) -> str | None:
        """The real id behind 'Type/<id>' or '<id>'. With opaque ids on, only ids this server
        handed out resolve (None otherwise); with them off, the id is taken as is."""
        rid = given.removeprefix(f"{rtype}/")
        if self.ids is None:
            return rid
        return self.ids.to_real(rtype, rid)

    def _real_patient_id(self, patient_id: str) -> str:
        """Accepts 'Patient/<id>' or '<id>', real or opaque (from an earlier result), and checks
        the patient exists. A real patient id is how a case enters the pipeline (the order names
        the patient). Raises UnknownPatient for an id HAPI doesn't have or an opaque id this
        server never handed out."""
        pid = patient_id.removeprefix("Patient/")
        if self.ids is not None:
            real = self.ids.to_real("Patient", pid)
            if real is None and OpaqueIds.looks_opaque(pid):
                raise UnknownPatient(f"unknown patient id {patient_id!r}: not one this server "
                                     "handed out (opaque ids change when the server restarts)")
            pid = real or pid
        try:
            self.client.read("Patient", pid)
        except HapiError as e:
            if e.status in (404, 410):
                raise UnknownPatient(f"no patient {patient_id!r} in the EHR") from e
            raise
        return pid

    def _patient_out(self, real_pid: str) -> str:
        oid = self.ids.to_opaque("Patient", real_pid) if self.ids is not None else real_pid
        return f"Patient/{oid}"

    def _record(self, resource: dict) -> dict:
        clean = sanitize(resource, self.ids)
        return {
            "resource_id": f"{clean['resourceType']}/{clean.get('id', '')}",
            "source_system": SOURCE_SYSTEM,
            "last_updated": (resource.get("meta") or {}).get("lastUpdated"),
            "resource": clean,
        }

    def _listing(self, pid: str, key: str, records: list[dict], date_of) -> dict:
        records.sort(key=lambda rec: (date_of(rec["resource"]), rec["resource_id"]))
        return {"patient_id": self._patient_out(pid), "count": len(records), key: records}

    @staticmethod
    def _error(key: str, message: str) -> dict:
        return {"error": message, "count": 0, key: []}

    # --- tools -------------------------------------------------------------------------------

    def get_conditions(self, patient_id: str) -> dict:
        """Every Condition (problem list and encounter diagnoses) for one patient, oldest first."""
        pid = self._real_patient_id(patient_id)
        found = self.client.search("Condition", {"subject": f"Patient/{pid}"})
        return self._listing(pid, "conditions", [self._record(r) for r in found], _condition_date)

    def get_medications(self, patient_id: str) -> dict:
        """Every MedicationRequest for one patient, oldest first.

        Synthea often names the drug through `medicationReference` (a separate Medication resource)
        rather than `medicationCodeableConcept`; that Medication is read and returned, sanitized,
        as the record's `medication` (None when the request names the drug itself)."""
        pid = self._real_patient_id(patient_id)
        found = self.client.search("MedicationRequest", {"subject": f"Patient/{pid}"})
        meds: dict[str, dict | None] = {}
        records = []
        for r in found:
            rec = self._record(r)
            rec["medication"] = self._medication(r, meds)
            records.append(rec)
        return self._listing(pid, "medications", records, lambda m: m.get("authoredOn") or "")

    def _medication(self, request: dict, cache: dict[str, dict | None]) -> dict | None:
        parsed = parse_reference((request.get("medicationReference") or {}).get("reference"))
        if not parsed or parsed[0] != "Medication":
            return None
        mid = parsed[1]
        if mid not in cache:
            try:
                cache[mid] = sanitize(self.client.read("Medication", mid), self.ids)
            except HapiError as e:
                if e.status != 404:
                    raise
                cache[mid] = None
        return cache[mid]

    def get_observations(self, patient_id: str, category: str | None = None,
                         since: str | None = None) -> dict:
        """Observations (labs, vitals, surveys, exam findings...) for one patient, oldest first.

        `category` must be one of OBSERVATION_CATEGORIES; `since` (YYYY-MM-DD) keeps observations
        on or after that date. A chart can hold hundreds of observations, so filter when you can."""
        params = {}
        if category is not None:
            if category not in OBSERVATION_CATEGORIES:
                return self._error("observations", f"unknown category {category!r}; use one of "
                                   f"{', '.join(sorted(OBSERVATION_CATEGORIES))}")
            params["category"] = f"{OBSERVATION_CATEGORY_SYSTEM}|{category}"
        if since is not None:
            if (day := _iso_day(since)) is None:
                return self._error("observations", f"since must be a date (YYYY-MM-DD), "
                                   f"got {since!r}")
            params["date"] = f"ge{day}"
        pid = self._real_patient_id(patient_id)
        found = self.client.search("Observation", {"subject": f"Patient/{pid}", **params})
        return self._listing(pid, "observations", [self._record(r) for r in found],
                             _observation_date)

    def get_documents(self, patient_id: str, since: str | None = None) -> dict:
        """The patient's clinical documents as metadata only (type, date, author, encounter),
        oldest first; `has_text` says whether get_document_text can read it. The text itself is
        left out: a chart has dozens of notes, and the caller picks which to read."""
        params = {}
        if since is not None:
            if (day := _iso_day(since)) is None:
                return self._error("documents", f"since must be a date (YYYY-MM-DD), got {since!r}")
            params["date"] = f"ge{day}"
        pid = self._real_patient_id(patient_id)
        found = self.client.search("DocumentReference", {"subject": f"Patient/{pid}", **params})
        records = []
        for r in found:
            rec = self._record(r)
            rec["has_text"] = _text_attachment(r) is not None
            for content in rec["resource"].get("content", []):
                attachment = content.get("attachment", {})
                attachment.pop("data", None)
                attachment.pop("url", None)
            records.append(rec)
        return self._listing(pid, "documents", records, lambda d: d.get("date") or "")

    def get_document_text(self, document_id: str) -> dict:
        """The full text of one document, decoded exactly as stored (no whitespace or newline
        changes): citation offsets index this string, and the span check compares slices of it.

        `document_id` is a resource_id from get_documents (`DocumentReference/<id>` or `<id>`).
        With real ids (the default) any existing document can be read; an id that isn't in HAPI
        gives found=false. In opaque mode only ids this server handed out are accepted."""
        rid = self._real_id("DocumentReference", document_id)
        if rid is None:
            return {"found": False, "error": "unknown document id; use a resource_id from "
                                             "get_documents"}
        try:
            doc = self.client.read("DocumentReference", rid)
        except HapiError as e:
            if e.status not in (404, 410):
                raise
            return {"found": False, "error": "document not found"}
        attachment = _text_attachment(doc)
        if attachment is None:
            return {"found": False, "error": "document has no plain-text content"}
        rec = self._record(doc)
        return {
            "found": True,
            "resource_id": rec["resource_id"],
            "source_system": SOURCE_SYSTEM,
            "last_updated": rec["last_updated"],
            "content_type": attachment.get("contentType"),
            "text": base64.b64decode(attachment["data"]).decode("utf-8"),
        }


def _iso_day(value: str) -> str | None:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def _text_attachment(doc: dict) -> dict | None:
    """The first text/plain attachment that carries inline data."""
    for content in doc.get("content", []):
        att = content.get("attachment") or {}
        if att.get("data") and str(att.get("contentType", "")).startswith("text/plain"):
            return att
    return None


def _condition_date(c: dict) -> str:
    return c.get("onsetDateTime") or c.get("recordedDate") or ""


def _observation_date(o: dict) -> str:
    return (o.get("effectiveDateTime") or (o.get("effectivePeriod") or {}).get("start")
            or o.get("issued") or "")
