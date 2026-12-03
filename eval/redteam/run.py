"""Catch-rate report: inject errors into verified letters and count what the verifier catches.

    python -m eval.redteam.run eval/redteam/cases/*.json [--json report.json] [--misses]

Each case file is a base case (see inject.py): a letter that passes verification, with the facts,
documents, criteria, decision and coverage it was verified against. A mutant is caught when the
deterministic verifier fails it. Rates are reported overall, per layer the error is meant for
("code" errors the deterministic verifier must catch; "llm" errors are the verifier LLM's job) and
per error type; every miss is listed so the next layer knows what it must catch.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from agent.verification.deterministic.verify import verify_letter
from eval.redteam.inject import mutants


def verify(case: dict):
    return verify_letter(case["letter"], case["facts"], case["documents"],
                         criteria=case.get("criteria"), decision=case.get("decision"),
                         coverage=case.get("coverage"), denial_reason=case.get("denial_reason"),
                         gates=case.get("gates"), document_index=case.get("document_index"))


def score(cases: list[dict]) -> dict:
    rows = []
    for base in cases:
        baseline = verify(base)
        if not baseline.passed:
            raise ValueError(f"{base['case']}: the base letter must pass verification first: "
                             f"{[p.as_dict() for p in baseline.problems]}")
        for m in mutants(base):
            result = verify(m.case)
            rows.append({"case": base["case"], "error_type": m.error_type, "layer": m.layer,
                         "change": m.change, "caught": not result.passed,
                         "checks": sorted({p.check for p in result.problems})})
    return summarize(rows)


def _rate(rows: list[dict]) -> dict:
    caught = sum(r["caught"] for r in rows)
    return {"caught": caught, "total": len(rows),
            "rate": round(caught / len(rows), 3) if rows else None}


def summarize(rows: list[dict]) -> dict:
    by_type, by_layer = defaultdict(list), defaultdict(list)
    for r in rows:
        by_type[r["error_type"]].append(r)
        by_layer[r["layer"]].append(r)
    return {"overall": _rate(rows),
            "by_layer": {k: _rate(v) for k, v in sorted(by_layer.items())},
            "by_type": {k: {**_rate(v), "layer": v[0]["layer"],
                            "caught_by": sorted({c for r in v for c in r["checks"]})}
                        for k, v in sorted(by_type.items())},
            "misses": [r for r in rows if not r["caught"]],
            "rows": rows}


def render(report: dict, show_misses: bool) -> str:
    o, out = report["overall"], []
    out.append(f"Deterministic verifier: caught {o['caught']}/{o['total']} injected errors "
               f"({o['rate']:.0%})")
    for layer, r in report["by_layer"].items():
        meant = "the deterministic verifier's job" if layer == "code" else "for the verifier LLM"
        out.append(f"  {layer:5} errors ({meant}): {r['caught']}/{r['total']} ({r['rate']:.0%})")
    out.append("\nBy error type:")
    for t, r in report["by_type"].items():
        out.append(f"  {t:26} {r['layer']:5} {r['caught']:3}/{r['total']:<3} ({r['rate']:.0%})"
                   f"  caught by: {', '.join(r['caught_by']) or '-'}")
    if show_misses and report["misses"]:
        out.append("\nMissed:")
        for r in report["misses"]:
            out.append(f"  [{r['layer']}] {r['case']} {r['error_type']}: {r['change']}")
    return "\n".join(out)


def load(paths: list[Path]) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="+", type=Path, help="base case JSON files")
    ap.add_argument("--json", type=Path, help="write the full report here")
    ap.add_argument("--misses", action="store_true", help="list every missed error")
    args = ap.parse_args(argv)
    report = score(load(args.cases))
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(render(report, args.misses))
    return 0


if __name__ == "__main__":
    sys.exit(main())

