import json
import pathlib


def test_schema_files_are_valid_json():
    for p in pathlib.Path("schemas").glob("*.json"):
        json.loads(p.read_text(encoding="utf-8"))
