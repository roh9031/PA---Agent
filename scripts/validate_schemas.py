"""Validate each schema, its example, every scenario spec in data/scenarios/ (schema, file name,
the findings / chart_data link rule from data/generators/chart_data.py, and the resolved_history
topic rule from data/generators/note_facts.py), and every policy encoding in policies/ (schema and
the cross-reference checks in mcp_servers/payer_policy/integrity.py).

Run in CI and before committing a spec or a policy: python scripts/validate_schemas.py
"""
import json
import pathlib
import sys

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from data.generators.chart_data import link_problems
from data.generators.note_facts import mention_problems
from mcp_servers.payer_policy.integrity import (
    known_decision_refs,
    policy_files,
    policy_problems,
    schema_problems,
)

root = pathlib.Path(__file__).resolve().parent.parent / "schemas"
scenarios = root.parent / "data" / "scenarios"
failed = False
schemas = {p: json.loads(p.read_text(encoding="utf-8")) for p in sorted(root.glob("*.schema.json"))}
# schemas refer to each other by $id (extraction_result -> fact)
registry = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in schemas.values())
for schema_path, schema in schemas.items():
    name = schema_path.name.removesuffix(".schema.json")
    Draft202012Validator.check_schema(schema)
    example = json.loads((root / "examples" / f"{name}.example.json").read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema, registry=registry).iter_errors(example))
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
    # the schema refuses these too; this says why
    if isinstance(spec.get("documentation"), dict):
        errors += mention_problems(spec)
    if spec.get("case_id") != path.stem:
        errors.append(f"case_id {spec.get('case_id')!r} does not match the file name")
    if not errors:
        errors += [f"link rule: {p}" for p in link_problems(spec)]
    for message in errors:
        print(f"FAIL {path.name}: {message}")
    bad += bool(errors)
print(f"{'ok  ' if not bad else 'FAIL'} {len(specs) - bad}/{len(specs)} scenario specs valid")

refs = known_decision_refs()
for path in policy_files():
    policy = json.loads(path.read_text(encoding="utf-8"))
    problems = schema_problems(policy) or policy_problems(policy, refs)
    for message in problems:
        print(f"FAIL {path.relative_to(root.parent)}: {message}")
    if not problems:
        print(f"ok   {path.relative_to(root.parent)} "
              f"(v{policy['version']}, {policy['review']['status']})")
    bad += bool(problems)
sys.exit(1 if failed or bad else 0)
