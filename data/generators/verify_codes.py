"""Re-verify every code in config/verified_codes.json against its online source.

RxNorm codes are checked with NLM RxNav (exact-name lookup must return exactly this rxcui, which must be
an Active SCD with this name). Every other code is checked with the HL7 tx.fhir.org CodeSystem/$lookup
operation, or the terminology.hl7.org CodeSystem JSON for HL7 code systems. Needs network access, so it
is a manual check, not part of CI.

Usage:
    python -m data.generators.verify_codes
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TABLE = Path(__file__).resolve().parent / "config" / "verified_codes.json"
RXNAV = "https://rxnav.nlm.nih.gov/REST"
TX = "https://tx.fhir.org/r4/CodeSystem/$lookup"
THO = "https://terminology.hl7.org/CodeSystem-{}.json"
TX_SYSTEMS = ("snomed", "loinc", "icd10cm", "cpt", "us-core-docref-category", "dicom-dcm")
HL7_SYSTEMS = ("v2-0360", "v3-ActCode", "subscriber-relationship", "coverage-class",
               "observation-category", "condition-category", "condition-clinical",
               "condition-ver-status", "v2-0074", "v3-ObservationInterpretation")


def _get(url: str, accept: str = "application/json"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "pa-agent-verify"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def check_rxnorm(entry: dict) -> str | None:
    q = urllib.parse.urlencode({"name": entry["display"], "search": 0})
    ids = _get(f"{RXNAV}/rxcui.json?{q}").get("idGroup", {}).get("rxnormId", [])
    if entry["code"] not in ids:  # a name can match several rxcuis; the properties check decides
        return f"name lookup returned {ids}"
    props = _get(f"{RXNAV}/rxcui/{entry['code']}/properties.json")["properties"]
    status = _get(f"{RXNAV}/rxcui/{entry['code']}/historystatus.json")[
        "rxcuiStatusHistory"]["metaData"]["status"]
    if (props["name"], props["tty"], status) != (entry["display"], entry["tty"], "Active"):
        return f"got {props['name']!r} {props['tty']} {status}"
    return None


def check_tx(system: str, entry: dict) -> str | None:
    q = urllib.parse.urlencode({"system": system, "code": entry["code"]})
    try:
        params = _get(f"{TX}?{q}", "application/fhir+json")["parameter"]
    except urllib.error.HTTPError as e:
        return f"lookup failed: HTTP {e.code}"
    display = next((p.get("valueString") for p in params if p["name"] == "display"), None)
    return None if display == entry["display"] else f"official display is {display!r}"


def hl7_codes(name: str) -> dict[str, str]:
    found: dict[str, str] = {}

    def walk(concepts):
        for c in concepts:
            found[c["code"]] = c.get("display")
            walk(c.get("concept", []))

    walk(_get(THO.format(name)).get("concept", []))
    return found


def check_icd_billable(table: dict, release: str = "fy2026") -> list[str]:
    """Each ICD-10-CM entry's `billable` flag against the CMS order file (scripts/load_icd10cm.py)."""
    from scripts import load_icd10cm as icd

    path = icd.RAW_DIR / icd.RELEASES[release].rsplit("/", 1)[1]
    if not path.exists():
        print(f"skipped ICD-10-CM billable check: {path} not downloaded "
              "(python scripts/load_icd10cm.py --parse-only)")
        return []
    rows = {r["code_dotted"]: r for r in icd.parse_order_file(icd.order_text(path.read_bytes())[1])}
    problems = []
    for key, entry in table["icd10cm"].items():
        row = rows.get(entry["code"])
        if row is None:
            problems.append(f"icd10cm {key} ({entry['code']}): not in the CMS {release} order file")
        elif row["billable"] != entry["billable"]:
            problems.append(f"icd10cm {key} ({entry['code']}): CMS says billable={row['billable']}")
    return problems


def main() -> int:
    table = json.loads(TABLE.read_text(encoding="utf-8"))
    problems = []
    for key, entry in table["rxnorm"].items():
        if err := check_rxnorm(entry):
            problems.append(f"rxnorm {key} ({entry['code']}): {err}")
    for name in TX_SYSTEMS:
        for key, entry in table[name].items():
            if err := check_tx(table["systems"][name], entry):
                problems.append(f"{name} {key} ({entry['code']}): {err}")
    for name in HL7_SYSTEMS:
        official = hl7_codes(name)
        for key, entry in table[name].items():
            if official.get(entry["code"]) != entry["display"]:
                problems.append(f"{name} {key}: official display is "
                                f"{official.get(entry['code'], 'NOT FOUND')!r}")
    problems += check_icd_billable(table)
    for p in problems:
        print("MISMATCH", p)
    total = sum(len(table[n]) for n in ("rxnorm", *TX_SYSTEMS, *HL7_SYSTEMS))
    print(f"{total - len(problems)}/{total} codes verified")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
