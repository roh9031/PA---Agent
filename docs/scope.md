# Scope

**One sentence:** an agent that takes an order, gathers evidence from a synthetic EHR, checks it against a
structured payer policy, drafts a cited packet, verifies it, and routes it to a nurse before submitting to a mock payer.

## In scope
Four MCP servers (EHR, Coding, Payer Policy, Submission) · extractive facts with span citations · deterministic
verifier + verifier LLM from a different model family · 100% nurse review at launch · nurse UI · synthetic data,
mock payer, de-ID gateway · evaluation harness with gold set and red-team suite.

## Out of scope
Real PHI · real EHR/payer integrations · autonomous submission · appeals automation · more than two use cases ·
full CPT redistribution.

## Definition of done
- 0 fabricated facts in final packets across the gold set
- >=95% catch rate on injected errors
- >=90% criteria agreement with gold labels
- Measured handling-time reduction vs our own baseline (labeled as proxy)
- Recorded demo including one refusal case and one blocked-error case

## Gate
Use case B integrates only if A's pipeline works by week 9.
