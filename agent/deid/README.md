# agent/deid

De-identification gateway in front of every LLM call (`docs/compliance.md`: "de-ID before LLM").
The model only ever sees placeholders for the patient's identifiers; its replies come back with
the originals restored, so quotes still match the real note exactly.

```python
from agent.deid.gateway import Deidentifier, with_deid

deid = Deidentifier.from_chart(patient_resource, coverage=[coverage_resource])
client = with_deid(LLMClient.for_step("extractor", temperature=0), deid)
# ... use `client` as before; every call goes through the gateway. with_deid returns a NEW client
# and leaves the one passed in unchanged: wrap a shared client once per patient.
deid.summary()   # {"DOB": 1, "PATIENT_NAME": 3, ...}: counts only, never values
```

**Removed** (each distinct value -> its own placeholder, e.g. `[PATIENT_NAME_1]`, `[DOB_1]`):

| From the chart (this patient's own values) | By pattern (any chart) |
|---|---|
| every name and name part: the Synthea digit form ("ALAN10", "alan10") and the full name ("ALAN CLEAN", "Clean, Alan") in any case; a single part as written or in capitals ("Alan", "ALAN"), unless it is an ordinary word or month | SSN-shaped `123-45-6789` |
| an ordinary-word part ("Joy", "Brown", "King") after a title ("Ms. Joy", "MR. BROWN"; not "Dr.", a clinician) or next to another of the patient's name parts or an initial ("Joy Ann", "Joy B.") | phone numbers, email addresses |
| birth date, in the formats notes use (`10/12/1940`, `10-12-40`, `1940/10/12`, `October 12th, 1940`, `12-Oct-1940`, ...) | |
| identifier values: MRN, SSN, driver's license, passport | `MRN <value with a digit>` |
| phone in any format (`6175550142`, `(617) 555-0142`, `+1 617 555 0142`), email, street address with its suffix either way ("Elm Street" / "Elm St."), city, ZIP; coverage member id | ages over 89 (HIPAA's 90+) |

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

**Trade-off:** a name part that is also an ordinary word or month ("Joy", "May", "White") is
not removed when it stands alone without its Synthea digits ("Joy reports pain"), so "May 12",
"brown discharge" and "white blood cell" stay intact. With a title, another name part, an initial
or its digits it always is. A city is matched only capitalized.

**Checked at scale:** a reviewer's run on 40 pool patients and 1015 Synthea notes found no name,
DOB or city leak and an exact round trip. A synthetic stress test of the forms above (300
patients whose name parts are mostly ordinary words, 5400 mentions next to clinical text using the
same words): 0 leaks, 5400/5400 exact round trips, 0 of 5100 clinical phrases changed.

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
