"""Load the built cases into a HAPI FHIR server and verify each one by querying it back.

Order: run 1792640124438's hospitalInformation and practitionerInformation bundles (from
data/synthea/pool/) first, because patient bundles point at them with conditional references
(`Practitioner?identifier=...`); then one transaction per built case bundle.

Re-runnable without duplicates: every entry that is a plain POST is sent as `PUT <Type>/<id>` with
the id the bundle already carries (Synthea's uuid, or the builder's deterministic uuid5), so a second
load overwrites instead of creating copies. Conditional creates (`ifNoneExist`: Synthea's
Organizations, Locations and Practitioners, the injected practitioner roster) are kept as they are and
match the existing resource on a re-run.

Refuses a case bundle that still has empty note slots (fhir_builder.empty_note_slots): notes are written
before loading, never after.

Verification per case: every PUT resource is found by id, every conditional create matches exactly one
resource, every injected note's text in HAPI equals the bundle's, and the counts of the case's injected
resources (tag urn:pa-agent:case-id|<case>) equal the bundle's.

Usage:
    python scripts/load_hapi.py                     # every built bundle in data/synthea/built/
    python scripts/load_hapi.py mri-0001 mri-0002
    python scripts/load_hapi.py --verify-only       # query only, load nothing
    python scripts/load_hapi.py --base-url http://localhost:8080/fhir
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from data.generators import fhir_builder as fb

DEFAULT_BASE = os.environ.get("HAPI_BASE_URL", "http://localhost:8080/fhir")
RUN_SEED = "1792640124438"  # the only Synthea run we load (data/synthea/README.md)
SUPPORT_FILES = (f"hospitalInformation{RUN_SEED}.json", f"practitionerInformation{RUN_SEED}.json")
ID_CHUNK = 80  # ids per `_id=` search


class LoadError(Exception):
    """A bundle that must not be loaded, or a server response that is not a success."""


class FhirClient:
    """Minimal JSON FHIR client over urllib (no dependencies)."""

    def __init__(self, base: str, timeout: float = 900):
        self.base, self.timeout = base.rstrip("/"), timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{self.base}/{path.lstrip('/')}", data=data, method=method,
                                     headers={"Accept": "application/fhir+json",
                                              "Content-Type": "application/fhir+json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:600]
            raise LoadError(f"{method} {path.split('?')[0]} -> HTTP {exc.code}: {detail}") from exc

    def post_bundle(self, bundle: dict) -> dict:
        return self._call("POST", "", bundle)

    def get(self, path: str) -> dict:
        return self._call("GET", path)

    def wait_ready(self, seconds: float = 300) -> str:
        """Wait for /metadata; returns the server software name and version."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                sw = self.get("metadata").get("software", {})
                return f"{sw.get('name', 'FHIR server')} {sw.get('version', '?')}"
            except (LoadError, OSError) as exc:
                if time.monotonic() > deadline:
                    raise LoadError(f"{self.base} not ready after {seconds:.0f} s: {exc}") from exc
                time.sleep(5)


# --- preparing bundles (pure) ---------------------------------------------------------------------

def prepare(bundle: dict) -> dict:
    """The bundle with every plain POST turned into an idempotent `PUT <Type>/<id>`."""
    out = dict(bundle)
    out["entry"] = []
    for e in bundle["entry"]:
        r, req = e["resource"], e["request"]
        if req["method"] == "POST" and "ifNoneExist" not in req:
            if not r.get("id"):
                raise LoadError(f"{r['resourceType']} entry {e.get('fullUrl')} has no id; cannot "
                                "make it idempotent")
            req = {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}
        out["entry"].append({**e, "request": req})
    return out


def support_paths(pool: Path) -> list[Path]:
    paths = [pool / f for f in SUPPORT_FILES]
    missing = [p.name for p in paths if not p.exists()]
    if missing:
        raise LoadError(f"support bundles {missing} not in {pool} (unpack the data release first)")
    return paths


def check_loadable(case: str, bundle: dict) -> None:
    empty = fb.empty_note_slots(bundle)
    if empty:
        raise LoadError(f"{case}: {len(empty)} empty note slot(s); write the notes first "
                        f"(python -m data.generators.note_writer {case})")
    if bundle.get("type") != "transaction":
        raise LoadError(f"{case}: expected a transaction bundle, got {bundle.get('type')!r}")


def _failures(response: dict) -> list[str]:
    return [f"{i}: {(e.get('response') or {}).get('status')}"
            for i, e in enumerate(response.get("entry", []))
            if not str((e.get("response") or {}).get("status", "")).startswith(("200", "201"))]


# --- loading ---------------------------------------------------------------------------------------

def load_support(client: FhirClient, pool: Path, log=print) -> None:
    for path in support_paths(pool):
        bundle = prepare(json.loads(path.read_text(encoding="utf-8")))
        t0 = time.monotonic()
        bad = _failures(client.post_bundle(bundle))
        if bad:
            raise LoadError(f"{path.name}: {len(bad)} entries failed, e.g. {bad[:3]}")
        log(f"loaded {path.name}: {len(bundle['entry'])} entries ({time.monotonic() - t0:.0f} s)")


def load_case(client: FhirClient, case: str, bundle: dict) -> float:
    check_loadable(case, bundle)
    t0 = time.monotonic()
    bad = _failures(client.post_bundle(prepare(bundle)))
    if bad:
        raise LoadError(f"{case}: {len(bad)} entries failed, e.g. {bad[:3]}")
    return time.monotonic() - t0


# --- verification ----------------------------------------------------------------------------------

def _count(client: FhirClient, query: str) -> int:
    return client.get(f"{query}{'&' if '?' in query else '?'}_summary=count")["total"]


def verify_support(client: FhirClient, pool: Path) -> list[str]:
    """Problems with the shared bundles in HAPI: each identifier system holds exactly the bundle's
    resources (no duplicates), and every PractitionerRole is there by id."""
    problems = []
    for path in support_paths(pool):
        entries = json.loads(path.read_text(encoding="utf-8"))["entry"]
        systems = Counter((e["resource"]["resourceType"], e["request"]["ifNoneExist"].split("|")[0])
                          for e in entries if "ifNoneExist" in e["request"])
        for (rtype, cond), n in systems.items():
            got = _count(client, f"{rtype}?{cond}|")
            if got != n:
                problems.append(f"{path.name}: {rtype}?{cond}| matches {got}, bundle has {n}")
        roles = [e["resource"]["id"] for e in entries if "ifNoneExist" not in e["request"]]
        for i in range(0, len(roles), ID_CHUNK):
            chunk = roles[i:i + ID_CHUNK]
            res = client.get(f"PractitionerRole?_id={','.join(chunk)}&_elements=id&_count={len(chunk)}")
            if len(res.get("entry", [])) != len(chunk):
                problems.append(f"{path.name}: PractitionerRoles missing in ids {chunk[0]}...")
    return problems


def verify_case(client: FhirClient, case: str, bundle: dict) -> dict:
    """Query HAPI for everything the case bundle should have put there."""
    row = {"case": case, "entries": len(bundle["entry"]), "problems": []}
    put_ids: dict[str, list[str]] = {}
    conditional = []
    for e in bundle["entry"]:
        r, req = e["resource"], e["request"]
        if "ifNoneExist" in req:
            conditional.append((r["resourceType"], req["ifNoneExist"]))
        else:
            put_ids.setdefault(r["resourceType"], []).append(r["id"])

    found = 0
    for rtype, ids in put_ids.items():
        for i in range(0, len(ids), ID_CHUNK):
            chunk = ids[i:i + ID_CHUNK]
            res = client.get(f"{rtype}?_id={','.join(chunk)}&_elements=id&_count={len(chunk)}")
            got = {e["resource"]["id"] for e in res.get("entry", [])}
            found += len(got & set(chunk))
            missing = sorted(set(chunk) - got)
            if missing:
                row["problems"].append(f"{len(missing)} {rtype} missing, e.g. {missing[0]}")
    row["by_id"] = f"{found}/{sum(map(len, put_ids.values()))}"

    dupes = []
    for rtype, cond in sorted(set(conditional)):
        n = _count(client, f"{rtype}?{cond}")
        if n != 1:
            dupes.append(f"{rtype}?{cond} matches {n}")
    row["conditional"] = f"{len(set(conditional)) - len(dupes)}/{len(set(conditional))}"
    row["problems"] += dupes

    expected = Counter(e["resource"]["resourceType"] for e in fb.injected(bundle)
                       if "ifNoneExist" not in e["request"])
    tag = urllib.parse.quote(f"{fb.CASE_SYSTEM}|{case}", safe="")
    tagged = {t: _count(client, f"{t}?_tag={tag}") for t in expected}
    row["injected"] = f"{sum(tagged.values())}/{sum(expected.values())}"
    row["problems"] += [f"{t}: {tagged[t]} tagged in HAPI, bundle has {n}"
                        for t, n in expected.items() if tagged[t] != n]

    notes = [e["resource"] for e in bundle["entry"]
             if {"system": fb.TAG_SYSTEM, "code": "note-slot"}
             in e["resource"].get("meta", {}).get("tag", [])]
    same = 0
    for doc in notes:
        got = client.get(f"DocumentReference/{doc['id']}")
        if got["content"][0]["attachment"].get("data") == doc["content"][0]["attachment"]["data"]:
            same += 1
        else:
            row["problems"].append(f"note {doc['id']} text differs in HAPI")
    row["notes"] = f"{same}/{len(notes)}"
    patient = next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Patient")
    row["patient"] = patient["id"]
    row["ok"] = not row["problems"]
    return row


def render(rows: list[dict]) -> str:
    head = ("case", "entries", "by_id", "conditional", "injected", "notes", "result")
    lines = [" | ".join(head), " | ".join("---" for _ in head)]
    for r in rows:
        lines.append(" | ".join([r["case"], str(r["entries"]), r["by_id"], r["conditional"],
                                 r["injected"], r["notes"],
                                 "OK" if r["ok"] else "FAIL: " + "; ".join(r["problems"][:3])]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="*", help="case IDs (default: every built bundle)")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--built-dir", type=Path, default=ROOT / "data" / "synthea" / "built")
    ap.add_argument("--pool-dir", type=Path, default=ROOT / "data" / "synthea" / "pool")
    ap.add_argument("--verify-only", action="store_true", help="query HAPI only, load nothing")
    ap.add_argument("--skip-support", action="store_true",
                    help="do not (re)load the hospital and practitioner bundles")
    ap.add_argument("--skip-empty", action="store_true",
                    help="leave out (and list) cases whose note slots are still empty, instead of "
                         "refusing the whole run")
    args = ap.parse_args(argv)
    paths = ([args.built_dir / f"{c}.json" for c in args.cases] if args.cases
             else sorted(args.built_dir.glob("mri-*.json")))
    try:
        bundles = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in paths}
        if args.skip_empty:
            skipped = sorted(c for c, b in bundles.items() if fb.empty_note_slots(b))
            bundles = {c: b for c, b in bundles.items() if c not in skipped}
            if skipped:
                print(f"skipping {len(skipped)} case(s) with empty note slots: {', '.join(skipped)}")
        if not args.verify_only:  # refuse before touching the server
            for case, bundle in bundles.items():
                check_loadable(case, bundle)
        client = FhirClient(args.base_url)
        print(f"server: {client.wait_ready()} at {args.base_url}")
        if not args.verify_only:
            if not args.skip_support:
                load_support(client, args.pool_dir)
            for case, bundle in bundles.items():
                secs = load_case(client, case, bundle)
                print(f"loaded {case}: {len(bundle['entry'])} entries ({secs:.0f} s)")
        support = verify_support(client, args.pool_dir)
        rows = [verify_case(client, case, bundle) for case, bundle in bundles.items()]
    except (LoadError, OSError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    print("support bundles: " + ("OK (no duplicates, all present)" if not support
                                 else "FAIL: " + "; ".join(support)))
    print(render(rows))
    bad = [r["case"] for r in rows if not r["ok"]] + (["support bundles"] if support else [])
    print(f"\n{len(rows) - len(bad)}/{len(rows)} cases verified" + (f"; failed: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
