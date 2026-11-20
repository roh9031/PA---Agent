# agent/criteria

Criteria evaluator (the policy engine). Deterministic code for dates/numbers; LLM only for fuzzy matches.
Build it from `docs/design/policy-semantics.md`, which fixes what every policy construct means.

- `match.py`: sorts the extractor's facts into a policy's evidence types (`evidence_types[].match` in
  `schemas/policy.schema.json`; semantics section 3): fact type and source, present / subject /
  temporality, whole-word term lists (a `terms_none` word vetoes its own clause), classify and where
  filters. `tests/test_policy_terms.py` checks the MRI policy's word lists with it.

_Status: fact matching done; derived evidence, leaf tests, rule trees and the decision not started._
