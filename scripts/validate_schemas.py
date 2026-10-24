"""Validate each schema, its example, and every scenario spec in data/scenarios/ (schema, file name,
and the findings / chart_data link rule from data/generators/chart_data.py).

Run in CI and before committing a spec: python scripts/validate_schemas.py
"""
import json
import pathlib
import sys

from jsonschema import Draft202012Validator

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from data.generators.chart_data import link_problems

root = pathlib.Path(__file__).resolve().parent.parent / "schemas"
scenarios = root.parent / "data" / "scenarios"
failed = False
for schema_path in sorted(root.glob("*.schema.json")):
    name = schema_path.name.removesuffix(".schema.json")
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    example = json.loads((root / "examples" / f"{name}.example.json").read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema).iter_errors(example))
    for e in errors:
        print(f"FAIL {name}: {e.message}")
        failed = True
    if not errors:
        print(f"ok   {name}")

spec_schema = json.loads((root / "scenario_spec.schema.json").read_text(encoding="utf-8"))
specs = sorted(scenarios.glob("mri-*.json"))
bad = 0
for path in specs:
    spec = json.loads(path.read_text(encoding="utf-8"))
    errors = [e.message for e in Draft202012Validator(spec_schema).iter_errors(spec)]
    if spec.get("case_id") != path.stem:
        errors.append(f"case_id {spec.get('case_id')!r} does not match the file name")
    if not errors:
        errors += [f"link rule: {p}" for p in link_problems(spec)]
    for message in errors:
        print(f"FAIL {path.name}: {message}")
    bad += bool(errors)
print(f"{'ok  ' if not bad else 'FAIL'} {len(specs) - bad}/{len(specs)} scenario specs valid")
sys.exit(1 if failed or bad else 0)
