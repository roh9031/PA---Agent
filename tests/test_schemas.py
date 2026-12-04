import json
import pathlib

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

SCHEMAS = pathlib.Path(__file__).resolve().parent.parent / "schemas"
# schemas refer to each other by $id (extraction_result -> fact)
REGISTRY = Registry().with_resources(
    (s["$id"], Resource.from_contents(s))
    for s in (json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.schema.json")))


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
    validator = Draft202012Validator(schema, registry=REGISTRY)
    assert [e.message for e in validator.iter_errors(example)] == []
