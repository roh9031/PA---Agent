# mcp_servers/payer_policy

Payer Policy MCP server. Serves structured, human-reviewed criteria from /policies. Never interprets raw PDFs live.

**It serves the rulebook and never decides.** The policy engine (`agent/criteria/engine.py`) evaluates
the criteria, the orchestrator calls it as a plain library, and a nurse reviews every packet.

## Tools (project deck, slide 17)

| Tool | Input | Output |
|---|---|---|
| `check_pa_required` | `cpt`, `product` (default `Commercial`), `setting` (default `outpatient`), `payer` (optional) | `required` (true / false, or **null when unknown**), `status` (`found`, `no_policy`, `no_policy_for_plan`, `not_reviewed`, `invalid_input`) and the matching policies, from each policy's `applies_to` |
| `get_policy_criteria` | `policy_id` **or** `cpt` (exactly one) | the gate ids, criteria (id and title) and `policy`: the whole encoding, to pass to the engine unchanged (a copy) |
| `get_required_attachments` | `policy_id`, `criteria` (one id, a list, or none for all) | the documents that support those gates and criteria, in the policy's order, each with its description and the ids it supports; unknown ids under `problems` |

Rules every answer follows:

- **Unknown is never "not required".** A CPT no policy names, or one named only for another payer,
  product or setting, gives `required: null`: ask the payer.
- **Every answer names its source:** `policy_id`, `policy_version`, `effective_date`, `review_status`,
  `source_system`, `last_updated`. A policy that is not yet `reviewed` (`draft`, `in_review`) carries
  a `warning` and is for development only; `--require-reviewed` serves reviewed policies only.
- **A bad input is an answer, never an exception** (`found: false`, `invalid_input` or `problems`).
  Arguments of the wrong type (a number for `cpt`) are rejected by the MCP layer from the tool's
  input schema.

## Run

```bash
pip install -e '.[services]'
python -m mcp_servers.payer_policy.server [--require-reviewed]
```

Over stdio (the orchestrator starts it as a subprocess). At start-up it loads every policy under
`policies/` with `load_policy`; a policy failing its schema or integrity checks stops the server.

## Files

- `service.py`: `PolicyService`, the three tools as pure logic over already loaded policies (no I/O).
- `server.py`: the MCP wrapper (`MCPServer("payer_policy")`), `build_service()` and `main()`.
- `integrity.py`: `policy_problems(policy)`, the cross-reference checks a policy needs beyond its schema
  (every leaf's evidence type and attribute declared, parameters, documents and decision records exist
  and are used, criterion references only in the decision logic and covering every criterion, unique
  ids, no derived-evidence cycles, every `source_ref` page inside the source, and no leaf that would
  count a denied finding as present). `load_policy(path)` raises `PolicyError` on any schema or
  integrity problem: the server refuses such a policy.
- `policy_files()` lists every policy; the Coding MCP reads its CPT subset from their
  `applies_to.services` (`mcp_servers/coding/README.md`).

Tests: `tests/test_payer_policy.py` (the server tests skip without the MCP SDK, as in CI).
