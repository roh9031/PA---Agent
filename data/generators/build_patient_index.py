"""Index the Synthea pool, one bundle at a time, so selection never loads the 24 GB pool into memory.

Outputs (data/synthea/index/):
- patients.jsonl: one row per patient bundle (demographics, size, resource counts, date range,
  deduplicated conditions / medications / procedures, and which Synthea run it came from).
- support_bundles.jsonl: one row per hospitalInformation* / practitionerInformation* bundle. These are
  batch bundles that must be loaded into HAPI before any patient bundle, because patient resources use
  conditional references (Practitioner?identifier=..., Organization?identifier=..., Location?identifier=...).

Usage:
    python -m data.generators.build_patient_index [--fhir-dir DIR] [--out-dir DIR] [--workers N]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FHIR_DIR = ROOT / "data" / "synthea" / "raw_synthea" / "fhir"
OUT_DIR = ROOT / "data" / "synthea" / "index"
REFERENCE_DATE = date(2026, 10, 22)  # Synthea referenceTime/endTime for both runs (run metadata)
SUPPORT_PREFIXES = ("hospitalInformation", "practitionerInformation")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
# Date-valued keys that are not clinical events in the patient's timeline.
NON_EVENT_DATE_KEYS = {"birthDate", "deceasedDateTime", "expirationDate", "manufactureDate"}
# Administrative resources carry dates past the clinical timeline: EOB billablePeriod.end runs a year
# after the encounter, and Provenance.recorded is the generation date. They are excluded from
# max_clinical_date, which is what mri_request_date must not precede.
ADMIN_TYPES = {"Claim", "ExplanationOfBenefit", "Provenance"}
NPI_REF = "Practitioner?identifier=http://hl7.org/fhir/sid/us-npi|"


def _coding(concept: dict | None) -> dict:
    """First coding of a CodeableConcept as {system, code, display}."""
    c = ((concept or {}).get("coding") or [{}])[0]
    return {"system": c.get("system"), "code": c.get("code"),
            "display": c.get("display") or (concept or {}).get("text")}


def _name_key(display: str) -> str:
    """Normalize a practitioner name for comparison ("Dr. Ted955 Reilly981" -> "ted955 reilly981")."""
    return " ".join(w for w in display.lower().split() if w != "dr.")


def _walk_dates(node, key: str | None, found: list[str], npis: dict[str, str]) -> None:
    """Collect event dates, and NPI -> practitioner display name from conditional references."""
    if isinstance(node, dict):
        ref = node.get("reference")
        if isinstance(ref, str) and ref.startswith(NPI_REF):
            npi = ref[len(NPI_REF):]
            if node.get("display") or npi not in npis:  # EOB references carry no display
                npis[npi] = _name_key(node.get("display", ""))
        for k, v in node.items():
            _walk_dates(v, k, found, npis)
    elif isinstance(node, list):
        for v in node:
            _walk_dates(v, key, found, npis)
    elif isinstance(node, str) and key not in NON_EVENT_DATE_KEYS and DATE_RE.match(node):
        found.append(node[:10])


def age_on(birth: str, on: date) -> int:
    b = date.fromisoformat(birth)
    return on.year - b.year - ((on.month, on.day) < (b.month, b.day))


def index_patient(path: Path) -> dict:
    bundle = json.loads(path.read_text(encoding="utf-8"))
    entries = bundle.get("entry", [])
    by_type = Counter(e["resource"]["resourceType"] for e in entries)
    meds_by_url = {e["fullUrl"]: e["resource"] for e in entries
                   if e["resource"]["resourceType"] == "Medication"}

    patient = next(e["resource"] for e in entries if e["resource"]["resourceType"] == "Patient")
    conditions: dict[str, dict] = {}
    medications: dict[str, dict] = {}
    procedures: dict[str, dict] = {}
    enc_starts, enc_ends = [], []
    max_date, max_type, max_clinical, max_clinical_type = "", None, "", None
    npis: dict[str, str] = {}

    for e in entries:
        r = e["resource"]
        rt = r["resourceType"]
        dates: list[str] = []
        _walk_dates(r, None, dates, npis)
        if dates and max(dates) > max_date:
            max_date, max_type = max(dates), rt
        if dates and rt not in ADMIN_TYPES and max(dates) > max_clinical:
            max_clinical, max_clinical_type = max(dates), rt

        if rt == "Encounter":
            p = r.get("period", {})
            if p.get("start"):
                enc_starts.append(p["start"][:10])
            if p.get("end") or p.get("start"):
                enc_ends.append((p.get("end") or p["start"])[:10])
        elif rt == "Condition":
            c = _coding(r.get("code"))
            status = _coding(r.get("clinicalStatus"))["code"]
            onset = (r.get("onsetDateTime") or r.get("recordedDate") or "")[:10] or None
            abate = (r.get("abatementDateTime") or "")[:10] or None
            row = conditions.setdefault(c["code"], {**c, "active": False, "first_onset": onset,
                                                    "last_abatement": None, "count": 0})
            row["count"] += 1
            row["active"] |= status == "active" and abate is None
            if onset and (row["first_onset"] is None or onset < row["first_onset"]):
                row["first_onset"] = onset
            if abate and (row["last_abatement"] is None or abate > row["last_abatement"]):
                row["last_abatement"] = abate
        elif rt == "MedicationRequest":
            concept = r.get("medicationCodeableConcept")
            if concept is None:
                concept = meds_by_url.get(r.get("medicationReference", {}).get("reference"), {}).get("code")
            c = _coding(concept)
            authored = (r.get("authoredOn") or "")[:10] or None
            row = medications.setdefault(c["code"], {**c, "active": False, "first_authored": authored,
                                                     "last_authored": authored, "count": 0})
            row["count"] += 1
            row["active"] |= r.get("status") == "active"
            if authored:
                row["first_authored"] = min(filter(None, [row["first_authored"], authored]))
                row["last_authored"] = max(filter(None, [row["last_authored"], authored]))
        elif rt == "Procedure":
            c = _coding(r.get("code"))
            when = (r.get("performedDateTime")
                    or r.get("performedPeriod", {}).get("start") or "")[:10] or None
            row = procedures.setdefault(c["code"], {**c, "count": 0, "last_date": when})
            row["count"] += 1
            if when and (row["last_date"] is None or when > row["last_date"]):
                row["last_date"] = when

    birth = patient.get("birthDate")
    deceased = (patient.get("deceasedDateTime") or "")[:10] or None
    return {
        "file": path.name,
        "patient_id": patient["id"],
        "gender": patient.get("gender"),
        "birth_date": birth,
        "deceased_date": deceased,
        "alive": deceased is None,
        "age_at_reference": age_on(birth, REFERENCE_DATE) if birth else None,
        "size_bytes": path.stat().st_size,
        "resource_count": len(entries),
        "resource_counts": dict(sorted(by_type.items())),
        "encounter_count": by_type.get("Encounter", 0),
        "first_encounter": min(enc_starts, default=None),
        "last_encounter": max(enc_ends, default=None),
        # Latest clinical date in any non-administrative base resource; mri_request_date must be >= it.
        "max_clinical_date": max_clinical or None,
        "max_clinical_type": max_clinical_type,
        # Latest date in any resource, including Claim/EOB/Provenance (for transparency only).
        "max_resource_date": max_date or None,
        "max_resource_type": max_type,
        "practitioner_refs": dict(sorted(npis.items())),
        "conditions": sorted(conditions.values(), key=lambda x: (x["display"] or "")),
        "medications": sorted(medications.values(), key=lambda x: (x["display"] or "")),
        "procedures": sorted(procedures.values(), key=lambda x: (x["display"] or "")),
    }


def index_support(path: Path) -> dict:
    bundle = json.loads(path.read_text(encoding="utf-8"))
    entries = bundle.get("entry", [])
    identifiers = sorted({f"{e['resource']['resourceType']}|{i['system']}|{i['value']}"
                          for e in entries for i in e["resource"].get("identifier", [])})
    return {
        "file": path.name,
        "kind": "hospital" if path.name.startswith("hospital") else "practitioner",
        "run_seed": re.sub(r"\D", "", path.stem),
        "bundle_type": bundle.get("type"),
        "size_bytes": path.stat().st_size,
        "resource_count": len(entries),
        "resource_counts": dict(sorted(Counter(e["resource"]["resourceType"] for e in entries).items())),
        "conditional_create": all("ifNoneExist" in e.get("request", {}) for e in entries),
        "identifiers": identifiers,
    }


def _practitioner_names(path: Path) -> dict[str, str]:
    bundle = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for e in bundle["entry"]:
        r = e["resource"]
        if r["resourceType"] == "Practitioner":
            n = (r.get("name") or [{}])[0]
            out[r["identifier"][0]["value"]] = _name_key(
                f"{' '.join(n.get('given', []))} {n.get('family', '')}")
    return out


def consistent_runs(refs: dict[str, str], names_by_run: dict[str, dict[str, str]]) -> list[str]:
    """Runs whose practitioner file has every referenced NPI under the same name the patient shows."""
    return sorted(run for run, names in names_by_run.items()
                  if all(names.get(npi) == name for npi, name in refs.items()))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fhir-dir", type=Path, default=FHIR_DIR)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, help="index only the first N patient bundles (smoke test)")
    args = ap.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(args.fhir_dir.glob("*.json"))
    support = [f for f in files if f.name.startswith(SUPPORT_PREFIXES)]
    patients = [f for f in files if not f.name.startswith(SUPPORT_PREFIXES)][: args.limit]

    # Support bundles first: they define which Synthea run each practitioner NPI belongs to.
    support_rows = [index_support(f) for f in support]
    npi_runs: dict[str, set[str]] = defaultdict(set)
    names_by_run = {}
    for row, f in zip(support_rows, support):
        if row["kind"] == "practitioner":
            names_by_run[row["run_seed"]] = _practitioner_names(f)
            for ident in row["identifiers"]:
                if "us-npi" in ident:
                    npi_runs[ident.rsplit("|", 1)[1]].add(row["run_seed"])
    shared = [n for n, runs in npi_runs.items() if len(runs) > 1]
    same_name = sum(len({names_by_run[s][n] for s in npi_runs[n]}) == 1 for n in shared)
    with open(args.out_dir / "support_bundles.jsonl", "w", encoding="utf-8") as out:
        for row in support_rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"support bundles: {len(support_rows)}; NPIs in both runs: {len(shared)} "
          f"({same_name} with identical names)")

    run_counts: Counter = Counter()
    failures = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool, \
            open(args.out_dir / "patients.jsonl", "w", encoding="utf-8") as out:
        futures = {pool.submit(index_patient, f): f for f in patients}
        for i, fut in enumerate(futures, 1):
            try:
                row = fut.result()
            except Exception as exc:  # noqa: BLE001 - record and keep indexing the rest of the pool
                failures.append(f"{futures[fut].name}: {exc!r}")
                continue
            # Shared NPIs can name different people in each run, so match on NPI + name. A patient
            # consistent with both runs only references practitioners that are identical in both.
            row["consistent_runs"] = consistent_runs(row["practitioner_refs"], names_by_run)
            run_counts["+".join(row["consistent_runs"]) or "none"] += 1
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            if i % 500 == 0:
                print(f"  {i}/{len(patients)}", flush=True)

    print(f"patients indexed: {sum(run_counts.values())}; by run: {dict(run_counts)}")
    for f in failures:
        print(f"FAILED {f}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
