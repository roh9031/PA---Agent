"""Download the CMS ICD-10-CM "Code Descriptions in Tabular Order" ZIP and load icd10cm_codes.

1. Downloads the release ZIP from cms.gov (cached in data/reference/icd10cm/raw/, gitignored) and checks
   its SHA-256 against data/reference/icd10cm/checksums.json (committed). A release seen for the first
   time has its checksum recorded; a later download that does not match fails unless
   --accept-new-checksum is given.
2. Parses the order file (icd10cm_order_YYYY.txt). Its fixed-width layout, per CMS icd10OrderFiles.pdf
   in the same ZIP: cols 1-5 order number, 7-13 code (no dot), 15 "1" if valid for HIPAA-covered
   transactions (billable) else "0" (header), 17-76 short description, 78-end long description.
3. Replaces the contents of icd10cm_codes in one transaction (run scripts/migrate.py first) and prints
   sanity checks.

Usage:
    python scripts/load_icd10cm.py [--release fy2026] [--parse-only]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
REF_DIR = ROOT / "data" / "reference" / "icd10cm"
RAW_DIR = REF_DIR / "raw"
CHECKSUMS = REF_DIR / "checksums.json"
CMS = "https://www.cms.gov/files/zip/"
RELEASES = {  # links from cms.gov/medicare/coding-billing/icd-10-codes
    "fy2026": CMS + "2026-code-descriptions-tabular-order.zip",
    "fy2026-april": CMS + "april-1-2026-code-descriptions-tabular-order.zip",
    "fy2027": CMS + "2027-code-descriptions-tabular-order.zip",
}
ORDER_MEMBER = re.compile(r"(^|/)icd10cm_order_\d{4}\.txt$")  # not the *_addenda_* file
SANITY = (("M545", False), ("M5450", True), ("M5416", True))


class OrderFileError(ValueError):
    """A line that does not match the CMS order-file layout."""


def dotted(code: str) -> str:
    """ICD-10-CM display form: a dot after the third character when there are more than three."""
    return code if len(code) <= 3 else f"{code[:3]}.{code[3:]}"


def parse_order_line(line: str, lineno: int = 0) -> dict:
    line = line.rstrip("\r\n")
    if len(line) < 78 or line[5] != " " or line[13] != " " or line[15] != " " or line[76] != " ":
        raise OrderFileError(f"line {lineno}: does not match the order-file column layout")
    order, code, flag = line[0:5], line[6:13].strip(), line[14]
    if not order.isdigit() or flag not in "01" or not re.fullmatch(r"[A-Z][0-9A-Z]{2,6}", code):
        raise OrderFileError(f"line {lineno}: bad order number, code or billable flag")
    short, long_ = line[16:76].strip(), line[77:].strip()
    if not short or not long_:
        raise OrderFileError(f"line {lineno}: empty description")
    return {"code": code, "code_dotted": dotted(code), "billable": flag == "1",
            "short_desc": short, "long_desc": long_}


def parse_order_file(text: str) -> list[dict]:
    rows = [parse_order_line(line, n) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    codes = [r["code"] for r in rows]
    if len(codes) != len(set(codes)):
        raise OrderFileError("duplicate codes in order file")
    return rows


def order_text(zip_bytes: bytes) -> tuple[str, str]:
    """(member name, text) of the order file inside the release ZIP."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        members = [n for n in z.namelist() if ORDER_MEMBER.search(n)]
        if len(members) != 1:
            raise OrderFileError(f"expected one icd10cm_order_YYYY.txt in the ZIP, found {members}")
        return members[0], z.read(members[0]).decode("ascii")


def fetch(release: str, accept_new: bool) -> bytes:
    url = RELEASES[release]
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    path = RAW_DIR / url.rsplit("/", 1)[1]
    if not path.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "pa-agent-icd10cm-loader"})
        with urllib.request.urlopen(req, timeout=300) as r:
            path.write_bytes(r.read())
        print(f"downloaded {url} -> {path.relative_to(ROOT)}")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    sums = json.loads(CHECKSUMS.read_text(encoding="utf-8")) if CHECKSUMS.exists() else {}
    known = sums.get(release, {}).get("sha256")
    if known and known != digest and not accept_new:
        raise SystemExit(f"{release}: SHA-256 {digest} does not match recorded {known}; CMS may have "
                         "re-issued the file. Re-run with --accept-new-checksum after checking.")
    if known != digest:
        sums[release] = {"url": url, "sha256": digest, "bytes": len(data),
                         "recorded_on": date.today().isoformat()}
        CHECKSUMS.parent.mkdir(parents=True, exist_ok=True)
        CHECKSUMS.write_text(json.dumps(sums, indent=2) + "\n", encoding="utf-8")
        print(f"recorded SHA-256 for {release} in {CHECKSUMS.relative_to(ROOT)}")
    print(f"{release}: sha256 {digest} ({len(data):,} bytes) OK")
    return data


def load(rows: list[dict], release: str, sha256: str) -> None:
    from scripts.db import connect

    with connect() as conn, conn.transaction():
        conn.execute("TRUNCATE icd10cm_codes")
        with conn.cursor().copy("COPY icd10cm_codes (code, code_dotted, billable, short_desc, "
                                "long_desc) FROM STDIN") as copy:
            for r in rows:
                copy.write_row((r["code"], r["code_dotted"], r["billable"], r["short_desc"],
                                r["long_desc"]))
        conn.execute(f"COMMENT ON TABLE icd10cm_codes IS 'CMS ICD-10-CM order file, {release}, "
                     f"ZIP sha256 {sha256}'")


def sanity(source) -> list[str]:
    """Sanity checks against the DB (source = connection) or parsed rows (source = list)."""
    if isinstance(source, list):
        by_code = {r["code"]: r for r in source}
        total, billable = len(source), sum(r["billable"] for r in source)
        get = by_code.get
    else:
        total, billable = source.execute(
            "SELECT count(*), count(*) FILTER (WHERE billable) FROM icd10cm_codes").fetchone()

        def get(code):
            row = source.execute("SELECT code_dotted, billable, long_desc FROM icd10cm_codes "
                                 "WHERE code = %s", (code,)).fetchone()
            return dict(zip(("code_dotted", "billable", "long_desc"), row)) if row else None
    lines = [f"total codes: {total:,} ({billable:,} billable, {total - billable:,} headers)"]
    for code, want in SANITY:
        r = get(code)
        status = ("MISSING" if r is None else
                  "OK" if r["billable"] == want else f"WRONG (billable={r['billable']})")
        detail = "" if r is None else f" {r['code_dotted']} billable={r['billable']} {r['long_desc']!r}"
        lines.append(f"{status:7s} expect {dotted(code)} billable={want}:{detail}")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--release", choices=sorted(RELEASES), default="fy2026")
    ap.add_argument("--parse-only", action="store_true", help="download and parse; skip the DB")
    ap.add_argument("--accept-new-checksum", action="store_true")
    args = ap.parse_args(argv)

    data = fetch(args.release, args.accept_new_checksum)
    member, text = order_text(data)
    rows = parse_order_file(text)
    print(f"parsed {len(rows):,} rows from {member}")
    if args.parse_only:
        checks = sanity(rows)
    else:
        load(rows, args.release, hashlib.sha256(data).hexdigest())
        from scripts.db import connect
        with connect() as conn:
            checks = sanity(conn)
        print("loaded icd10cm_codes")
    for line in checks:
        print("  " + line)
    return 0 if all(not c.startswith(("MISSING", "WRONG")) for c in checks[1:]) else 1


if __name__ == "__main__":
    sys.exit(main())
