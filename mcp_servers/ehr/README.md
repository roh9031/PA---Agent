# mcp_servers/ehr

EHR MCP server. Read-only tools over HAPI FHIR. Every return object carries resource_id, source_system,
last_updated.

_Status: the five typed tools work end to end on the data-v1 dev cases. Next: `get_chart(patient_id)`,
the extractor's bulk read (a cleaned FHIR bundle that `agent.extraction.chart.load_chart` takes as
is), in its own PR._

## Tools
| Tool | Returns |
|---|---|
| `get_conditions(patient_id)` | Every Condition, oldest first |
| `get_medications(patient_id)` | Every MedicationRequest, oldest first; a `medicationReference` drug is read and returned as the record's `medication` |
| `get_observations(patient_id, category?, since?)` | Observations, oldest first; `category` from a fixed allowlist (laboratory, vital-signs, survey, exam...), `since` = `YYYY-MM-DD` |
| `get_documents(patient_id, since?)` | DocumentReferences as metadata only (attachment `data`/`url` removed), with `has_text` |
| `get_document_text(document_id)` | One document's text, decoded exactly (citation offsets index it) |

The typed tools serve the drafter and the nurse UI. Listing tools return `{patient_id, count, <records>}`;
each record has `resource_id` (real `Type/id`), `source_system`, `last_updated` and the sanitized
`resource`. A bad filter returns `{"error": ...}` (or `{"found": false, "error": ...}` for
`get_document_text`). **An unknown patient id raises `UnknownPatient`** (an MCP tool error), never
an empty result, which the extractor would read as "nothing documented".

## Ids
Real FHIR ids by default (team decision): every fact cites the real DocumentReference / Observation id
so the verifier and the nurse UI can open it in HAPI, and the LLM never sees ids (the extractor shows
notes to the model as N1, N2, ... in date order). `EHRService(opaque_ids=True)` (or passing an
`OpaqueIds`) is an option for a caller that shows records to a model directly; opaque ids change on
every restart.

## Layout
| File | Job |
|---|---|
| `hapi_client.py` | Talks to HAPI (stdlib `urllib`): follows every `next` page, rebuilt on its own base URL (HAPI in Docker can name its container host) with its own path prefix (HAPI's base path is learned from the first page's `self` link, so a proxy such as `/ehr/fhir` works); keeps only `match` / `include` entries; every failure (HTTP error, unreachable, timeout, non-JSON reply) is a `HapiError` |
| `sanitize.py` | Drops `urn:pa-agent:` tags, identifiers and codings (the extractor's own `agent.extraction.chart.sanitize`, imported so the two never drift; a coded concept keeps its text, e.g. the "PT" / "DC" credential), drops `meta`, writes every reference as plain `Type/id` |
| `service.py` | The tools' logic, as plain Python (testable without the MCP SDK) |
| `server.py` | Thin MCP wrapper (`mcp.server.mcpserver.MCPServer`, same as the Submission MCP); `UnknownPatient` / `HapiError` become tool errors |

Run: `HAPI_BASE_URL=http://localhost:8080/fhir python -m mcp_servers.ehr.server` (stdio). Needs the MCP
SDK: `pip install "mcp>=2,<3"`.

## Rules
- Reads only HAPI. Never `data/scenarios/`, `data/notes/` or `data/synthea/built/` (the answer key).
- No pass-through search: a `_tag` query would find the planted resources directly.
- Results are sorted by date, then id, so HAPI's storage order (injected resources loaded last) never shows.

## Tests
- `tests/test_ehr_mcp.py`: fake HAPI, runs in CI.
- `tests/test_ehr_mcp_live.py`: every dev case on `main` whose patient is loaded in the running HAPI
  (others are skipped, so a newer `main` with data-v1 loaded still passes; skipped without HAPI):
  every tool's results are complete (counts match raw HAPI searches), with no `pa-agent` mark, case id
  or `meta`, every reference in `Type/id` form, and every committed `data/notes/<case>/note-*.txt`
  served byte-for-byte through `get_document_text`. A second pass checks that opaque mode hides every
  real id.

## Known structural tells (builder side, not fixable here)
Injected resources differ in shape from Synthea's, so a model could still guess which are planted:
injected MedicationRequests have `dosageInstruction` / `dispenseRequest` and no `category`; injected
DocumentReferences have `description`, `docStatus` and attachment `title` / `size` / `hash` /
`language` / `creation`, and no `custodian`; exam-category Observations exist only for injected
findings. In data-v1, one exam Observation's `code.text` is still the spec's finding name ("pain
worse standing or extension", mri-0107); builder commit 73e6061 fixes that for the next release.
