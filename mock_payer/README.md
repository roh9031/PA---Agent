# mock_payer

A stand-in payer for local development and tests: a FastAPI service in the Da Vinci PAS shape. It is
**not** a policy engine and never reads the criteria, the scenario specs or the answer key.

```bash
pip install -e ".[services]"
uvicorn mock_payer.app:app --port 8090      # 8080 is HAPI
```

| Endpoint | |
|---|---|
| `POST /Claim/$submit` | PAS request Bundle in, PAS response Bundle out (ClaimResponse first) |
| `GET /ClaimResponse/{id}` | the current ClaimResponse; reading a pended one counts as a poll |
| `GET /health` | liveness |

## How it decides (`pas.py`)
The decision for each requested item is its **review action** (X12 306, in
`ClaimResponse.item.adjudication.extension[reviewAction]`): `A1` certified in total, `A3` not
certified, `A4` pended. `ClaimResponse.outcome` only says whether processing finished: `complete`,
`partial` (used for a pended request; PAS does not use `queued`) or `error`.

1. **Not a PAS request** (not a `collection` Bundle, Claim not first, `Claim.use` not
   `preauthorization`, a missing required field, a reference that is not in the bundle): HTTP 400
   with an OperationOutcome.
2. **Administrative error** (`outcome: error`, `ClaimResponse.error`, no items): no requested CPT
   among 72148 / 72149 / 72158, or a diagnosis code that is not billable (the retired **M54.5**).
3. **No supporting document** attached through `Claim.supportingInfo`: not certified (`A3`).
4. **Anything else is pended** (`A4`), then certified in total (`A1`, with `preAuthRef`) once its
   status has been read `MOCK_PAYER_PEND_READS` times (default 1), so a client has to poll.

Submitting the same Claim again (same `fullUrl` and `Bundle.identifier`) returns the stored answer
instead of creating a second request. State is in memory: restarting the service forgets everything.

**Test hook:** the request header `X-Mock-Payer-Outcome: approved | denied | pended | error` forces
an outcome on `$submit` (a forced `pended` stays pended). Tests and demos only.

PAS identifiers (profiles, the reviewAction extensions, the `$submit` operation) were checked against
the published guide, hl7.org/fhir/us/davinci-pas v2.2.1. Not implemented: `Claim/$inquire`,
subscriptions, updates and cancellations, X12 mapping.

Tests: `tests/test_mock_payer.py`.
