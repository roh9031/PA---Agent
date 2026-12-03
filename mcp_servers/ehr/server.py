"""EHR MCP server: read-only tools over service.EHRService.

    get_conditions(patient_id)                          every Condition for one patient
    get_medications(patient_id)                         every MedicationRequest (+ its Medication)
    get_observations(patient_id, category?, since?)     labs, vitals, surveys, exam findings
    get_documents(patient_id, since?)                   clinical documents, metadata only
    get_document_text(document_id)                      one document's exact text
    get_chart(patient_id)                               the whole chart as one cleaned Bundle

Run it over stdio (the orchestrator starts it as a subprocess):

    HAPI_BASE_URL=http://localhost:8080/fhir python -m mcp_servers.ehr.server

All sanitizing and argument checking lives in the service, so it holds for every caller. Ids are
real FHIR ids (pa-agent marks and `meta` are still stripped); an unknown patient raises, which the
MCP layer returns as a tool error.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from mcp_servers.ehr.hapi_client import DEFAULT_BASE, HapiClient, HapiError
from mcp_servers.ehr.service import EHRService, UnknownPatient

INSTRUCTIONS = (
    "Read-only access to one patient's electronic health record (FHIR). Every record carries a "
    "resource_id (the real FHIR Type/id) you can cite. An unknown patient id is an error, never an "
    "empty result. List documents with get_documents, then read the ones you need with "
    "get_document_text.")


def _as_tool_error(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """An unknown patient or an unreachable EHR comes back to the agent as a tool error it can
    read (the MCP SDK treats any other exception as a server crash)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (UnknownPatient, HapiError) as e:
            raise ToolError(str(e)) from e
    return wrapper


def build_server(service: EHRService | None = None) -> MCPServer:
    service = service or EHRService(HapiClient(os.environ.get("HAPI_BASE_URL", DEFAULT_BASE)))
    server = MCPServer("ehr", instructions=INSTRUCTIONS)

    @server.tool()
    @_as_tool_error
    def get_conditions(patient_id: str) -> dict[str, Any]:
        """Every Condition (diagnoses, problem list) for the patient, oldest first. Each record
        has resource_id, source_system, last_updated and the FHIR resource."""
        return service.get_conditions(patient_id)

    @server.tool()
    @_as_tool_error
    def get_medications(patient_id: str) -> dict[str, Any]:
        """Every medication order (MedicationRequest) for the patient, oldest first. When the
        order names its drug through a separate Medication resource, that resource is in the
        record's `medication` field."""
        return service.get_medications(patient_id)

    @server.tool()
    @_as_tool_error
    def get_observations(patient_id: str, category: str | None = None,
                         since: str | None = None) -> dict[str, Any]:
        """Observations for the patient (labs, vital signs, surveys, exam findings), oldest first.
        Optional `category`: one of activity, exam, imaging, laboratory, procedure, social-history,
        survey, therapy, vital-signs. Optional `since`: a date (YYYY-MM-DD); only observations on
        or after it."""
        return service.get_observations(patient_id, category=category, since=since)

    @server.tool()
    @_as_tool_error
    def get_documents(patient_id: str, since: str | None = None) -> dict[str, Any]:
        """The patient's clinical documents (notes, reports) as metadata only: type, date, author,
        encounter, and has_text. Optional `since`: a date (YYYY-MM-DD). Read a document's text
        with get_document_text and its resource_id."""
        return service.get_documents(patient_id, since=since)

    @server.tool()
    @_as_tool_error
    def get_document_text(document_id: str) -> dict[str, Any]:
        """The full text of one document, exactly as stored, so character offsets into it can be
        cited. `document_id` is a resource_id from get_documents."""
        return service.get_document_text(document_id)

    @server.tool()
    @_as_tool_error
    def get_chart(patient_id: str) -> dict[str, Any]:
        """The patient's whole chart as one cleaned FHIR Bundle (entry[].resource): everything in
        the patient compartment, the practitioners and medications it references, and those
        practitioners' roles. The extractor's bulk read; prefer the typed tools for anything
        narrower."""
        return service.get_chart(patient_id)

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
