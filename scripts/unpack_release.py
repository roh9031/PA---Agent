"""Unpack a data release made by scripts/package_release.py into this checkout.

Treats the zip as untrusted: it checks the zip against its .sha256 file when one sits next to it,
rejects any member that is not listed in the manifest or whose path would leave the repo, extracts to a
temporary directory, verifies every file's size and SHA-256 against the manifest, and only then moves the
files into place. Existing files that differ are not overwritten unless --force. Warns when the release
was packaged from a different git commit than the one checked out.

A local file that differs from the release **only in line endings** is not a difference: it is left
exactly as it is, with or without --force. The committed index files (curated.txt, splits.tsv,
confounder_matches.txt) are text files tracked in git, so a release packaged on Windows carries them
with CRLF while a macOS or Linux checkout has them with LF. Replacing them would only make git report
three modified files.

Usage:
    python scripts/unpack_release.py path/to/data-v1.zip [--force]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.package_release import MANIFEST_NAME, ReleaseError, _git, sha256

ROOT = Path(__file__).resolve().parent.parent
ALLOWED_PREFIXES = ("data/synthea/index/", "data/synthea/pool/", "data/synthea/built/")


def _safe(path: str) -> bool:
    p = PurePosixPath(path)
    return (not p.is_absolute() and ".." not in p.parts and "\\" not in path
            and path.startswith(ALLOWED_PREFIXES))


def _line_endings_only(a: Path, b: Path) -> bool:
    """True if the two files hold the same text with different line endings (CRLF vs LF)."""
    x, y = a.read_bytes(), b.read_bytes()
    return x != y and x.replace(b"\r\n", b"\n") == y.replace(b"\r\n", b"\n")


def unpack(zip_path: Path, root: Path, force: bool = False) -> dict:
    """Unpack and verify the release; returns its manifest plus `kept_local`, the files left as they
    were because the local copy differs from the release only in line endings."""
    sidecar = zip_path.with_name(zip_path.name + ".sha256")
    if sidecar.exists():
        expected = sidecar.read_text(encoding="utf-8").split()[0]
        if sha256(zip_path) != expected:
            raise ReleaseError(f"{zip_path.name} does not match {sidecar.name}")
    with zipfile.ZipFile(zip_path) as z:
        man = json.loads(z.read(MANIFEST_NAME))
        listed = {f["path"]: f for f in man["files"]}
        members = [n for n in z.namelist() if n != MANIFEST_NAME]
        unexpected = sorted(set(members) - set(listed))
        if unexpected:
            raise ReleaseError(f"zip has files not in its manifest: {unexpected[:3]}")
        unsafe = [p for p in listed if not _safe(p)]
        if unsafe:
            raise ReleaseError(f"manifest has paths outside the release folders: {unsafe[:3]}")
        missing = sorted(set(listed) - set(members))
        if missing:
            raise ReleaseError(f"manifest lists files missing from the zip: {missing[:3]}")
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            for name in members:
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(name) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if target.stat().st_size != listed[name]["bytes"] or sha256(target) != listed[name]["sha256"]:
                    raise ReleaseError(f"{name} does not match its manifest checksum")
            differing = [n for n in members
                         if (root / n).exists() and sha256(root / n) != listed[n]["sha256"]]
            kept = [n for n in differing if _line_endings_only(stage / n, root / n)]
            clashes = [n for n in differing if n not in kept]
            if clashes and not force:
                raise ReleaseError(f"{len(clashes)} local files differ from the release (e.g. "
                                   f"{clashes[:2]}); re-run with --force to replace them")
            for name in members:
                if name in kept:
                    continue
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(stage / name), dest)
    return man | {"kept_local": kept}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("zip", type=Path)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--force", action="store_true", help="replace local files that differ")
    args = ap.parse_args(argv)
    try:
        man = unpack(args.zip, args.root, args.force)
    except (ReleaseError, zipfile.BadZipFile, KeyError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1
    print(f"unpacked {man['release']}: {man['counts']} ({len(man['files'])} files verified)")
    if man["kept_local"]:
        print(f"kept {len(man['kept_local'])} local files that differ from the release only in line "
              f"endings (e.g. {man['kept_local'][0]})")
    head = _git(args.root, "rev-parse", "HEAD")
    if man["git_commit"] and head and head != man["git_commit"]:
        print(f"warning: release was packaged at {man['git_commit'][:7]}, you are at {head[:7]}; "
              "check out that commit (or its data-v tag) so the specs match the built bundles")
    return 0


if __name__ == "__main__":
    sys.exit(main())
