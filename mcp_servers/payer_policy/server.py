"""Payer Policy MCP server: three tools over service.PolicyService (contract:
mcp_servers/payer_policy/README.md).

    check_pa_required(cpt, product, setting, payer)   does this service need prior authorization?
    get_policy_criteria(policy_id | cpt)               the reviewed policy encoding for the engine
    get_required_attachments(policy_id, criteria)      the documents each gate / criterion needs

Run it over stdio (the orchestrator starts it as a subprocess); it reads every policy under
policies/ at start-up and refuses to start if one fails its schema or integrity checks:

    python -m mcp_servers.payer_policy.server [--require-reviewed]

It serves the rulebook and never decides: the policy engine (agent/criteria/engine.py) evaluates
the criteria, and a nurse reviews every packet.
"""

from __future__ import annotations

import argparse
from typing import Any

from mcp.server.mcpserver import MCPServer

from mcp_servers.payer_policy.integrity import load_policy, policy_files
from mcp_servers.payer_policy.service import PolicyService

INSTRUCTIONS = (
    "Serves the payer's prior-authorization policies as reviewed, structured criteria. Call "
    "check_pa_required first: required null means no policy covers the service for this plan "
    "(unknown, ask the payer), never 'not required'. get_policy_criteria returns the policy encoding "
    "to pass to the policy engine unchanged; get_required_attachments lists the documents the packet "
    "needs for each gate and criterion. Every answer names its policy id, version and review status; "
    "a draft policy carries a warning and is for development only. This server never decides medical "
    "necessity.")


def build_service(require_reviewed: bool = False) -> PolicyService:
    """Every policy under policies/, each checked by load_policy (PolicyError stops the start)."""
    return PolicyService([load_policy(p) for p in policy_files()], require_reviewed)


def build_server(service: PolicyService | None = None) -> MCPServer:
    service = service or build_service()
    server = MCPServer("payer_policy", instructions=INSTRUCTIONS)

    @server.tool()
    def check_pa_required(cpt: str, product: str = "Commercial", setting: str = "outpatient",
                          payer: str | None = None) -> dict[str, Any]:
        """Whether a procedure (CPT, e.g. "72148") needs prior authorization for a plan. Returns
        required (true / false, or null when unknown), status (found, no_policy,
        no_policy_for_plan, not_reviewed, invalid_input) and, when found, the matching policies with
        their id, version, review status, title and the service."""
        return service.check_pa_required(cpt, product, setting, payer)

    @server.tool()
    def get_policy_criteria(policy_id: str | None = None, cpt: str | None = None) -> dict[str, Any]:
        """One policy by its id or by a CPT code it covers (give exactly one). Returns found, the
        policy id, version and review status, the gate ids, the criteria (id and title) and
        `policy`: the whole encoding for the policy engine. Unknown or ambiguous: found false."""
        return service.get_policy_criteria(policy_id, cpt)

    @server.tool()
    def get_required_attachments(policy_id: str,
                                 criteria: str | list[str] | None = None) -> dict[str, Any]:
        """The documents that support the given gates and criteria (one id such as "C1", a list,
        or none for all), in the policy's order, each with a description and the ids it supports.
        Unknown ids are listed in `problems`."""
        return service.get_required_attachments(policy_id, criteria)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Payer Policy MCP server (stdio)")
    parser.add_argument("--require-reviewed", action="store_true",
                        help="serve only policies whose review status is 'reviewed'")
    args = parser.parse_args()
    build_server(build_service(args.require_reviewed)).run("stdio")


if __name__ == "__main__":
    main()
