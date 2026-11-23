# mcp_servers/ehr

EHR MCP server. Read-only tools over HAPI FHIR. Every return object carries resource_id, source_system,
last_updated.

_Status: slice 1. `get_conditions` works end to end; the other tools are next._

## Layout
| File | Job |
|---|---|
| `hapi_client.py` | Talks to HAPI (stdlib `urllib`); every search follows HAPI's `next` page links |
| `sanitize.py` | Removes what marks planted records: `urn:pa-agent:` tags and identifiers, `meta`, and real ids (opaque ids instead, also inside references) |
| `service.py` | The tools' logic, as plain Python (testable without the MCP SDK) |
| `server.py` | Thin MCP wrapper (`mcp.server.mcpserver.MCPServer`, same as the Submission MCP) |

Run: `HAPI_BASE_URL=http://localhost:8080/fhir python -m mcp_servers.ehr.server` (stdio). Needs the MCP
SDK: `pip install "mcp>=2,<3"`.

## Rules
- Reads only HAPI. Never `data/scenarios/`, `data/notes/` or `data/synthea/built/` (the answer key).
- No pass-through search: a `_tag` query would find the planted resources directly.
- Results are sorted by date, then id, so HAPI's storage order (injected resources loaded last) never shows.
- The sanitizing rules match the extractor's chart reader (`agent/extraction/chart.py` on the `extractor`
  branch); they are copied here, not imported, because that branch is not merged yet.

## Tests
- `tests/test_ehr_mcp.py`: fake HAPI, runs in CI.
- `tests/test_ehr_mcp_live.py`: all 16 data-v1 dev cases against a running HAPI (skipped without one):
  each case's Conditions come back complete, with no `pa-agent` mark, case id or real FHIR id.

## Open questions (for the extractor / orchestration owners)
1. **Tool list.** The deck names `get_conditions`, `get_medications`, `get_observations`, `get_documents`,
   `get_document_text`. The extractor also reads Encounters (with practitioner role and specialty),
   Procedures, DiagnosticReports / ImagingStudies, the MRI ServiceRequest (requester credential, for the
   orderer gate), Coverage, and Patient birth date and sex (age gate). Extra typed tools, or one
   `get_chart(patient_id)` returning a sanitized bundle that `load_chart` can take as is?
2. **Where opaque ids live.** Here (`EHRService(opaque_ids=True)`, the default) or only in the extractor?
   If here, the span verifier, the nurse UI and submission need the real ids back through an internal
   lookup (`OpaqueIds.to_real`), which no tool exposes.
3. **Note window.** `get_documents` will take a `since` date so the extractor can ask for the last 12 months.
