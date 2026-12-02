"""The only reader of the answer key for extraction evaluation (docs/design/extractor.md, s7).

Everything here refuses a case that is not in the dev split: test-split specs are opened only to
read `split`, and test-split notes and evidence maps are never opened. Nothing returned here may be
passed to the extractor.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "data" / "scenarios"
NOTES = ROOT / "data" / "notes"
BUILT = ROOT / "data" / "synthea" / "built"


class NotDevError(ValueError):
    """A test-split (or unknown) case was asked for."""


def split_of(case: str, scenarios: Path = SCENARIOS) -> str:
    path = scenarios / f"{case}.json"
    if not path.exists():
        raise NotDevError(f"{case}: no spec")
    return json.loads(path.read_text(encoding="utf-8")).get("split", "")


def require_dev(case: str, scenarios: Path = SCENARIOS) -> None:
    if split_of(case, scenarios) != "dev":
        raise NotDevError(f"{case} is not a dev case: extraction is evaluated on dev cases only")


def dev_cases(scenarios: Path = SCENARIOS, notes: Path = NOTES) -> list[str]:
    """Dev cases that have committed notes (the gold evidence maps)."""
    return [p.name for p in sorted(notes.glob("mri-*")) if p.is_dir()
            and split_of(p.name, scenarios) == "dev"]


def _spec(case: str, scenarios: Path) -> dict:
    require_dev(case, scenarios)
    return json.loads((scenarios / f"{case}.json").read_text(encoding="utf-8"))


def gold_notes(case: str, scenarios: Path = SCENARIOS, notes: Path = NOTES) -> list[dict]:
    """Per injected note: its DocumentReference id, the briefed fact ids and the gold quotes."""
    require_dev(case, scenarios)
    out = []
    for p in sorted((notes / case).glob("note-*.evidence.json")):
        m = json.loads(p.read_text(encoding="utf-8"))
        doc = "DocumentReference/" + m["slot"]["docref"].rsplit(":", 1)[-1]
        out.append({"doc_id": doc, "slot": m["slot"]["slot_id"],
                    "briefed": [f["id"] for f in m["facts"]],
                    "gold": [{"doc_id": doc, "kind": e["fact"], "quote": e["quote"],
                              "start": e["start"], "end": e["end"]} for e in m["evidence"]]})
    return out


def fhir_findings(case: str, scenarios: Path = SCENARIOS) -> list[dict]:
    """The spec's findings documented in FHIR, with their date: the gold for FHIR-only evidence."""
    spec = _spec(case, scenarios)
    request = date.fromisoformat(spec["mri_request_date"])
    return [{"finding": f["finding"], "detail": f.get("detail"),
             "date": (request - timedelta(days=f["days_before_request"])).isoformat(),
             "fhir_only": f.get("documented_in") == ["fhir"]}
            for f in spec["findings"] if "fhir" in f.get("documented_in", [])]


def bundle(case: str, scenarios: Path = SCENARIOS, built: Path = BUILT) -> dict:
    require_dev(case, scenarios)
    return json.loads((built / f"{case}.json").read_text(encoding="utf-8"))
