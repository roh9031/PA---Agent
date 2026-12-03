"""Build demo review packets from the dev cases and deliver them to the nurse API.

The agent pipeline (extractor, criteria engine, drafter, verifiers) is not built yet, but the nurse
API and UI need real-looking cases to work against. This script makes them from what the repo
already has for each **dev** case: the committed notes become the source documents, their gold
evidence maps become the facts (quotes with exact offsets), a plain cited letter is assembled from
those quotes, and the spec's computed labels stand in for the agent's recommendation.

Every packet is marked `produced_by.kind = "demo_fixture"`: it is NOT agent output, and nothing
here may be used to evaluate the agent. Test-split cases are refused (their notes stay blind), and
this is the only place on the API side that reads a scenario spec; the API itself never does.

Usage:
    python scripts/load_demo_cases.py                         # every dev case with notes -> the API
    python scripts/load_demo_cases.py mri-0001 mri-0104
    python scripts/load_demo_cases.py --api http://localhost:8000
    python scripts/load_demo_cases.py --out /tmp/packets      # write JSON files, send nothing
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORDERER_CREDENTIALS = {"MD", "DO", "DC", "NP", "PA"}  # who can author an order (not who may: the gate)
SCENARIOS = ROOT / "data" / "scenarios"
NOTES = ROOT / "data" / "notes"
DEFAULT_API = "http://localhost:8000"

CPT_TEXT = {"72148": "MRI lumbar spine without contrast",
            "72149": "MRI lumbar spine with contrast",
            "72158": "MRI lumbar spine without then with contrast"}
# evidence-map fact key prefix -> (fact type from schemas/fact.schema.json, label in the letter)
KINDS = [
    ("onset", "condition_onset", "Symptom onset"),
    ("pain_character", "other", "Pain"),
    ("symptom_course", "other", "Course"),
    ("adl", "other", "Function"),
    ("activity_modification", "other", "Activity"),
    ("pain_score", "other", "Pain score"),
    ("evaluation", "other", "Evaluation"),
    ("medication", "medication", "Medication"),
    ("rehab", "failed_therapy", "Rehabilitation"),
    ("finding", "red_flag", "Finding"),
    ("chart:labs", "lab", "Lab"),
    ("chart:imaging", "imaging", "Imaging"),
    ("chart:vitals", "other", "Vitals"),
    ("chart", "other", "History"),
    ("conflict", "other", "Conflicting documentation"),
    ("mri_order", "other", "Order"),
]
SECTIONS = [("History", ("Symptom onset", "Pain", "Course", "Function", "Activity", "Pain score")),
            ("Evaluation and treatment to date", ("Evaluation", "Medication", "Rehabilitation")),
            ("Findings", ("Finding", "Vitals", "Lab", "Imaging", "History",
                          "Conflicting documentation")),
            ("Order", ("Order",))]


class DemoError(Exception):
    """A case that cannot be turned into a demo packet."""


def kind_of(key: str) -> tuple[str, str]:
    for prefix, ftype, label in KINDS:
        if key == prefix or key.startswith(prefix + ":"):
            return ftype, label
    return "other", "Other"


def dev_cases(scenarios: Path = SCENARIOS, notes: Path = NOTES) -> list[str]:
    """Dev-split cases that have committed notes."""
    out = []
    for path in sorted(scenarios.glob("mri-*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        if spec["split"] == "dev" and (notes / spec["case_id"]).is_dir():
            out.append(spec["case_id"])
    return out


def load_notes(case_dir: Path) -> list[tuple[str, dict]]:
    out = []
    for meta_path in sorted(case_dir.glob("note-*.evidence.json"),
                            key=lambda p: int(p.name.split("-")[1].split(".")[0])):
        text = meta_path.with_name(meta_path.name.replace(".evidence.json", ".txt")).read_text(
            encoding="utf-8")
        out.append((text, json.loads(meta_path.read_text(encoding="utf-8"))))
    return out


def build_packet(case_id: str, scenarios: Path = SCENARIOS, notes: Path = NOTES) -> dict:
    """The demo review packet for one dev case (schemas/review_packet.schema.json)."""
    spec_path = scenarios / f"{case_id}.json"
    if not spec_path.exists():
        raise DemoError(f"{case_id}: no spec in {scenarios}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if spec["split"] != "dev":
        raise DemoError(f"{case_id} is a test-split case: its notes stay blind, no demo packet")
    if "expected" not in spec:
        raise DemoError(f"{case_id} has no labels yet (not assigned)")
    loaded = load_notes(notes / case_id)
    if not loaded:
        raise DemoError(f"{case_id}: no notes in {notes / case_id}")

    documents, facts, by_key = [], [], {}
    order_slot = None
    for i, (text, meta) in enumerate(loaded):
        slot = meta["slot"]
        doc_id = ("DocumentReference/" + slot["docref"].removeprefix("urn:uuid:")
                  if slot.get("docref") else f"DocumentReference/{case_id}-note-{i}")
        author = slot["author"]
        documents.append({"doc_id": doc_id, "title": slot["label"], "date": slot["date"],
                          "author": f"{author['name'].removeprefix('Dr. ')}, {author['credential']}",
                          "text": text,
                          "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        # the ordering visit also has nursing notes: the orderer's own note is the clinician's
        orderers_note = bool(slot.get("order_visit")) and author["credential"] in ORDERER_CREDENTIALS
        if orderers_note:
            order_slot = slot
        statements = {f["id"]: f["text"] for f in meta["facts"]}
        for ev in meta["evidence"]:
            ftype, label = kind_of(ev["fact"])
            fact = {"fact_id": f"F{len(facts) + 1}", "type": ftype,
                    "value": {"kind": ev["fact"], "statement": statements.get(ev["fact"], "")},
                    "source": {"doc_id": doc_id, "char_start": ev["start"], "char_end": ev["end"]},
                    "quote": ev["quote"]}
            facts.append(fact)
            # the letter cites each kind of fact once: from the orderer's note if it states it,
            # otherwise from the most recent note that does
            if orderers_note or not by_key.get(ev["fact"], (None, None, False))[2]:
                by_key[ev["fact"]] = (label, fact, orderers_note)
    if order_slot is None:
        raise DemoError(f"{case_id}: no note is marked as the MRI-ordering visit")

    patient = loaded[0][1]["patient"]
    orderer = order_slot["author"]
    radicular = spec["episode"]["pain_type"] != "axial"
    codes = spec["order"].get("diagnosis_codes") or (["M54.50", "M54.16"] if radicular
                                                     else ["M54.50"])
    description = CPT_TEXT[spec["cpt"]]
    name = orderer["name"].removeprefix("Dr. ")
    lines = ["PRIOR AUTHORIZATION REQUEST: MEDICAL NECESSITY",
             f"Requested service: {description} (CPT {spec['cpt']})",
             f"Member: {patient['age']}-year-old {patient['sex']}, Capital Health Plan",
             f"Ordering provider: {name}, {orderer['credential']} ({orderer['specialty']})",
             f"Diagnosis: {', '.join(codes)}"]
    for title, labels in SECTIONS:
        rows = [(label, fact) for label, fact, _ in by_key.values() if label in labels]
        if rows:
            lines += ["", title]
            lines += [f'- {label}: "{fact["quote"]}" [{fact["fact_id"]}]' for label, fact in rows]

    exp = spec["expected"]
    return {
        "case_id": case_id, "use_case": spec["use_case"],
        "produced_by": {"kind": "demo_fixture",
                        "detail": "built by scripts/load_demo_cases.py from the dev case's notes, "
                                  "gold evidence map and computed labels; not agent output"},
        "patient": {"id": "Patient/" + spec["base_patient"]["patient_file"]
                    .removesuffix(".json").rsplit("_", 1)[-1],
                    "birth_date": patient["birth_date"], "gender": patient["sex"]},
        "coverage": {"id": f"demo:{case_id}:coverage", "payer_name": "Capital Health Plan",
                     "member_id": f"DEMO-{case_id}"},
        "order": {"service_request_id": f"demo:{case_id}:mri-order", "cpt": spec["cpt"],
                  "description": description, "diagnosis_codes": codes,
                  "authored_on": order_slot["date"], "priority": "normal"},
        "orderer": {"id": f"demo:{case_id}:orderer", "name": name,
                    "credential": orderer["credential"], "specialty": orderer["specialty"]},
        "recommendation": {"decision": exp["expected_decision"],
                           "denial_reason": exp["denial_reason"], "gates": exp["gates"],
                           "criteria_results": exp["criteria_results"], "flags": exp["flags"],
                           "rationale": exp["explanation"]},
        "letter": {"text": "\n".join(lines) + "\n"},
        "facts": facts,
        "documents": documents,
        # the extractor has not run on a demo fixture, so there are no coverage records to show
        "evidence_coverage": [],
        "verification": {
            "deterministic": {"passed": True, "checks": [
                {"name": "spans", "passed": True, "detail": "quotes come from the gold evidence map"}]},
            "llm": {"passed": None, "notes": ["demo fixture: the verifier LLM has not run"]}},
    }


def http_put(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="PUT",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def deliver(packets: list[dict], api: str, put: Callable[[str, dict], tuple[int, dict]] = http_put,
            log=print) -> int:
    """PUT each packet to the API; returns how many were refused."""
    failed = 0
    for packet in packets:
        status, body = put(f"{api.rstrip('/')}/cases/{packet['case_id']}/packet", packet)
        if status == 200:
            log(f"ok   {packet['case_id']}: {body['status']}, agent {body['decision']}")
        else:
            failed += 1
            log(f"FAIL {packet['case_id']}: HTTP {status} {body.get('error')} "
                f"{'; '.join(body.get('problems', [])[:3])}")
    return failed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="*", help="case IDs (default: every dev case with notes)")
    ap.add_argument("--api", default=DEFAULT_API, help=f"nurse API base URL (default {DEFAULT_API})")
    ap.add_argument("--out", type=Path, help="write <case>.json files here instead of sending")
    args = ap.parse_args(argv)
    try:
        packets = [build_packet(c) for c in (args.cases or dev_cases())]
    except DemoError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for p in packets:
            (args.out / f"{p['case_id']}.json").write_text(json.dumps(p, indent=2) + "\n",
                                                           encoding="utf-8")
        print(f"wrote {len(packets)} packets to {args.out}")
        return 0
    try:
        failed = deliver(packets, args.api)
    except (urllib.error.URLError, OSError) as exc:
        print(f"ERROR could not reach the API at {args.api}: {exc}", file=sys.stderr)
        return 1
    print(f"{len(packets) - failed}/{len(packets)} demo cases delivered to {args.api}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
