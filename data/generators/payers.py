"""Payer handling for base Synthea Claims/EOBs, shared by the selector and the FHIR builder.

The injected Capital Health Plan (CHP) coverage runs from coverage_start(mri_request_date) to the request
date. A base patient is usable only if every base Claim/EOB in that window names one private insurer;
the builder then relabels those claims' payer to CHP (tagged payer-relabelled) and changes nothing else.

Synthea names the payer in these fields only:
  Claim: insurance[].coverage.display
  EOB:   insurer.display, insurance[].coverage.display, contained Coverage type.text and payor[].display

Usage:
    python -m data.generators.payers   # (re)build data/synthea/index/payers.jsonl from data/synthea/pool
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "data" / "synthea" / "index" / "payers.jsonl"
POOL_DIR = ROOT / "data" / "synthea" / "pool"
CURATED = ROOT / "data" / "synthea" / "index" / "curated.txt"

CHP = "Capital Health Plan"
# Allowlist: every payer name in the Synthea pool, classified by hand. Unknown names are rejected.
PRIVATE_PAYERS = {"Aetna", "Anthem", "Blue Cross Blue Shield", "Cigna Health", "Humana",
                  "UnitedHealthcare"}
NOT_PRIVATE = {"Medicare", "Medicaid", "Dual Eligible", "NO_INSURANCE"}
CLAIM_TYPES = {"Claim", "ExplanationOfBenefit"}


def coverage_start(request: date) -> date:
    """Start of the injected CHP coverage: January 1 of the year before the request."""
    return date(request.year - 1, 1, 1)


def claim_date(resource: dict) -> str:
    return (resource.get("billablePeriod", {}).get("start") or resource.get("created", ""))[:10]


def _coverages(resource: dict) -> list[dict]:
    return [c for c in resource.get("contained", []) if c.get("resourceType") == "Coverage"]


def claim_payers(resource: dict) -> set[str]:
    """Every payer name a base Claim/EOB shows, from the fields Synthea uses."""
    names = {i.get("coverage", {}).get("display") for i in resource.get("insurance", [])}
    names.add(resource.get("insurer", {}).get("display"))
    for cov in _coverages(resource):
        names.add(cov.get("type", {}).get("text"))
        names.update(p.get("display") for p in cov.get("payor", []))
    return {n for n in names if n}


def relabel(resource: dict, payer: str = CHP) -> None:
    """Set the payer name in exactly the fields claim_payers reads. Nothing else changes."""
    for ins in resource.get("insurance", []):
        if ins.get("coverage", {}).get("display"):
            ins["coverage"]["display"] = payer
    if resource.get("insurer", {}).get("display"):
        resource["insurer"]["display"] = payer
    for cov in _coverages(resource):
        if cov.get("type", {}).get("text"):
            cov["type"]["text"] = payer
        for p in cov.get("payor", []):
            if p.get("display"):
                p["display"] = payer


def timeline(bundle: dict) -> list[tuple[str, str]]:
    """Sorted, de-duplicated (claim date, payer) pairs for a base bundle."""
    pairs = {(claim_date(e["resource"]), p) for e in bundle["entry"]
             if e["resource"]["resourceType"] in CLAIM_TYPES for p in claim_payers(e["resource"])}
    return sorted(pairs)


def window_problem(pairs: list[tuple[str, str]], request: date) -> str | None:
    """Why the CHP window for `request` cannot be relabelled, or None if it can."""
    lo, hi = coverage_start(request).isoformat(), request.isoformat()
    payers = {p for d, p in pairs if lo <= d <= hi}
    if not payers:
        return None
    if len(payers) > 1:
        return f"several payers in the coverage window: {sorted(payers)}"
    (payer,) = payers
    if payer not in PRIVATE_PAYERS:
        kind = "not a private insurer" if payer in NOT_PRIVATE else "unknown payer"
        return f"coverage-window payer {payer!r} is {kind}"
    return None


def build_index(pool_dir: Path = POOL_DIR, curated: Path = CURATED, out: Path = INDEX) -> int:
    lines = [ln for ln in curated.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    files = [r["file"] for r in csv.DictReader(lines, delimiter="\t")]
    with out.open("w", encoding="utf-8") as f:
        for name in files:
            bundle = json.loads((pool_dir / name).read_text(encoding="utf-8"))
            f.write(json.dumps({"file": name, "claims": timeline(bundle)}, ensure_ascii=False) + "\n")
    return len(files)


def load_index(path: Path = INDEX) -> dict[str, list[tuple[str, str]]]:
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing; build it with: python -m data.generators.payers")
    return {r["file"]: [tuple(p) for p in r["claims"]]
            for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}


if __name__ == "__main__":
    print(f"indexed payers for {build_index()} curated patients -> {INDEX}")
    sys.exit(0)
