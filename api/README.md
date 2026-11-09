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
| `POST /intake` | register an order for the agent to work on (`received`) |
| `PUT /cases/{id}/packet` | the orchestrator delivers or revises a review packet (`schemas/review_packet.schema.json`) |
| `GET /cases[?status=]` | the queue, as summaries |
| `GET /cases/{id}` | packet, integrity check, review, submission |
| `POST /cases/{id}/review` | `approve`, `return`, `request_info` or `escalate`, with `reviewer`, `comment` and (approve only) an edited `letter_text` |
| `POST /cases/{id}/submit` | send an approved case to the payer |
| `POST /cases/{id}/submission/refresh` | poll the payer while the request is pended |
| `GET /cases/{id}/audit` | the case's audit trail |

## Rules (`review.py`)
- **The span check runs again here.** On delivery, and again on approval, every fact's quote must be
  exactly `document.text[char_start:char_end]` (`agent/verification/deterministic/spans.verify_span`)
  and every `[F#]` tag in the letter must name a verified fact. A packet that fails is `blocked`: it
  cannot be approved, only replaced by a revised packet. An unverified fact the letter does not cite
  is a warning.
- **Every decision names a person and, except a plain approval, gives a reason.** Approving a packet
  the agent did not recommend for approval needs a comment: the agent's `DENIED` is a recommendation
  ("criteria not met, route to a physician reviewer"), not a determination.
- **An approval covers one exact letter.** The approval stores the SHA-256 of the letter as approved
  (edited or not); the Submission service refuses anything else.
- **The audit trail holds no clinical text**: ids, actors, hashes, statuses.

Status: `received` -> `in_review` | `blocked` -> `approved` | `returned` | `needs_info` |
`escalated` -> `payer_pended` | `payer_approved` | `payer_denied` | `payer_error`.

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
