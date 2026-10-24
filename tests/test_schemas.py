import json
import pathlib

import pytest
from jsonschema import Draft202012Validator

SCHEMAS = pathlib.Path(__file__).resolve().parent.parent / "schemas"


def test_schema_files_are_valid_json():
    for p in SCHEMAS.glob("*.json"):
        json.loads(p.read_text(encoding="utf-8"))


@pytest.mark.parametrize("schema_path", sorted(SCHEMAS.glob("*.schema.json")), ids=lambda p: p.name)
def test_example_matches_its_schema(schema_path):
    """Same check as scripts/validate_schemas.py, so a stale example also fails plain pytest."""
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    name = schema_path.name.removesuffix(".schema.json")
    example = json.loads((SCHEMAS / "examples" / f"{name}.example.json").read_text(encoding="utf-8"))
    assert [e.message for e in Draft202012Validator(schema).iter_errors(example)] == []
