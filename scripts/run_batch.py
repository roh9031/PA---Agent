"""The repo owner's batch after spec PRs merge: assign, label, build, check coverage.

For every unassigned spec in data/scenarios/ (no patient_file):
  1. records its preview decision (ground_truth --preview, from age_range),
  2. runs the selector, which assigns and locks a base patient and request date,
then for every assigned spec:
  3. writes the final labels (ground_truth --write),
  4. builds the FHIR bundle into data/synthea/built/,
and finally runs the coverage report. It prints a summary: the patients assigned, every final decision,
any spec whose final decision or denial reason differs from its preview, build failures, unassigned
leftovers and coverage gaps. A case that already has saved notes gets them re-embedded after its
rebuild (no model call). It stops before new notes and packaging. Exit status 1 if anything needs
attention (an unassigned spec, a preview mismatch, a build failure or a tag error).

Usage:
    python scripts/run_batch.py        # on main, after merging spec PRs; then review and commit
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from data.generators import fhir_builder as fb
from data.generators import ground_truth as gt
from data.generators import note_writer as nw
from data.generators import select_base_patients as sel
from scripts import coverage_report as cr

ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _decision(exp: dict) -> str:
    return exp["expected_decision"] + (f" ({exp['denial_reason']})" if exp["denial_reason"] else "")


def run(scenarios: Path, index_dir: Path, pool_dir: Path, out_dir: Path, seed: int = 0,
        notes_dir: Path | None = None) -> dict:
    paths = sorted(scenarios.glob("mri-*.json"))
    unassigned = [p for p in paths if not _load(p)["base_patient"]["patient_file"]]
    previews, preview_errors = {}, {}
    for p in unassigned:
        spec = _load(p)
        try:
            previews[spec["case_id"]] = gt.preview_expected(spec)
        except (ValueError, KeyError) as exc:
            preview_errors[spec["case_id"]] = str(exc)

    selector_log = io.StringIO()
    if unassigned:
        with contextlib.redirect_stdout(selector_log):
            sel.main([*map(str, unassigned), "--write", "--index-dir", str(index_dir),
                      "--pool-dir", str(pool_dir), "--scenarios-dir", str(scenarios),
                      "--seed", str(seed)])

    assigned, finals, mismatches, build_failures, still_unassigned = [], {}, [], {}, []
    reembedded, note_problems = [], {}
    codes = fb.load_codes()
    out_dir.mkdir(parents=True, exist_ok=True)
    for p in paths:
        spec = _load(p)
        cid, bp = spec["case_id"], spec["base_patient"]
        if not bp["patient_file"]:
            still_unassigned.append(cid)
            continue
        if p in unassigned:
            assigned.append((cid, bp["patient_file"], bp["age_at_request"], spec["mri_request_date"]))
        spec["expected"] = gt.compute_expected(spec)
        p.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        finals[cid] = spec["expected"]
        if cid in previews and _decision(previews[cid]) != _decision(spec["expected"]):
            mismatches.append((cid, _decision(previews[cid]), _decision(spec["expected"])))
        try:
            built = fb.build_case(spec, pool_dir, codes)
            (out_dir / f"{cid}.json").write_text(json.dumps(built, indent=2, ensure_ascii=False)
                                                 + "\n", encoding="utf-8")
        except fb.BuildError as exc:
            build_failures[cid] = str(exc)
            continue
        # a rebuild empties the note slots: put the saved notes back (never writes a new note)
        if notes_dir is not None and (notes_dir / cid).is_dir():
            problem = reembed(cid, spec, out_dir, notes_dir)
            if problem:
                note_problems[cid] = problem
            else:
                reembedded.append(cid)

    req = json.loads(cr.REQUIREMENTS.read_text(encoding="utf-8"))
    specs = cr.load_specs(scenarios)
    return {"assigned": assigned, "finals": finals, "mismatches": mismatches,
            "build_failures": build_failures, "unassigned": still_unassigned,
            "reembedded": reembedded, "note_problems": note_problems,
            "preview_errors": preview_errors, "selector_log": selector_log.getvalue(),
            "tag_errors": [e for s in specs for e in cr.tag_errors(s, req)],
            "coverage": cr.coverage(specs, req)}


def render(r: dict) -> str:
    out = [f"Assigned {len(r['assigned'])} spec(s):"]
    out += [f"  {cid}: {f}  age {age}  request {req}" for cid, f, age, req in r["assigned"]]
    out += ["", "Final decisions:"]
    out += [f"  {cid}: {_decision(e)}" + (f"  flags {e['flags']}" if e["flags"] else "")
            for cid, e in sorted(r["finals"].items())]
    sections = [
        ("Final decision differs from the preview", [f"{c}: preview {a} -> final {b}"
                                                     for c, a, b in r["mismatches"]]),
        ("Build failures", [f"{c}: {e}" for c, e in r["build_failures"].items()]),
        ("Saved notes that no longer fit the rebuilt bundle",
         [f"{c}: {e}" for c, e in r.get("note_problems", {}).items()]),
        ("Still unassigned (see the selector output)", r["unassigned"]),
        ("Specs that could not be previewed", [f"{c}: {e}" for c, e in r["preview_errors"].items()]),
        ("Tag errors", r["tag_errors"]),
    ]
    for title, items in sections:
        out += ["", f"{title}: {len(items)}"] + [f"  - {i}" for i in items]
    out += ["", (f"Coverage: {r['coverage']['total']} specs, "
                 f"{len(r['coverage']['gaps'])} required combinations still empty "
                 "(python scripts/coverage_report.py for the full grid)")]
    return "\n".join(out)


def reembed(cid: str, spec: dict, out_dir: Path, notes_dir: Path) -> str | None:
    """Embed a case's saved notes into its freshly built bundle, from the saved files only: no
    model call, ever. Returns a problem, or None. Every slot needs its saved note."""
    path = out_dir / f"{cid}.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    notes = {}
    try:
        for slot in nw.slots_from_bundle(spec, bundle):
            note = nw.load_note(notes_dir / cid, slot)
            if note is None:
                return f"no saved note for {slot['slot_id']} (write it with note_writer)"
            notes[slot["docref"]] = note
    except nw.LLMError as exc:  # a note saved for a different slot plan
        return str(exc)
    nw.embed(bundle, notes)
    path.write_text(json.dumps(bundle, indent=1, ensure_ascii=False), encoding="utf-8")
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scenarios-dir", type=Path, default=sel.SCENARIOS)
    ap.add_argument("--index-dir", type=Path, default=sel.INDEX_DIR)
    ap.add_argument("--pool-dir", type=Path, default=sel.POOL_DIR)
    ap.add_argument("--out-dir", type=Path, default=fb.OUT_DIR)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--notes-dir", type=Path, default=ROOT / "data" / "notes",
                    help="saved notes to re-embed after each rebuild")
    args = ap.parse_args(argv)
    branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=ROOT,
                            capture_output=True, text=True, check=False).stdout.strip()
    if branch and branch != "main":
        print(f"warning: running on {branch!r}; the batch normally runs on main after merging specs")
    r = run(args.scenarios_dir, args.index_dir, args.pool_dir, args.out_dir, args.seed,
            notes_dir=args.notes_dir)
    if r["unassigned"]:
        print(r["selector_log"])
    print(render(r))
    print("\nStopped before notes and packaging. Review the diff, then commit the specs to main.")
    print(f"Re-embedded saved notes into {len(r['reembedded'])} rebuilt bundle(s).")
    trouble = (r["mismatches"] or r["build_failures"] or r["unassigned"] or r["tag_errors"]
               or r["note_problems"])
    return 1 if trouble else 0


if __name__ == "__main__":
    sys.exit(main())
