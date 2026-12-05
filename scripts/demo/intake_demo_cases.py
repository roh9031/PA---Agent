"""Register demo cases with a running nurse API (POST /intake), so the orchestrator worker picks
them up and delivers their packets to the nurse queue.

Usage (from the repo root):
    python scripts/demo/intake_demo_cases.py [mri-0001 mri-0003 ...] [--api http://localhost:8000]

Default cases: the four demo cases, mri-0001, mri-0003, mri-0005 and mri-0107. Dev cases only:
held-out (test) cases are never shown in a demo. The patient and order ids come from the built
bundle (data/synthea/built/<case>.json); the submission date (the worker's as_of) is the spec's
mri_request_date. A case that is already registered answers 409 and is left as it is.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from eval.extraction.cases import require_dev

DEMO_CASES = ["mri-0001", "mri-0003", "mri-0005", "mri-0107"]


def intake_body(case_id: str, root: Path = ROOT) -> dict:
    bundle = json.loads((root / f"data/synthea/built/{case_id}.json").read_text(encoding="utf-8"))
    resources = [e["resource"] for e in bundle["entry"]]
    patient = next(r["id"] for r in resources if r["resourceType"] == "Patient")
    order = next(r["id"] for r in resources if r["resourceType"] == "ServiceRequest"
                 and case_id in json.dumps(r.get("meta", {})))
    spec = json.loads((root / f"data/scenarios/{case_id}.json").read_text(encoding="utf-8"))
    return {"case_id": case_id, "patient_id": f"Patient/{patient}",
            "service_request_id": f"ServiceRequest/{order}", "requested_by": "Demo intake",
            "submission_date": spec["mri_request_date"]}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("cases", nargs="*", default=DEMO_CASES)
    p.add_argument("--api", default="http://localhost:8000")
    args = p.parse_args(argv)
    for case_id in args.cases:
        require_dev(case_id)  # raises for a test-split case: held-out cases are never shown
    for case_id in args.cases:
        req = urllib.request.Request(f"{args.api.rstrip('/')}/intake", method="POST",
                                     data=json.dumps(intake_body(case_id)).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                print(f"{case_id}: registered ({json.loads(r.read())['status']})")
        except urllib.error.HTTPError as e:
            print(f"{case_id}: HTTP {e.code} {json.loads(e.read()).get('error')}")
        except urllib.error.URLError as e:
            print(f"cannot reach {args.api}: {e.reason}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
