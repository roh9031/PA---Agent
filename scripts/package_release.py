"""Package a data release for the shared drive: the curated Synthea pool, the index files and the
built bundles, in one zip with a manifest and checksums. Teammates unpack it with
scripts/unpack_release.py instead of running Synthea, the index or the builder themselves.

Writes data/releases/<name>.zip (gitignored) plus, next to it, <name>.zip.sha256 and
<name>.manifest.json (the same manifest that is inside the zip as release-manifest.json). The manifest
records the git commit, the Synthea run, every file's size and SHA-256, each spec's split and decision,
and each built bundle's validation result and number of empty note slots.

Before packaging it checks that every curated patient is in the pool, every built bundle has a spec, and
every built bundle still validates. Name releases after their git tag: data-v1 ... data-v4.

Usage:
    python scripts/package_release.py data-v1 [--force]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "release-manifest.json"
INDEX_FILES = ("patients.jsonl", "payers.jsonl", "curated.txt", "support_bundles.jsonl",
               "splits.tsv", "confounder_matches.txt")
REQUIRED_INDEX = ("patients.jsonl", "payers.jsonl", "curated.txt")


class ReleaseError(Exception):
    """A release that must not be packaged or unpacked."""


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def collect(root: Path) -> list[Path]:
    """Files to release, relative to root. Raises ReleaseError if anything required is missing."""
    synthea = root / "data" / "synthea"
    index, pool, built = synthea / "index", synthea / "pool", synthea / "built"
    missing = [f for f in REQUIRED_INDEX if not (index / f).exists()]
    if missing:
        raise ReleaseError(f"missing index files {missing} in {index}")
    lines = [ln for ln in (index / "curated.txt").read_text(encoding="utf-8").splitlines()
             if not ln.startswith("#")]
    curated = [r["file"] for r in csv.DictReader(lines, delimiter="\t")]
    absent = [f for f in curated if not (pool / f).exists()]
    if absent:
        raise ReleaseError(f"{len(absent)} curated patients missing from {pool}, e.g. {absent[:3]}")
    files = [index / f for f in INDEX_FILES if (index / f).exists()]
    files += sorted(pool.glob("*.json")) + sorted(built.glob("*.json"))
    return [f.relative_to(root) for f in files]


def built_status(root: Path) -> dict[str, dict]:
    """Validation problems and empty note slots for each built bundle (needs its spec)."""
    from datetime import date

    from data.generators import fhir_builder as fb

    status = {}
    for path in sorted((root / "data" / "synthea" / "built").glob("*.json")):
        spec_path = root / "data" / "scenarios" / path.name
        if not spec_path.exists():
            raise ReleaseError(f"built bundle {path.name} has no spec in data/scenarios")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        bundle = json.loads(path.read_text(encoding="utf-8"))
        problems = fb.validate(bundle, spec["case_id"], date.fromisoformat(spec["mri_request_date"]))
        if problems:
            raise ReleaseError(f"{path.name} fails validation: {problems[:3]}")
        status[spec["case_id"]] = {"validation_problems": 0,
                                   "empty_note_slots": len(fb.empty_note_slots(bundle))}
    return status


def manifest(root: Path, name: str, files: list[Path]) -> dict:
    specs = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted((root / "data" / "scenarios").glob("mri-*.json"))]
    runs = sorted((root / "data" / "synthea" / "metadata").glob("run_*.json"))
    return {
        "release": name,
        "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": _git(root, "rev-parse", "HEAD"),
        "git_dirty": bool(_git(root, "status", "--porcelain")),
        "synthea_runs": [r.stem for r in runs],
        "counts": {kind: sum(1 for f in files if f.parts[2] == kind)
                   for kind in ("index", "pool", "built")},
        "specs": [{"case_id": s["case_id"], "split": s["split"],
                   "expected_decision": s.get("expected", {}).get("expected_decision")}
                  for s in specs],
        "built": built_status(root),
        "files": [{"path": f.as_posix(), "bytes": (root / f).stat().st_size,
                   "sha256": sha256(root / f)} for f in files],
    }


def package(root: Path, name: str, out_dir: Path, force: bool = False) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{name}.zip"
    if zip_path.exists() and not force:
        raise ReleaseError(f"{zip_path} exists; releases are immutable (use a new name or --force)")
    files = collect(root)
    man = manifest(root, name, files)
    tmp = zip_path.with_suffix(".zip.partial")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST_NAME, json.dumps(man, indent=2) + "\n")
        for f in files:
            z.write(root / f, f.as_posix())
    tmp.replace(zip_path)
    digest = sha256(zip_path)
    (out_dir / f"{name}.zip.sha256").write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    (out_dir / f"{name}.manifest.json").write_text(json.dumps(man, indent=2) + "\n",
                                                   encoding="utf-8")
    return zip_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("name", help="release name, e.g. data-v1 (match the git tag)")
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--out", type=Path, default=None, help="default: <root>/data/releases")
    ap.add_argument("--force", action="store_true", help="overwrite an existing release zip")
    args = ap.parse_args(argv)
    try:
        zip_path = package(args.root, args.name, args.out or args.root / "data" / "releases",
                           args.force)
    except ReleaseError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    man = json.loads(zipfile.ZipFile(zip_path).read(MANIFEST_NAME))
    unfilled = {c: s["empty_note_slots"] for c, s in man["built"].items() if s["empty_note_slots"]}
    print(f"wrote {zip_path} ({zip_path.stat().st_size / 1e6:.1f} MB): {man['counts']}, "
          f"git {man['git_commit']}{' (dirty working tree)' if man['git_dirty'] else ''}")
    print(f"sha256 {sha256(zip_path)}")
    if unfilled:
        print(f"note: {len(unfilled)} built bundles still have empty note slots (HAPI loading "
              f"refuses them until the note writer fills them): {unfilled}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
