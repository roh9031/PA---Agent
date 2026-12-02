# agent/deid

De-identification gateway in front of every LLM call (`docs/compliance.md`: "de-ID before LLM").
The model only ever sees placeholders for the patient's identifiers; its replies come back with
the originals restored, so quotes still match the real note exactly.

```python
from agent.deid.gateway import Deidentifier, with_deid

deid = Deidentifier.from_chart(patient_resource, coverage=[coverage_resource])
client = with_deid(LLMClient.for_step("extractor", temperature=0), deid)
# ... use `client` as before; every call goes through the gateway
deid.summary()   # {"DOB": 1, "PATIENT_NAME": 3, ...}: counts only, never values
```

**Removed** (each distinct value -> its own placeholder, e.g. `[PATIENT_NAME_1]`, `[DOB_1]`):

| From the chart (this patient's own values) | By pattern (any chart) |
|---|---|
| every name and name part, matched as written (Synthea's "Alan10" also as "Alan", unless that is an ordinary word or month: "May45" yes, "May" no) | SSN-shaped `123-45-6789` |
| birth date, in the formats notes use (`10/12/1940`, `1940-10-12`, `October 12, 1940`, ...) | phone numbers, email addresses |
| identifier values: MRN, SSN, driver's license, passport | `MRN <value with a digit>` |
| phone, email, street address, city, ZIP; coverage member id | ages over 89 (HIPAA's 90+) |

**Kept on purpose** (a team decision; record an ADR if it changes):
- **clinical dates** (visits, onset, imaging): the policy's windows and the verifier's date checks
  need them, so this is closer to a limited data set than to HIPAA Safe Harbor;
- **clinicians' names and credentials**: not the patient's identifiers, and the orderer gate
  (M.D./D.O.) needs them;
- ages up to 89.

**How quotes survive.** The model quotes the placeholder text ("[PATIENT_NAME_2] reports pain
7/10"); `DeidProvider` puts the original back in every string of the reply ("Alan reports pain
7/10"), which is the exact text of the note, so `verify_span` passes. Placeholders are unique per
original string, so the round trip is exact.

**Trade-off:** a first name that is also an ordinary word or month ("Joy", "May", "White") is not
removed when written without its Synthea digits, so "May 12" and "white blood cell" stay intact; the
digit form ("Joy12") always is. A city is matched only capitalized.

**Not yet:** free-text names that are not in the chart (a relative or employer named in a note).
Presidio (named-entity recognition) can add them; it is a large dependency, so it needs the team's
agreement first. The 72 committed notes contain no such names, and the pattern rules change none of
them (checked: 0 of 72).

**Where to switch it on** (each owner's call, one line each):
- extractor (P5): in `extract_chart`, `with_deid(client, Deidentifier.from_chart(patient,
  coverage))` with the chart's Patient and Coverage resources;
- drafter and verifier LLM (P6): the same, for the drafter's and the reviewer's clients.

Tests: `tests/test_deid.py` (a Synthea-shaped patient; identifiers out, clinical text kept, exact
round trip, the extractor path's span check through the gateway, counts-only summary).
