# agent/criteria

Criteria evaluator (the policy engine). Deterministic code only: the same facts and policy always give
the same result. Every rule it follows is in `docs/design/policy-semantics.md`.

```python
from agent.criteria.engine import evaluate
from mcp_servers.payer_policy.integrity import load_policy

policy = load_policy("policies/mri_lumbar/chp_mri_lumbar_outpatient_com.json")
result = evaluate(policy, facts, request_date="2026-03-02",
                  chart={"Patient.birthDate": "1980-06-01"},
                  request_order="ServiceRequest/123")   # the order under review, if several
result["decision"], result["denial_reason"], result["criteria"], result["flags"]
result["nodes"]["C1.duration"]  # {evidence, result, reason, facts, deciding_facts, values, excluded}
```

`facts` is the extractor's output (`schemas/fact.schema.json`); `request_date` is the date the request
is evaluated (not the order's date); `parameters` overrides a policy parameter (e.g.
`{"require_discharge_summary": False}`). The result has the decision and denial reason, every gate,
criterion and named node with its result (`nodes[id]["facts"]` lists the fact ids a leaf used), and
the conflict flags with their details (`conflicts`), and the facts set aside (`ignored_facts`:
malformed, or dated after the request date). Each leaf says why it came out as it did and which
facts decided it, for the drafter's citations.

| File | |
|---|---|
| `match.py` | sorts facts into evidence types (semantics section 3): fact type and source, present / subject / temporality, whole-word term lists (a `terms_none` word vetoes its own clause), classify, where |
| `derive.py` | derived evidence (section 5): treatment span, visit count per source, percent change |
| `engine.py` | everything else: dates, exclusions, onset resolution, early denials, leaf tests and `select`, conflicts, the gate-then-criteria decision |

Tests: `tests/test_policy_engine.py` (each rule on hand-made charts), `tests/test_policy_terms.py`
(the MRI policy's word lists against real phrasing).

_Status: engine done for the MRI lumbar policy. On the 16 dev cases, fed the facts a correct extractor
would emit (`tests/test_engine_oracle.py`, on local fixtures built with
`scripts/build_engine_oracle.py`), it matches the answer key on every decision, gate,
criterion, C1 part and flag. Not yet run on the extractor's real output (branch `extractor`)._
