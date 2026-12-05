# api

Intake + nurse review API (FastAPI). It receives the agent's review packet for a case, re-checks every
cited quote, records the nurse's decision and sends approved cases to the payer through the
Submission service.

```bash
pip install -e ".[services]"
uvicorn mock_payer.app:app --port 8090          # the payer
uvicorn api.app:app --port 8000                 # this API (docs at http://localhost:8000/docs)
python scripts/load_demo_cases.py               # fill the queue with the 16 dev cases
```

| Endpoint | |
|---|---|
| `POST /intake` | register an order for the agent to work on (`received`): `patient_id`, `service_request_id`, `requested_by`, `case_id`, and optionally `submission_date` (YYYY-MM-DD, the orchestrator's `as_of`) |
| `PUT /cases/{id}/packet` | the orchestrator delivers or revises a review packet (`schemas/review_packet.schema.json`) |
| `GET /cases[?status=]` | the queue, as summaries |
| `GET /cases/{id}` | packet, integrity check, review, submission |
| `POST /cases/{id}/review` | `approve`, `return`, `request_info` or `escalate`, with `reviewer`, `comment`, the packet `revision` the decision is about (required) and, for approve only, an edited `letter_text` |
| `GET /cases/{id}/approval` | the nurse's approval of the current packet (`approved_by`, `approved_at`, `letter_sha256`); 409 when there is none. The Submission MCP server checks every request against it |
| `POST /cases/{id}/submit` | send an approved case to the payer |
| `POST /cases/{id}/submission/refresh` | poll the payer while the request is pended |
| `GET /cases/{id}/audit` | the case's audit trail |

## Rules (`review.py`)
- **The span check runs again here.** On delivery, and again on approval, every fact's quote must be
  exactly `document.text[char_start:char_end]` (`agent/verification/deterministic/spans.verify_span`)
  and every `[F#]` tag in the letter must name a verified fact. A packet that fails is `blocked`: it
  cannot be approved, only replaced by a revised packet. An unverified fact the letter does not cite
  is a warning.
- **Structured evidence.** A resource fact (`source: {kind: "resource", resource_id, path}`: a lab,
  a vital, an order recorded only in FHIR) has no character span. Its quote is written by the
  extractor's code from its value, so here it must equal `agent/extraction/structured.render` of
  that value (`record_mismatch` otherwise). The API does not see the FHIR record itself.
- **One fact per tag.** `[F2]`, and `[F2][F3]` for two. Any other bracket that names a fact
  (`[F2, F3]`, `[ F2 ]`, `[f2]`, an unclosed `[F2`) is a malformed citation and blocks the letter:
  read loosely, part of `[F1, F999]` would go unchecked. The UI reads tags by the same rule; both
  are tested against `tests/fixtures/citation_tags.json`.
- **A decision is about one revision.** Each delivered packet raises the case's `revision`, and a
  review must name the revision the nurse saw. If the agent delivered a new packet in the meantime
  the review is refused (409 `stale_revision`) and she reloads: a letter nobody read is never
  approved.
- **A malformed packet is a 422 with the reason, never a crash.** Field types, `case_id`
  (`mri-NNNN`), offsets (`0 <= char_start < char_end <= len(text)`), each document's `text_sha256`
  (it must hash the text delivered) and the `evidence_coverage` records are checked on delivery.
  A coverage record with status `incomplete` (notes the extractor did not read) becomes a warning
  on the case: absence of that evidence is not established.
- **Every decision names a person and, except a plain approval, gives a reason.** Approving a packet
  the agent did not recommend for approval needs a comment: the agent's `DENIED` is a recommendation
  ("criteria not met, route to a physician reviewer"), not a determination.
- **An edit that leaves a claim uncited needs a reason.** A line of the nurse's edited letter that
  cites no fact and is not a line of the drafted letter (`review.uncited_edits`) has had no
  verifier look at it, so approving needs a comment saying why. The UI applies the same rule
  (`ui/lib/letter.ts` `uncitedEdits`).
- **An approval covers one exact letter.** The approval stores the SHA-256 of the letter as approved
  (edited or not). The Submission service looks that record up itself and refuses a request whose
  approval block is not that record or whose letter is another one, so no caller can approve its
  own request.
- **The audit trail holds no clinical text**: ids, actors, hashes, statuses.

Status: `received` -> `in_review` | `blocked` -> `approved` | `returned` | `needs_info` |
`escalated` -> `payer_pended` | `payer_approved` | `payer_denied` | `payer_error`. A `returned`,
`blocked` or `needs_info` case takes a revised packet (back to `in_review` | `blocked`).

## Demo cases
`scripts/load_demo_cases.py` builds a packet for each **dev** case from its committed notes (the
documents), their gold evidence maps (the facts) and the spec's computed labels (standing in for the
agent's recommendation), and PUTs them to the API. They are marked `produced_by: demo_fixture`, are
not agent output and must not be used to evaluate anything. Test-split cases are refused. The API
itself never reads a spec (a test checks).

## Not done yet
Authentication and roles (`reviewer` is whatever the client sends); Postgres storage (`store.py`
keeps cases in memory behind four methods); starting the orchestrator from `/intake`; de-identified
logging beyond the audit rule above. See `docs/design/api-ui-submission.md`.

Tests: `tests/test_nurse_api.py`.
