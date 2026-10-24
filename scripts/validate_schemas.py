"""Validate each schema and its example. Run in CI: python scripts/validate_schemas.py"""
import json
import pathlib
import sys

from jsonschema import Draft202012Validator

root = pathlib.Path(__file__).resolve().parent.parent / "schemas"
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
sys.exit(1 if failed else 0)
