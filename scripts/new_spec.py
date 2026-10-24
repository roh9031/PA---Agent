"""Start a new scenario spec from an existing one (the pack's starting spec).

Copies data/scenarios/<SOURCE>.json to data/scenarios/<NEW_ID>.json and resets everything a new spec
must not inherit: the base-patient assignment (patient_file, age_at_request, mri_request_date), the
computed `expected`, the tags and the description. The new spec defaults to the test split; pass
--dev for one of your ~20% dev specs. Edit the story, then follow docs/spec-writing-guide.md.

Usage:
    python scripts/new_spec.py mri-0001 mri-1001 [--dev]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SCENARIOS = Path(__file__).resolve().parent.parent / "data" / "scenarios"


def new_spec(source: dict, case_id: str, split: str) -> dict:
    spec = {k: v for k, v in source.items() if k != "expected"}
    spec |= {"case_id": case_id, "split": split, "seed": int(case_id.split("-")[1]),
             "description": "TODO: one sentence saying exactly what this spec tests.",
             "mri_request_date": None, "tags": []}
    spec["base_patient"] = spec["base_patient"] | {"patient_file": None, "age_at_request": None}
    return spec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("source", help="case ID to copy, e.g. mri-0001")
    ap.add_argument("new_id", help="new case ID from your range, e.g. mri-1001")
    ap.add_argument("--dev", action="store_true", help="put the spec in the dev split")
    ap.add_argument("--scenarios", type=Path, default=SCENARIOS)
    args = ap.parse_args(argv)
    if not re.fullmatch(r"mri-\d{4}", args.new_id):
        sys.exit(f"{args.new_id!r} is not a case ID like mri-1001")
    src, dst = args.scenarios / f"{args.source}.json", args.scenarios / f"{args.new_id}.json"
    if dst.exists():
        sys.exit(f"{dst.name} already exists; pick the next ID in your range")
    spec = new_spec(json.loads(src.read_text(encoding="utf-8")), args.new_id,
                    "dev" if args.dev else "test")
    dst.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"created {dst} from {src.name}: now edit the story, description and tags")
    return 0


if __name__ == "__main__":
    sys.exit(main())
