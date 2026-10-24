"""Propose a curated subset of base patients from data/synthea/index/patients.jsonl.

- clean: alive, 18-70 at the reference date, matches no group in config/confounders.yaml. Stratified
  by age band x sex, preferring the smallest bundles in each cell.
- confounder categories (criteria 3/4/6/7): patients matching exactly one curated group and nothing
  else in confounders.yaml, so each contributes one known pathway. Capped per category.

Only patients whose practitioner references are consistent with --run are eligible, so only that run's
hospital/practitioner bundles need loading into HAPI. Nothing is moved or deleted.

Outputs: data/synthea/index/curated.txt (TSV) and confounder_matches.txt (every code each group
matched, for review).

Usage:
    python -m data.generators.curate_patients [--clean N] [--cap N] [--seed N]
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
INDEX_DIR = ROOT / "data" / "synthea" / "index"
CONFIG = Path(__file__).resolve().parent / "config" / "confounders.yaml"
REFERENCE_DATE = date(2026, 10, 22)
DEFAULT_RUN = "1792640124438"  # the 5,000-patient run
AGE_BANDS = [(18, 29), (30, 44), (45, 59), (60, 70)]
MIN_ENCOUNTERS = 5
RECENT_ENCOUNTER_DAYS = 730  # base record must be active within 2 years of the reference date

KINDS = {"conditions": "conditions", "medications": "medications", "procedures": "procedures"}


def load_config(path: Path = CONFIG) -> tuple[dict[str, dict], dict[str, dict]]:
    """Return (groups, flags) with their patterns compiled. Flags are recorded, never excluding."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    sections = (raw["groups"], raw.get("flags") or {})
    for section in sections:
        for g in section.values():
            for kind in KINDS:
                g[kind] = [re.compile(p, re.IGNORECASE) for p in g.get(kind, [])]
            g["exclude"] = [re.compile(p, re.IGNORECASE) for p in g.get("exclude", [])]
    return sections


def _in_window(item: dict, kind: str, window) -> bool:
    if isinstance(window, dict) and "within_days" not in window:  # per-kind windows
        window = window.get(kind, "ever")
    if window == "ever":
        return True
    if kind != "procedures" and item.get("active"):
        return True
    if window == "active":
        return False
    cutoff = (REFERENCE_DATE - timedelta(days=window["within_days"])).isoformat()
    last = {"conditions": item.get("last_abatement") or item.get("first_onset"),
            "medications": item.get("last_authored"),
            "procedures": item.get("last_date")}[kind]
    return bool(last) and last >= cutoff


def match_groups(row: dict, groups: dict[str, dict]) -> dict[str, list[dict]]:
    """Group name -> matched record items (conditions/medications/procedures) for one patient."""
    hits: dict[str, list[dict]] = {}
    for name, g in groups.items():
        found = []
        for kind in KINDS:
            for item in row[kind]:
                text = item.get("display") or ""
                if (any(p.search(text) for p in g[kind])
                        and not any(p.search(text) for p in g["exclude"])
                        and _in_window(item, kind, g["window"])):
                    found.append({**item, "kind": kind})
        if found:
            hits[name] = found
    return hits


def eligible(row: dict, run: str) -> str | None:
    """Reason the patient is ineligible as a base patient, or None."""
    if not row["alive"]:
        return "deceased"
    if not 18 <= (row["age_at_reference"] or -1) <= 70:
        return "age outside 18-70"
    if run not in row["consistent_runs"]:
        return f"not consistent with run {run}"
    if row["encounter_count"] < MIN_ENCOUNTERS:
        return f"fewer than {MIN_ENCOUNTERS} encounters"
    cutoff = (REFERENCE_DATE - timedelta(days=RECENT_ENCOUNTER_DAYS)).isoformat()
    if not row["last_encounter"] or row["last_encounter"] < cutoff:
        return "no encounter in the last 2 years"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    ap.add_argument("--run", default=DEFAULT_RUN)
    ap.add_argument("--clean", type=int, default=480, help="clean patients (split over 8 strata)")
    ap.add_argument("--cap", type=int, default=25, help="max patients per confounder category")
    ap.add_argument("--seed", type=int, default=7, help="seed for the sample patients shown")
    args = ap.parse_args(argv)

    groups, flags = load_config()
    categories = [n for n, g in groups.items() if g.get("category")]
    rows = [json.loads(line) for line in
            (args.index_dir / "patients.jsonl").open(encoding="utf-8")]

    funnel: Counter = Counter()
    clean_cells: dict[tuple, list[dict]] = defaultdict(list)
    by_category: dict[str, list[dict]] = defaultdict(list)
    group_codes: dict[str, Counter] = defaultdict(Counter)
    group_patients: Counter = Counter()

    for row in rows:
        hits = match_groups(row, groups)
        for name, items in hits.items():  # vocabulary report covers the whole pool
            group_patients[name] += 1
            for it in items:
                group_codes[name][(it["kind"], it["code"], it["display"])] += 1
        reason = eligible(row, args.run)
        if reason:
            funnel[reason] += 1
            continue
        if not hits:
            funnel["eligible: clean"] += 1
            band = next(b for b in AGE_BANDS if b[0] <= row["age_at_reference"] <= b[1])
            clean_cells[(band, row["gender"])].append(row)
        elif len(hits) == 1 and next(iter(hits)) in categories:
            funnel["eligible: single curated category"] += 1
            by_category[next(iter(hits))].append(row)
        else:
            funnel["eligible: excluded by confounders"] += 1

    per_cell = args.clean // (len(AGE_BANDS) * 2)
    picked: list[tuple[str, dict]] = []
    print(f"Pool: {len(rows)} patients. Funnel:")
    for k, v in sorted(funnel.items(), key=lambda kv: -kv[1]):
        print(f"  {v:5d}  {k}")
    print(f"\nClean strata (available -> picked, smallest bundles first, {per_cell} per cell):")
    for (band, sex), cell in sorted(clean_cells.items()):
        chosen = sorted(cell, key=lambda r: r["size_bytes"])[:per_cell]
        picked += [("clean", r) for r in chosen]
        print(f"  {band[0]}-{band[1]} {sex:6s} {len(cell):5d} -> {len(chosen)}")
    for cat in categories:
        chosen = sorted(by_category[cat], key=lambda r: r["size_bytes"])[: args.cap]
        picked += [(cat, r) for r in chosen]

    print(f"\nCurated subset (run {args.run}):")
    print(f"  {'category':26s} {'criterion':9s} {'avail':>5s} {'picked':>6s} {'size':>9s}")
    totals = Counter()
    for cat in ["clean", *categories]:
        sel = [r for c, r in picked if c == cat]
        avail = sum(len(v) for v in clean_cells.values()) if cat == "clean" else len(by_category[cat])
        size = sum(r["size_bytes"] for r in sel)
        totals["n"] += len(sel)
        totals["size"] += size
        crit = "-" if cat == "clean" else groups[cat]["criterion"]
        print(f"  {cat:26s} {crit:9s} {avail:5d} {len(sel):6d} {size / 1e6:7.1f} MB")
    print(f"  {'TOTAL':26s} {'':9s} {'':5s} {totals['n']:6d} {totals['size'] / 1e6:7.1f} MB "
          f"(full pool {sum(r['size_bytes'] for r in rows) / 1e9:.1f} GB)")

    picked_flags = [sorted(match_groups(r, flags)) for _, r in picked]
    for name in flags:
        print(f"  flag {name}: {sum(name in fl for fl in picked_flags)} curated patients")

    out = args.index_dir / "curated.txt"
    with out.open("w", encoding="utf-8") as f:
        f.write(f"# Curated base patients. Generated by data/generators/curate_patients.py from "
                f"patients.jsonl; run {args.run}; reference {REFERENCE_DATE}.\n")
        f.write("category\tfile\tage_at_reference\tgender\tsize_bytes\tmax_clinical_date\tflags\n")
        for (cat, r), fl in zip(picked, picked_flags):
            f.write(f"{cat}\t{r['file']}\t{r['age_at_reference']}\t{r['gender']}\t"
                    f"{r['size_bytes']}\t{r['max_clinical_date']}\t{','.join(fl) or '-'}\n")
    with (args.index_dir / "confounder_matches.txt").open("w", encoding="utf-8") as f:
        f.write("# Every distinct record item each confounder group matched across the whole pool.\n")
        f.write("# Columns: group, patients in group | item count, kind, code, display\n")
        for name in groups:
            f.write(f"\n[{name}] {group_patients[name]} patients\n")
            for (kind, code, display), n in group_codes[name].most_common():
                f.write(f"  {n:6d}  {kind:11s} {code}  {display}\n")
    print(f"\nWrote {out} and confounder_matches.txt")

    rng = random.Random(args.seed)
    print(f"\nRandom clean patients (seed {args.seed}):")
    clean_picked = [p for p in picked if p[0] == "clean"]
    for _, r in rng.sample(clean_picked, min(3, len(clean_picked))):
        print(f"\n== {r['file']}  ({r['gender']}, {r['age_at_reference']} y, "
              f"{r['size_bytes'] / 1e6:.2f} MB, {r['resource_count']} resources, "
              f"last encounter {r['last_encounter']})")
        print("  Active conditions:")
        for c in (c for c in r["conditions"] if c["active"]):
            print(f"    {c['code']:>16s}  {c['display']}  (onset {c['first_onset']})")
        print("  Active medications:")
        for m in (m for m in r["medications"] if m["active"]):
            print(f"    {m['code']:>16s}  {m['display']}  (last {m['last_authored']})")
        recent = [m for m in r["medications"] if not m["active"]
                  and (m["last_authored"] or "") >= str(REFERENCE_DATE - timedelta(days=365))]
        for m in recent:
            print(f"    {m['code']:>16s}  {m['display']}  (stopped; last {m['last_authored']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
