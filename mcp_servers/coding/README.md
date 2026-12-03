# mcp_servers/coding

Coding MCP server: the code dictionary. It answers questions about diagnosis (ICD-10-CM) and
procedure (CPT) codes. Retrieval proposes, the code table validates.

**It never decides medical necessity.** Approve / needs info / deny comes only from the policy
engine (`agent/criteria/`, reading `policies/`). A bad code is a flag on the request ("fix this code
before sending"), not a different decision: the spec guide's retired-code case (P7 #8, M54.5 on the
order) expects APPROVED.

_Status: built to this contract (`service.py` pure logic, `lookups.py` data sources, `server.py` MCP
tools; `tests/test_coding.py` runs the cases below). This README stays the contract._

## Tools (project deck, slide 17)

| Tool | Input | Returns |
|---|---|---|
| `get_code_details(code)` | `"M54.50"`, `"M5450"` or `"72148"` | `found`; `system`; `code` (dotted for ICD-10); `display`; `billable`; for ICD-10 `status`: `billable` or `header` (a category that is not billable, e.g. M54.5, retired 2021-10-01). Unknown code: `found: false`. A code of another shape (a SNOMED code, `"72148-26"` with a modifier) keeps its shape and says why it was not looked up. |
| `validate_code_pair(icd10, cpt)` | `"M54.50"`, `"72148"` | `valid` and `problems`, each `{code, kind, message}` with `kind` one of `unknown_code`, `not_billable`, `cpt_not_covered` (not a service of any policy), `pair_not_supported` (the diagnosis is not on the reviewed list for that CPT); plus both codes' details. |
| `suggest_cpt_hcpcs(text)` | `"MRI lumbar spine without contrast"` | Ranked candidates **from the CPT subset only** (`72148`, `72149`, `72158`), each with `display` and a short `why`; only when the text names an MRI of the lumbar spine (else no candidates and a `problems` entry). Contrast stated two ways is ranked by wording only, with a note. |
| `suggest_icd10(text, limit=10)` | `"low back pain"` | Ranked **billable** candidates from `icd10cm_codes`, each with `code`, `display`, `score`. Never a code that is not in the table. |

Rules every tool follows (as `mcp_servers/submission` does):

- **A refusal is a normal result**, not an exception (`found: false`, `valid: false` with
  `problems`), so the calling agent has to read it rather than retry.
- **Every result says where it came from**: `source_system` (`icd10cm_codes fy2026`, or for CPT
  the policy id, version and review status) and `last_updated` (the ICD-10-CM release, or the
  policy's effective date), the same as the Policy MCP reports for that policy.
- **Codes are accepted with or without the dot** and returned dotted, with their system URI:
  ICD-10-CM `http://hl7.org/fhir/sid/icd-10-cm`, CPT `http://www.ama-assn.org/go/cpt` (CLAUDE.md
  conventions).
- **It refuses to start** if `icd10cm_codes` is missing or holds no billable codes (an empty table
  would call every valid code unknown).
- Pure logic in `service.py` (takes the lookups as arguments), a thin `server.py`
  (`mcp.server.mcpserver.MCPServer` over stdio, like `mcp_servers/submission/server.py`), and the
  `mcp` dependency from the `services` extra in `pyproject.toml`.

## Data

| Data | Where it comes from | Notes |
|---|---|---|
| ICD-10-CM codes | `icd10cm_codes` in Postgres (`db/migrations/0001_icd10cm_codes.sql`, loaded by `scripts/load_icd10cm.py`, FY2026) | `code` (no dot), `code_dotted`, `billable`, `short_desc`, `long_desc`. Headers are rows with `billable = false`. |
| CPT subset | **The policies' CPT `applies_to.services`** (other systems skipped, as the Policy MCP does): `policy_files()` and `load_policy()` in `mcp_servers/payer_policy/integrity.py` | One source of truth, so the code desk and the rules desk can never disagree about which MRI codes exist. CPT is AMA-licensed: never add codes beyond what a policy names (`docs/compliance.md`). |
| Diagnosis-procedure pairs | New reviewed file, `data/reference/code_pairs/mri_lumbar.json` | Which diagnoses support a lumbar MRI is a **policy decision (P3)**: the PDF names no codes. Shape below. Every code must be verified (CLAUDE.md: never typed from memory) and billable in `icd10cm_codes`. |

Pair file shape (exact codes only; a prefix rule can come later if the list grows):

```json
{
  "policy_id": "chp_mri_lumbar_outpatient_com",
  "cpt": ["72148", "72149", "72158"],
  "diagnoses": [
    {"code": "M54.50", "display": "Low back pain, unspecified"},
    {"code": "M54.16", "display": "Radiculopathy, lumbar region"}
  ],
  "review": {"status": "draft", "reviewed_by": null, "reviewed_on": null}
}
```

Start with the two codes above (already verified in `data/generators/config/verified_codes.json`);
P3 supplies the rest of the reviewed list.

## Tests

CI has no database, so tests must not need one (CLAUDE.md): the service takes its lookups as
arguments, and tests build them from `tests/fixtures/icd10cm/order_sample.txt` with
`scripts.load_icd10cm.parse_order_file` (it has M54.5, M54.50 and M54.16). `PostgresIcd10` runs
against a fake connection in CI; the test against a real database skips when it is absent. Cases every version must pass:

| Call | Expected |
|---|---|
| `get_code_details("M5450")` | found, `M54.50`, billable |
| `get_code_details("M54.5")` | found, `status: header`, not billable |
| `get_code_details("Z99.999")` | `found: false` |
| `get_code_details("72149")` | found, CPT, the policy's display |
| `validate_code_pair("M54.50", "72148")` | valid |
| `validate_code_pair("M54.5", "72148")` | not valid, `not_billable` |
| `validate_code_pair("M54.50", "99213")` | not valid, `cpt_not_covered` |
| `suggest_cpt_hcpcs("lumbar MRI with and without contrast")` | `72158` first |
| `suggest_icd10("low back pain")` | only billable codes; `M54.50` among them |

## Who calls it

- **Orchestrator, step 3 (map codes):** `suggest_icd10` / `suggest_cpt_hcpcs` for codes not on the
  order, then `validate_code_pair`.
- **Verifier, step 8:** `get_code_details` and `validate_code_pair` on every code in the drafted
  letter; a problem becomes a flag for the nurse.
- Later, `suggest_icd10` moves to hybrid keyword + pgvector search (deck slide 16); the tool's
  shape does not change.
