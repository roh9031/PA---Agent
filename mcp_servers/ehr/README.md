# mcp_servers/ehr

EHR MCP server. Read-only tools over HAPI FHIR. Every return object carries resource_id, source_system,
last_updated.

_Status: the five typed tools and `get_chart` work end to end; `get_chart` is checked on all 73 data-v2
cases loaded in HAPI._

## Tools
| Tool | Returns |
|---|---|
| `get_conditions(patient_id)` | Every Condition, oldest first |
| `get_medications(patient_id)` | Every MedicationRequest, oldest first; a `medicationReference` drug is read and returned as the record's `medication` |
| `get_observations(patient_id, category?, since?)` | Observations, oldest first; `category` from a fixed allowlist (laboratory, vital-signs, survey, exam...), `since` = `YYYY-MM-DD` |
| `get_documents(patient_id, since?)` | DocumentReferences as metadata only (attachment `data`/`url` removed), with `has_text` |
| `get_document_text(document_id)` | One document's text, decoded exactly (citation offsets index it) |
| `get_chart(patient_id)` | The whole chart as one cleaned FHIR Bundle (`entry[].resource`) that `agent.extraction.chart.load_chart` reads as is: the extractor's bulk read |

The typed tools serve the drafter and the nurse UI. Listing tools return `{patient_id, count, <records>}`;
each record has `resource_id` (real `Type/id`), `source_system`, `last_updated` and the sanitized
`resource`. A bad filter returns `{"error": ...}` (or `{"found": false, "error": ...}` for
`get_document_text`). **An unknown patient id raises `UnknownPatient`** (an MCP tool error), never
an empty result, which the extractor would read as "nothing documented".

## get_chart
- The patient and everything in their compartment (`Patient/<id>/$everything`, every page), with
  DocumentReference attachments byte-exact.
- Every Practitioner, Medication, Organization and Location those resources reference that
  `$everything` left out. This includes the payer: `Coverage.payor` -> the Capital Health Plan
  Organization, whose `name` the packet needs (mri-4011's was missing before).
- Every practitioner's PractitionerRoles (the extractor's specialty source): ours by
  `practitioner=Practitioner/<id>`; Synthea's name their practitioner by NPI only, which HAPI can't
  search (`:identifier` is unsupported), so all roles are read once, indexed by NPI, and the
  matching ones rewritten to `Practitioner/<id>`. The index is kept between calls and rebuilt only
  when HAPI's PractitionerRoles change (count or newest `lastUpdated`, one cheap request per call),
  so a reload never leaves it stale.
- Conditional `Practitioner?identifier=` references resolved to `Practitioner/<id>`.
- **Provenance is left out:** Synthea's Provenance targets every Synthea resource and none of the
  injected ones (mri-0001: 392 targets, 0 of 33 injected), so it alone would show what was planted.
- A `type: collection` Bundle with no `total` (FHIR allows `total` only on searchset / history
  bundles).
- Synthea's identifier-only references (`Location.managingOrganization`,
  `PractitionerRole.organization` / `.location`) resolved to `Type/<id>` and their targets added,
  so no Organization or Location reference dangles. These lookups are kept for one call only.
- Same cleanup as the typed tools; entries sorted by type then id. About 2 s for the first call
  (the role index), under 1 s after while HAPI is unchanged; mri-4011 (about 13,000 resources)
  takes about 7 s.

## Ids
Real FHIR ids by default (team decision): every fact cites the real DocumentReference / Observation id
so the verifier and the nurse UI can open it in HAPI, and the LLM never sees ids (the extractor shows
notes to the model as N1, N2, ... in date order). `EHRService(opaque_ids=True)` (or passing an
`OpaqueIds`) is an option for a caller that shows records to a model directly; opaque ids change on
every restart.

**The orchestrator passes the real patient id and gets real ids back** (`Patient/<id>` or `<id>`,
as on the MRI order). That id goes to the nurse API as is.

## Using it from the orchestrator
In process, no MCP: the worker is code, not a model choosing tools.

```python
from mcp_servers.ehr.service import EHRService

ehr = EHRService.from_env()          # HAPI_BASE_URL, default http://localhost:8080/fhir; real ids
bundle = ehr.get_chart("Patient/<real id>")   # what agent.extraction.chart.load_chart reads
```

Keep one service per worker: the PractitionerRole index is reused between calls. An unknown
patient raises `UnknownPatient`; an unreachable HAPI raises `HapiError`. The MCP server
(`python -m mcp_servers.ehr.server`) wraps the same service for a model that calls tools.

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
- `tests/test_ehr_mcp_live.py`: `get_chart` read by `load_chart` gives the same patient, MRI order,
  orderer (name, credential, specialty) and notes as the case's built bundle, and every note author
  has a specialty. **Every case loaded in HAPI** (data-v2: 73, both splits; structure only, no note
  text read) gets a whole chart: no Practitioner / Medication / Organization / Location reference
  dangles, no identifier-only organization reference is left, and Capital Health Plan is the payer.
  Also every dev case on `main` whose patient is loaded in the running HAPI (others are skipped, so
  a newer `main` with an older release loaded still passes; skipped without HAPI):
  every tool's results are complete (counts match raw HAPI searches), with no `pa-agent` mark, case id
  or `meta`, every reference in `Type/id` form, and every committed `data/notes/<case>/note-*.txt`
  served byte-for-byte through `get_document_text`. A second pass checks that opaque mode hides every
  real id.

## Known structural tells (builder side, not fixable here)
Injected resources differ in shape from Synthea's, so a model could still guess which are planted:
injected MedicationRequests have `dosageInstruction` / `dispenseRequest` and no `category`; injected
DocumentReferences have `description`, `docStatus` and attachment `title` / `size` / `hash` /
`language` / `creation`, and no `custodian`; exam-category Observations exist only for injected
findings. (data-v1's mri-0107 exam Observation named the spec's finding, "pain worse standing or
extension"; data-v2 is rebuilt with clinical wording.)
