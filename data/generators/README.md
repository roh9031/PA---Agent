# data/generators

- `ground_truth.py`: computes each scenario spec's `expected` block (gates, C1-C10, decision). It is the answer
  key and must stay independent of the agent's policy engine (see its docstring and ADR 0005).
- Planned: base-patient selector, fhir_builder, note_writer, noise_injector, auto_check.
- `filterpatients.py` is obsolete (wrong path, retired M54.5 code) and will be replaced by the selector.
