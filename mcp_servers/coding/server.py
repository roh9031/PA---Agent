"""Coding MCP server: four tools over service.CodingService (contract: mcp_servers/coding/README.md).

    get_code_details(code)             one ICD-10-CM or CPT code's entry
    validate_code_pair(icd10, cpt)     a diagnosis and a procedure for one request
    suggest_cpt_hcpcs(text)            CPT codes from the policies' services for a procedure
    suggest_icd10(text, limit)         billable ICD-10-CM codes for a phrase

Run it over stdio (the orchestrator starts it as a subprocess), with Postgres up and icd10cm_codes
loaded (make icd10cm):

    python -m mcp_servers.coding.server

It never decides medical necessity: a bad code is a flag for the nurse, not a different decision.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from mcp_servers.coding.lookups import (
    Icd10Unavailable,
    PostgresIcd10,
    load_cpt_services,
    load_pairs,
)
from mcp_servers.coding.service import CodingService

INSTRUCTIONS = (
    "Looks up, validates and suggests diagnosis (ICD-10-CM) and procedure (CPT) codes. Check every "
    "code with validate_code_pair before it goes on a request; a problem (unknown code, non-billable "
    "header such as the retired M54.5, CPT no policy covers, pair not on the reviewed list) is a flag "
    "to fix the code, never a reason to approve or deny. Suggestions only propose codes. This server "
    "never decides medical necessity.")


def build_service() -> CodingService:
    from scripts.db import connect

    return CodingService(PostgresIcd10(connect), load_cpt_services(), load_pairs())


def build_server(service: CodingService | None = None) -> MCPServer:
    service = service or build_service()
    server = MCPServer("coding", instructions=INSTRUCTIONS)

    @server.tool()
    def get_code_details(code: str) -> dict[str, Any]:
        """One code, with or without the dot ("M54.50", "M5450", "72148"). Returns found, system,
        code (dotted for ICD-10), display, billable and, for ICD-10, status "billable" or "header"
        (a non-billable category such as M54.5, with billable `suggestions`). Unknown: found false."""
        return service.get_code_details(code)

    @server.tool()
    def validate_code_pair(icd10: str, cpt: str) -> dict[str, Any]:
        """Check a diagnosis and a procedure for one request. `valid` is true only if `problems` is
        empty; each problem has code, kind (unknown_code, not_billable, cpt_not_covered,
        pair_not_supported) and message. Also returns both codes' details."""
        return service.validate_code_pair(icd10, cpt)

    @server.tool()
    def suggest_cpt_hcpcs(text: str) -> dict[str, Any]:
        """Ranked CPT candidates from the policies' services only (72148, 72149, 72158) for a
        procedure description, each with display and a short `why`."""
        return service.suggest_cpt_hcpcs(text)

    @server.tool()
    def suggest_icd10(text: str, limit: int = 10) -> dict[str, Any]:
        """Ranked billable ICD-10-CM candidates for a phrase, each with code, display and score.
        Never a code that is not in the table."""
        return service.suggest_icd10(text, limit)

    return server


def main() -> None:
    try:
        server = build_server()
    except Icd10Unavailable as exc:  # refuse to start rather than call every valid code unknown
        raise SystemExit(f"coding MCP: {exc}") from exc
    server.run("stdio")


if __name__ == "__main__":
    main()
