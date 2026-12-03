# mcp_servers/submission

Submission MCP server: turns one nurse-approved case into a Da Vinci PAS request Bundle, posts it to
the payer and reports the answer.

**The rule it enforces: nothing reaches a payer without a nurse's approval of the exact letter being
sent.** A request is refused unless `approval.nurse_approved` is `true`, names the nurse, and
`approval.letter_sha256` is the SHA-256 of `letter.text`. A letter edited after approval no longer
matches its approval and is refused until it is reviewed again.

**The approval block alone is not proof.** Any caller, the agent included, could write
`nurse_approved: true` and hash its own letter. So the service is built with `approvals`, a lookup
into the nurse review step's records, and submits only if that record exists for the case, is for
this exact letter, and is what the request's `approval` block says. The nurse API passes its own
store; this MCP server asks the nurse API (`GET /cases/{case_id}/approval`, `approvals.py`). No
record, or no way to read one (the API is down), is a refusal.

```bash
pip install -e ".[services]"
uvicorn mock_payer.app:app --port 8090                                   # the payer
uvicorn api.app:app --port 8000                                          # the nurse API (review records)
PAYER_BASE_URL=http://localhost:8090 NURSE_API_URL=http://localhost:8000 \
    python -m mcp_servers.submission.server                              # stdio MCP server
```

| Tool | |
|---|---|
| `submit_prior_auth(request)` | `request` follows `schemas/submission_request.schema.json`. Returns `submitted: true` with `status` (`approved`, `denied`, `pended`, `error`), `submission_id`, `pre_auth_ref`, or `submitted: false` with `refused` (`invalid_request`, `nurse_approval_required`, `payer_error`) and `problems`. |
| `get_submission_status(submission_id)` | the payer's current answer; poll while `status` is `pended`. `submission_id` must be a plain id (it becomes a URL path segment); anything else is refused without a call |

Every result carries `resource_id`, `source_system` and `last_updated`. A refusal is a normal tool
result, not an exception, so a caller has to read it.

| File | |
|---|---|
| `pas_bundle.py` | pure: checks the request's shape (field types, `case_id` as `mri-NNNN`, evidence spans with `0 <= char_start < char_end` or a structured record) and builds the PAS request Bundle (deterministic ids, so a retry is recognised by the payer) |
| `service.py` | the approval gate, submit and status, and the audit events (ids, approver, hashes and outcomes only: no note text, no letter) |
| `approvals.py` | the MCP server's lookup of the nurse API's review record for a case |
| `payer_client.py` | HTTP to the payer, standard library only; tests replace its `send` |
| `server.py` | the two MCP tools over the service |

The nurse API calls `service.SubmissionService` directly; the orchestrator uses the MCP tools. Both
go through the same gate. Tests: `tests/test_submission.py` (including an end-to-end run against the
mock payer app, in process).
