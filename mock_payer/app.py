"""Mock payer HTTP service (FastAPI), Da Vinci PAS shape. The rules are in mock_payer/pas.py.

    POST /Claim/$submit        PAS request Bundle -> PAS response Bundle (ClaimResponse first)
    GET  /ClaimResponse/{id}   the current ClaimResponse; reading a pended one counts as a poll
    GET  /health

Run it locally (port 8090, so it does not collide with HAPI on 8080):

    uvicorn mock_payer.app:app --port 8090

MOCK_PAYER_PEND_READS (default 1) is how many status reads a pended request needs before it is
certified. The X-Mock-Payer-Outcome request header (approved | denied | pended | error) forces an
outcome on $submit; it exists for tests and demos only.
"""

from __future__ import annotations

import os

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from mock_payer.pas import InvalidRequest, MockPayer, operation_outcome

FHIR_JSON = "application/fhir+json"


def create_app(payer: MockPayer | None = None) -> FastAPI:
    payer = payer or MockPayer(pend_reads=int(os.environ.get("MOCK_PAYER_PEND_READS", "1")))
    app = FastAPI(title="PA Agent mock payer", version="0.1.0")
    app.state.payer = payer

    def fhir(body: dict, status: int = 200) -> JSONResponse:
        return JSONResponse(body, status_code=status, media_type=FHIR_JSON)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "mock-payer"}

    @app.post("/Claim/$submit")
    async def submit(request: Request,
                     x_mock_payer_outcome: str | None = Header(default=None)) -> JSONResponse:
        try:
            bundle = await request.json()
        except ValueError:
            return fhir(operation_outcome(["the body is not JSON"]), 400)
        try:
            return fhir(payer.submit(bundle, forced=x_mock_payer_outcome))
        except InvalidRequest as exc:
            return fhir(operation_outcome(exc.problems), 400)

    @app.get("/ClaimResponse/{claim_response_id}")
    def claim_response(claim_response_id: str) -> JSONResponse:
        found = payer.read(claim_response_id)
        if found is None:
            return fhir(operation_outcome([f"no ClaimResponse {claim_response_id}"], "not-found"), 404)
        return fhir(found)

    return app


app = create_app()
