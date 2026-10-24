"""Coverage of the scenario specs: tag counts, required combinations with zero specs, and tags that
disagree with the answer key.

Reads every data/scenarios/mri-*.json and data/scenarios/coverage_requirements.json (the coverage grid
from the Pathway Specs deck, slide 19). A required combination is:
  - every pathway x every outcome it allows (C1: APPROVED/DENIED/NEEDS_INFO; C2-C10: APPROVED/DENIED),
  - every gate x its listed outcomes,
  - every boundary on both sides (specs with that boundary tag reach at least two outcomes),
  - every trap at least once, and trap specs reaching each listed outcome,
  - all three outcomes overall, and a dev share inside the target range.

Tag checks against each spec's computed `expected` (errors, not coverage): exactly one outcome tag equal
to expected_decision; pathway:Cx on an APPROVED / DENIED / NEEDS_INFO spec needs Cx MET / NOT_MET /
INSUFFICIENT_EVIDENCE; a gate tag on a DENIED spec needs that gate's denial reason; boundary and trap
names must be in the requirements file.

Usage:
    python scripts/coverage_report.py [--strict]   # --strict: exit 1 on any gap or tag error
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "data" / "scenarios"
REQUIREMENTS = SCENARIOS / "coverage_requirements.json"
OUTCOMES = ("APPROVED", "DENIED", "NEEDS_INFO")
PATHWAY_RESULT = {"APPROVED": "MET", "DENIED": "NOT_MET", "NEEDS_INFO": "INSUFFICIENT_EVIDENCE"}
GATE_REASON = {"orderer": "administrative_orderer_not_eligible",
               "age": "administrative_age_not_eligible"}


def parse_tags(tags: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for t in tags:
        kind, _, value = t.partition(":")
        out[kind].append(value)
    return out


def load_specs(scenarios: Path = SCENARIOS) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(scenarios.glob("mri-*.json"))]


def tag_errors(spec: dict, req: dict) -> list[str]:
    """Problems with one spec's tags, including disagreement with its computed answer key."""
    cid, t = spec["case_id"], parse_tags(spec.get("tags", []))
    errors = [f"{cid}: unknown boundary {b!r}" for b in t["boundary"] if b not in req["boundaries"]]
    errors += [f"{cid}: unknown trap {x!r}" for x in t["trap"] if x not in req["traps"]]
    if len(t["outcome"]) != 1:
        return errors + [f"{cid}: needs exactly one outcome tag, has {len(t['outcome'])}"]
    outcome, exp = t["outcome"][0], spec.get("expected")
    if exp is None:  # unassigned (e.g. an author's PR): check the tags against the preview instead
        from data.generators.ground_truth import preview_expected

        try:
            exp = preview_expected(spec)
        except (ValueError, KeyError) as exc:
            return errors + [f"{cid}: cannot preview the answer key: {exc}"]
    if outcome != exp["expected_decision"]:
        errors.append(f"{cid}: tagged outcome:{outcome} but the answer key says "
                      f"{exp['expected_decision']}")
    for p in t["pathway"]:
        got, want = exp["criteria_results"][p], PATHWAY_RESULT[exp["expected_decision"]]
        if exp["denial_reason"] in GATE_REASON.values():
            continue  # a gate decided it; the pathway's own result is still reported, not judged here
        if got != want:
            errors.append(f"{cid}: tagged pathway:{p} on a {exp['expected_decision']} spec, but {p} "
                          f"is {got} (expected {want})")
    for g in t["gate"]:
        if exp["expected_decision"] == "DENIED" and exp["denial_reason"] != GATE_REASON[g]:
            errors.append(f"{cid}: tagged gate:{g} on a DENIED spec, but the denial reason is "
                          f"{exp['denial_reason']}")
        if exp["expected_decision"] != "DENIED" and exp["gates"][g] != "MET":
            errors.append(f"{cid}: tagged gate:{g} on a passing spec, but the {g} gate is not MET")
    return errors


def coverage(specs: list[dict], req: dict) -> dict:
    """Counts per tag family and the required combinations that have zero specs."""
    counts: dict[str, Counter] = defaultdict(Counter)
    pathway, gate, boundary, trap = (defaultdict(Counter) for _ in range(4))
    for s in specs:
        t = parse_tags(s.get("tags", []))
        outcome = t["outcome"][0] if len(t["outcome"]) == 1 else "?"
        counts["outcome"][outcome] += 1
        counts["split"][s["split"]] += 1
        for kind in ("source",):
            for v in t[kind]:
                counts[kind][v] += 1
        for p in t["pathway"]:
            pathway[p][outcome] += 1
        for g in t["gate"]:
            gate[g][outcome] += 1
        for b in t["boundary"]:
            boundary[b][outcome] += 1
        for x in t["trap"]:
            trap[x][outcome] += 1
            counts["trap_any"][outcome] += 1
    gaps = []
    for p, allowed in req["pathway_outcomes"].items():
        gaps += [f"pathway:{p} x outcome:{o}" for o in allowed if not pathway[p][o]]
    for g, allowed in req["gate_outcomes"].items():
        gaps += [f"gate:{g} x outcome:{o}" for o in allowed if not gate[g][o]]
    for b in req["boundaries"]:
        sides = [o for o in OUTCOMES if boundary[b][o]]
        if len(sides) < 2:
            have = f"only {sides[0]}" if sides else "no specs"
            gaps.append(f"boundary:{b} on both sides ({have})")
    gaps += [f"trap:{x} (no specs)" for x in req["traps"] if not sum(trap[x].values())]
    gaps += [f"any trap x outcome:{o}" for o in req["trap_outcomes"] if not counts["trap_any"][o]]
    gaps += [f"outcome:{o} (no specs)" for o in req["outcomes"] if not counts["outcome"][o]]
    total = len(specs)
    dev = counts["split"]["dev"] / total if total else 0.0
    lo, hi = req["dev_share"]["min"], req["dev_share"]["max"]
    if not lo <= dev <= hi:
        gaps.append(f"dev share {dev:.0%} outside {lo:.0%}-{hi:.0%}")
    return {"counts": counts, "pathway": pathway, "gate": gate, "boundary": boundary, "trap": trap,
            "gaps": gaps, "total": total, "dev_share": dev}


def render(cov: dict, req: dict, errors: list[str]) -> str:
    rows = [("ALL SPECS", cov["counts"]["outcome"])]
    rows += [(f"pathway:{p}", cov["pathway"][p]) for p in req["pathway_outcomes"]]
    rows += [(f"gate:{g}", cov["gate"][g]) for g in req["gate_outcomes"]]
    rows += [(f"boundary:{b}", cov["boundary"][b]) for b in req["boundaries"]]
    rows += [(f"trap:{x}", cov["trap"][x]) for x in req["traps"]]
    width = max(len(label) for label, _ in rows) + 2
    split = cov["counts"]["split"]
    header = (f"Specs: {cov['total']}  (dev {split['dev']}, test {split['test']}; "
              f"dev share {cov['dev_share']:.0%})")
    out = [header]
    out += ["", "  " + " " * width + "".join(f"{o:>12}" for o in OUTCOMES)]
    out += [f"  {label:{width}s}" + "".join(f"{cells[o] or '.':>12}" for o in OUTCOMES)
            for label, cells in rows]
    src = cov["counts"]["source"]
    out += ["", "  source: " + ", ".join(f"{k} {src[k]}" for k in ("fhir", "notes", "both"))]
    out += ["", f"Required combinations with zero specs: {len(cov['gaps'])}"]
    out += [f"  - {g}" for g in cov["gaps"]] or ["  (none)"]
    out += ["", f"Tag errors (tags vs answer key): {len(errors)}"]
    out += [f"  - {e}" for e in errors] or ["  (none)"]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scenarios", type=Path, default=SCENARIOS)
    ap.add_argument("--strict", action="store_true", help="exit 1 on any gap or tag error")
    args = ap.parse_args(argv)
    req = json.loads(REQUIREMENTS.read_text(encoding="utf-8"))
    specs = load_specs(args.scenarios)
    errors = [e for s in specs for e in tag_errors(s, req)]
    cov = coverage(specs, req)
    print(render(cov, req, errors))
    if errors:
        return 1
    return 1 if args.strict and cov["gaps"] else 0


if __name__ == "__main__":
    sys.exit(main())
