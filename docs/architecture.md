# Architecture

```
Nurse UI -> Intake API -> Orchestrator (fixed-order state machine; plain Python or LangGraph, --graph)
                              |-- EHR MCP -------> HAPI FHIR (Synthea + generated data)
                              |-- Coding MCP ----> ICD-10/HCPCS/CPT subset + pgvector
                              |-- Policy MCP ----> reviewed policy JSON
                              |-- Submission MCP -> mock payer (Da Vinci PAS shape)
                              '-- De-ID gateway -> LLM pipeline: extract -> evaluate -> draft -> verify
Postgres + pgvector | object store | append-only audit log | Langfuse tracing
```

Principles: LLM is untrusted; code verifies; allow INSUFFICIENT_EVIDENCE; fixed workflow, LLM only inside steps;
Submission MCP requires nurse approval.
