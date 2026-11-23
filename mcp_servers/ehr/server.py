"""EHR MCP server: read-only tools over service.EHRService.

    get_conditions(patient_id)    every Condition for one patient

Run it over stdio (the orchestrator starts it as a subprocess):

    HAPI_BASE_URL=http://localhost:8080/fhir python -m mcp_servers.ehr.server

All sanitizing lives in the service, so it holds for every caller.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer

from mcp_servers.ehr.hapi_client import DEFAULT_BASE, HapiClient
from mcp_servers.ehr.service import EHRService

INSTRUCTIONS = (
    "Read-only access to one patient's electronic health record (FHIR). Every record carries a "
    "resource_id you can cite. Ids are opaque and only valid within this server's session.")


def build_server(service: EHRService | None = None) -> MCPServer:
    service = service or EHRService(HapiClient(os.environ.get("HAPI_BASE_URL", DEFAULT_BASE)))
    server = MCPServer("ehr", instructions=INSTRUCTIONS)

    @server.tool()
    def get_conditions(patient_id: str) -> dict[str, Any]:
        """Every Condition (diagnoses, problem list) for the patient, oldest first. Each record
        has resource_id, source_system, last_updated and the FHIR resource."""
        return service.get_conditions(patient_id)

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
