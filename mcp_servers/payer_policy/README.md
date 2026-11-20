# mcp_servers/payer_policy

Payer Policy MCP server. Serves structured, human-reviewed criteria from /policies. Never interprets raw PDFs live.

Planned tools (project deck, slide 17): `check_pa_required` (payer, plan, CPT -> required?, with the
policy id, version and effective date, from `applies_to`), `get_policy_criteria` (gates, criteria and
evidence types) and `get_required_attachments` (a criterion's `supporting_documents`).

- `integrity.py`: `policy_problems(policy)`, the cross-reference checks a policy needs beyond its schema
  (every leaf's evidence type and attribute declared, parameters, documents and decision records exist
  and are used, criterion references only in the decision logic and covering every criterion, unique
  ids, no derived-evidence cycles, every `source_ref` page inside the source, and no leaf that would
  count a denied finding as present). `load_policy(path)` raises `PolicyError` on any schema or
  integrity problem: the server must refuse such a policy.
- `policy_files()` lists every policy; the Coding MCP reads its CPT subset from their
  `applies_to.services` (`mcp_servers/coding/README.md`).

_Status: server not started; policy loading checks done._
