# mcp_servers/submission

Submission MCP server: turns one nurse-approved case into a Da Vinci PAS request Bundle, posts it to
the payer and reports the answer.

**The rule it enforces: nothing reaches a payer without a nurse's approval of the exact letter being
sent.** A request is refused unless `approval.nurse_approved` is `true`, names the nurse, and
`approval.letter_sha256` is the SHA-256 of `letter.text`. A letter edited after approval no longer
matches its approval and is refused until it is reviewed again. The approval block is written by the
nurse review step, never by an LLM step.

```bash
pip install -e ".[services]"
uvicorn mock_payer.app:app --port 8090                                   # the payer
PAYER_BASE_URL=http://localhost:8090 python -m mcp_servers.submission.server   # stdio MCP server
```

| Tool | |
|---|---|
| `submit_prior_auth(request)` | `request` follows `schemas/submission_request.schema.json`. Returns `submitted: true` with `status` (`approved`, `denied`, `pended`, `error`), `submission_id`, `pre_auth_ref`, or `submitted: false` with `refused` (`invalid_request`, `nurse_approval_required`, `payer_error`) and `problems`. |
| `get_submission_status(submission_id)` | the payer's current answer; poll while `status` is `pended` |

Every result carries `resource_id`, `source_system` and `last_updated`. A refusal is a normal tool
result, not an exception, so a caller has to read it.

| File | |
|---|---|
| `pas_bundle.py` | pure: checks the request's shape and builds the PAS request Bundle (deterministic ids, so a retry is recognised by the payer) |
| `service.py` | the approval gate, submit and status, and the audit events (ids, approver, hashes and outcomes only: no note text, no letter) |
| `payer_client.py` | HTTP to the payer, standard library only; tests replace its `send` |
| `server.py` | the two MCP tools over the service |

The nurse API calls `service.SubmissionService` directly; the orchestrator uses the MCP tools. Both
go through the same gate. Tests: `tests/test_submission.py` (including an end-to-end run against the
mock payer app, in process).
