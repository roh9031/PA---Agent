"""The EHR MCP's logic, kept apart from the MCP layer so it can be tested without the MCP SDK.

Reads only from HAPI (never data/scenarios/, data/notes/ or data/synthea/built/: those are the answer
key). Every search is a fixed query built here; there is no pass-through search, because a `_tag`
query would find the planted resources directly.

Every returned record carries `resource_id`, `source_system` and `last_updated` (README), plus the
sanitized FHIR resource. Results are sorted by date, then id, so the order HAPI stored them in
(injected resources were loaded last) never shows.
"""

from __future__ import annotations

from mcp_servers.ehr.hapi_client import HapiClient
from mcp_servers.ehr.sanitize import OpaqueIds, sanitize

SOURCE_SYSTEM = "hapi-fhir"


class EHRService:
    def __init__(self, client: HapiClient, ids: OpaqueIds | None = None, opaque_ids: bool = True):
        self.client = client
        # opaque_ids=False keeps real FHIR ids (tags are still stripped); the team has not yet
        # decided whether id hiding belongs here or in the extractor (see the README).
        self.ids = (ids or OpaqueIds()) if opaque_ids else None

    # --- ids ---------------------------------------------------------------------------------

    def _real_patient_id(self, patient_id: str) -> str:
        """Accepts 'Patient/<id>' or '<id>', real or opaque (from an earlier result)."""
        pid = patient_id.removeprefix("Patient/")
        if self.ids is not None:
            return self.ids.to_real("Patient", pid) or pid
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

    # --- tools -------------------------------------------------------------------------------

    def get_conditions(self, patient_id: str) -> dict:
        """Every Condition (problem list and encounter diagnoses) for one patient, oldest first."""
        pid = self._real_patient_id(patient_id)
        found = self.client.search("Condition", {"subject": f"Patient/{pid}"})
        records = [self._record(r) for r in found]
        records.sort(key=lambda rec: (_condition_date(rec["resource"]), rec["resource_id"]))
        return {"patient_id": self._patient_out(pid), "count": len(records),
                "conditions": records}


def _condition_date(c: dict) -> str:
    return c.get("onsetDateTime") or c.get("recordedDate") or ""
