# PA Agent: Autonomous Prior Authorization Agent

An AI agent that gathers chart evidence, checks it against structured payer criteria, drafts a fully cited
prior-authorization packet, verifies it with deterministic code plus a second LLM, and routes it to a nurse
for approval before submission to a **mock** payer. Built for NU Launch Labs.

> **Synthetic data only. No real PHI. Administrative decision support, not clinical decision-making.**

## Core principle
The LLM never invents facts. It extracts quotes with character offsets; code verifies every quote, date,
lab value and drug before anything reaches a nurse.

## Scope
- **Use case A:** MRI lumbar spine (built end to end first)
- **Use case B:** step-therapy drug (policy and data from week 3; joins after the week-9 gate)
- Out of scope: real PHI, real EHR/payer integrations, autonomous submission, appeals, full CPT redistribution

See [docs/scope.md](docs/scope.md), [docs/architecture.md](docs/architecture.md), [docs/timeline.md](docs/timeline.md).

## Quick start
```bash
cp .env.example .env
make up          # postgres, hapi-fhir (http://localhost:8080/fhir), minio
make schemas     # validate JSON schemas
make test
```

## Team and ownership
| Workstream | Owner | Backup |
|---|---|---|
| EHR / data | TBD | TBD |
| Policy / coding | TBD | TBD |
| LLM pipeline | TBD | TBD |
| Orchestration / UI / eval | TBD | TBD |

## Repo map
`schemas/` contracts · `mcp_servers/` four MCP servers · `agent/` pipeline · `policies/` reviewed criteria ·
`data/` synthetic data + gold set · `mock_payer/` · `api/` · `ui/` · `eval/` · `infra/` · `docs/`
