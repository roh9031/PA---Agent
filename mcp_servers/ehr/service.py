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
import copy
import os
import urllib.parse
from collections.abc import Mapping
from datetime import date

from mcp_servers.ehr.hapi_client import DEFAULT_BASE, HapiClient, HapiError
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

# get_chart
NPI_SYSTEM = "http://hl7.org/fhir/sid/us-npi"
CONDITIONAL_PRACTITIONER = "Practitioner?identifier="
CHART_FOLLOWED_TYPES = frozenset({"Practitioner", "Medication", "Organization", "Location"})
# Synthea points some references at their target by identifier only (no `reference`); the field
# name says which type to look the identifier up in.
IDENTIFIER_REFERENCE_FIELDS = {"managingOrganization": "Organization", "organization": "Organization",
                               "payor": "Organization", "location": "Location"}
CHART_EXCLUDED_TYPES = frozenset({"Provenance"})


class EHRService:
    def __init__(self, client: HapiClient, ids: OpaqueIds | None = None,
                 opaque_ids: bool = False):
        self.client = client
        # Real ids by default (team decision): facts cite real resource ids so the verifier and
        # the nurse UI can open them, and the LLM never sees ids. Passing `ids` (or
        # opaque_ids=True) turns opaque ids on for a caller that shows records to a model.
        self.ids = ids if ids is not None else (OpaqueIds() if opaque_ids else None)
        # get_chart's role index, with the HAPI fingerprint it was built from
        self._npi_roles: tuple[tuple, dict[str, list[dict]]] | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> EHRService:
        """The service as the orchestrator (or the MCP server) should build it in process:
        `HAPI_BASE_URL` (default http://localhost:8080/fhir), real ids. Nothing is contacted
        until the first call.

            from mcp_servers.ehr.service import EHRService
            ehr = EHRService.from_env()
            bundle = ehr.get_chart("Patient/<real id>")
        """
        env = os.environ if environ is None else environ
        return cls(HapiClient(env.get("HAPI_BASE_URL") or DEFAULT_BASE))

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


    # --- get_chart: the extractor's bulk read --------------------------------------------------

    def get_chart(self, patient_id: str) -> dict:
        """The patient's whole chart as one cleaned FHIR Bundle (`entry[].resource`), which
        `agent.extraction.chart.load_chart` reads as is.

        - the patient and everything in their compartment ($everything, every page), with
          DocumentReference attachments byte-exact;
        - every Practitioner, Medication, Organization and Location those resources reference that
          $everything left out (the payer's Organization, which carries the payer name, included);
        - identifier-only references (Synthea's Location.managingOrganization and
          PractitionerRole.organization / .location) resolved to `Type/<id>`, their target added;
        - the PractitionerRoles of every Practitioner (the extractor's specialty source), found by
          `practitioner=` for ours and by NPI for Synthea's, whose roles point at the practitioner
          by identifier only (HAPI can't search that), rewritten to `Practitioner/<id>`;
        - conditional `Practitioner?identifier=` references resolved to `Practitioner/<id>`;
        - Provenance left out: Synthea's lists every Synthea resource and none of the injected
          ones, so its targets alone would show which resources were planted;
        - sanitized like every tool (no pa-agent marks, no meta, references as Type/id), real ids
          unless this service uses opaque ids; entries sorted by type then id, never load order.
        """
        pid = self._real_patient_id(patient_id)
        chart: dict[str, dict] = {}
        for r in self.client.everything(pid):
            if r.get("resourceType") not in CHART_EXCLUDED_TYPES:
                chart[f"{r['resourceType']}/{r.get('id', '')}"] = r

        self._resolve_conditional_practitioners(chart)
        self._follow_references(chart)
        for practitioner in [r for r in chart.values() if r["resourceType"] == "Practitioner"]:
            for role in self._roles_of(practitioner):
                chart[f"PractitionerRole/{role['id']}"] = role
        # roles, locations and the newly added resources point at more organizations / locations;
        # identifier lookups are remembered for this call only, so a HAPI reload never goes stale
        lookups: dict[str, str | None] = {}
        for _ in range(3):
            if not (self._resolve_identifier_references(chart, lookups)
                    | self._follow_references(chart)):
                break

        resources = [sanitize(r, self.ids) for r in chart.values()]
        resources.sort(key=lambda r: (r["resourceType"], r.get("id", "")))
        # no `total`: FHIR allows it only on searchset and history bundles
        return {"resourceType": "Bundle", "type": "collection",
                "entry": [{"resource": r} for r in resources]}

    def _follow_references(self, chart: dict[str, dict]) -> bool:
        """Add every Practitioner, Medication, Organization and Location a chart resource
        references that isn't in the chart yet. True if anything was added."""
        added = False
        for ref in sorted(_literal_references(chart.values())):
            rtype, rid = ref.split("/", 1)
            if rtype in CHART_FOLLOWED_TYPES and ref not in chart:
                found = self._read_or_none(rtype, rid)
                if found is not None:
                    chart[ref] = found
                    added = True
        return added

    def _resolve_identifier_references(self, chart: dict[str, dict],
                                       cache: dict[str, str | None]) -> bool:
        """Identifier-only references (Synthea's Location.managingOrganization and
        PractitionerRole.organization / .location) -> `Type/<id>`, in place, when exactly one
        resource has that identifier; the display is kept. True if any reference changed."""
        changed = False

        def resolve(node, field: str | None) -> None:
            nonlocal changed
            if isinstance(node, dict):
                ident = node.get("identifier")
                rtype = node.get("type") or IDENTIFIER_REFERENCE_FIELDS.get(field or "")
                if (isinstance(ident, dict) and "reference" not in node
                        and rtype in CHART_FOLLOWED_TYPES
                        and ident.get("system") and ident.get("value")):
                    key = f"{rtype}?{ident['system']}|{ident['value']}"
                    if key not in cache:
                        hits = self.client.search(rtype, {
                            "identifier": f"{ident['system']}|{ident['value']}"})
                        cache[key] = hits[0]["id"] if len(hits) == 1 else None
                    if cache[key] is not None:
                        node.pop("identifier")
                        node["reference"] = f"{rtype}/{cache[key]}"
                        changed = True
                for key, value in node.items():
                    resolve(value, key)
            elif isinstance(node, list):
                for value in node:
                    resolve(value, field)

        for resource in list(chart.values()):
            resolve(resource, None)
        return changed

    def _read_or_none(self, rtype: str, rid: str) -> dict | None:
        try:
            return self.client.read(rtype, rid)
        except HapiError as e:
            if e.status not in (404, 410):
                raise
            return None

    def _resolve_conditional_practitioners(self, chart: dict[str, dict]) -> None:
        """`Practitioner?identifier=<system>|<value>` -> `Practitioner/<id>` (in place), adding the
        practitioner to the chart; left alone unless exactly one practitioner matches."""
        cache: dict[str, dict | None] = {}

        def resolve(node) -> None:
            if isinstance(node, dict):
                ref = node.get("reference")
                if isinstance(ref, str) and ref.startswith(CONDITIONAL_PRACTITIONER):
                    ident = urllib.parse.unquote(ref.removeprefix(CONDITIONAL_PRACTITIONER))
                    if ident not in cache:
                        hits = self.client.search("Practitioner", {"identifier": ident})
                        cache[ident] = hits[0] if len(hits) == 1 else None
                    if (p := cache[ident]) is not None:
                        node["reference"] = f"Practitioner/{p['id']}"
                        chart.setdefault(f"Practitioner/{p['id']}", p)
                for value in list(node.values()):
                    resolve(value)
            elif isinstance(node, list):
                for value in node:
                    resolve(value)

        for resource in list(chart.values()):
            resolve(resource)

    def _roles_of(self, practitioner: dict) -> list[dict]:
        pid = practitioner["id"]
        roles = list(self.client.search("PractitionerRole",
                                        {"practitioner": f"Practitioner/{pid}"}))
        for npi in _npis(practitioner):
            for role in self._roles_by_npi().get(npi, []):
                role = copy.deepcopy(role)
                role["practitioner"] = {"reference": f"Practitioner/{pid}",
                                        **({"display": d} if (d := role["practitioner"].get(
                                            "display")) else {})}
                roles.append(role)
        return roles

    def _roles_by_npi(self) -> dict[str, list[dict]]:
        """NPI -> the PractitionerRoles that name their practitioner by NPI only (Synthea's).

        Reading every role takes about a second, so the index is kept between calls and rebuilt
        only when HAPI's roles change (count or newest lastUpdated), e.g. after a reload."""
        fingerprint = self.client.fingerprint("PractitionerRole")
        if self._npi_roles is None or self._npi_roles[0] != fingerprint:
            index: dict[str, list[dict]] = {}
            for role in self.client.search("PractitionerRole", {}):
                who = role.get("practitioner") or {}
                ident = who.get("identifier") or {}
                if "reference" not in who and ident.get("system") == NPI_SYSTEM:
                    index.setdefault(ident.get("value", ""), []).append(role)
            self._npi_roles = (fingerprint, index)
        return self._npi_roles[1]


def _literal_references(resources) -> set[str]:
    """Every literal `Type/id` reference in the resources (normalised)."""
    found: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            parsed = parse_reference(node.get("reference")) if isinstance(
                node.get("reference"), str) else None
            if parsed:
                found.add(f"{parsed[0]}/{parsed[1]}")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for r in resources:
        walk(r)
    return found


def _npis(practitioner: dict) -> list[str]:
    return [i["value"] for i in practitioner.get("identifier", [])
            if i.get("system") == NPI_SYSTEM and i.get("value")]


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
