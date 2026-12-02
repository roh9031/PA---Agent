# agent/extraction

Evidence extractor: one case's chart in, span-verified facts and coverage records out
(`schemas/extraction_result.schema.json`). Design and decisions: `docs/design/extractor.md`.

- `chart.py`: reads a FHIR bundle (stand-in for P2's EHR MCP), strips `urn:pa-agent:*` tags and
  identifiers, decodes notes; the model only sees opaque note ids (N1, N2, ... in date order).
- `structured.py`: deterministic facts from FHIR resources (labs, vitals, pain scores, encounters,
  PT/chiro visits, procedures, conditions, medications, imaging reports, the MRI order), each quoting
  a canonical rendering that `verify_resource_fact` re-renders.
- `notes.py`: one LLM call per note inside the 365-day window; the model returns quotes, code finds
  them and `agent/verification/deterministic/spans.py` checks them; non-verbatim quotes are rejected.
- `extract.py`: both paths, fact ids, coverage records (`found` / `not_found` per required kind).

```bash
python -m agent.extraction.extract data/synthea/built/mri-0001.json --out result.json
python -m eval.extraction.run mri-0001 --dry-run          # oracle model, no API calls
python -m eval.extraction.run mri-0001 --max-calls 12     # real calls, cached in eval/runs/cache
```

Never reads `data/scenarios/` or `data/notes/` (the answer key); `tests/test_extraction.py` checks it.

_Status: v0.1 built; evaluated on dev cases only._
