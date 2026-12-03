"""Catch-rate report: inject errors into verified letters and count what the verifier catches.

    python -m eval.redteam.run eval/redteam/cases/*.json [--misses] [--json report.json]
    python -m eval.redteam.run CASES --llm [--provider nvidia --model ...] [--max-calls N]

Each case file is a base case (see inject.py): a letter that passes verification, with the facts,
documents, criteria, decision and coverage it was verified against. A mutant is caught when the
deterministic verifier fails it, or (with --llm) when the verifier LLM then flags it; the LLM is
only asked about mutants code missed, and about each unchanged base letter, where any objection is
a false alarm. Rates are reported overall, per layer the error is meant for ("code" errors the
deterministic verifier must catch; "llm" errors are the verifier LLM's job) and per error type;
every miss is listed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from agent.llm import client as llm
from agent.verification.deterministic.verify import verify_letter
from agent.verification.llm.reviewer import review_letter
from eval.redteam.inject import mutants


class BudgetExceeded(RuntimeError):
    pass


def verify(case: dict):
    return verify_letter(case["letter"], case["facts"], case["documents"],
                         criteria=case.get("criteria"), decision=case.get("decision"),
                         coverage=case.get("coverage"), denial_reason=case.get("denial_reason"),
                         gates=case.get("gates"), document_index=case.get("document_index"))


def score(cases: list[dict], reviewer: llm.LLMClient | None = None,
          max_calls: int | None = None) -> dict:
    rows, false_alarms, unusable = [], [], 0

    def ask(case: dict):
        if max_calls is not None and len(reviewer.calls) >= max_calls:
            raise BudgetExceeded(f"--max-calls {max_calls} reached")
        return review_letter(reviewer, case["letter"], case["facts"])

    for base in cases:
        baseline = verify(base)
        if not baseline.passed:
            raise ValueError(f"{base['case']}: the base letter must pass verification first: "
                             f"{[p.as_dict() for p in baseline.problems]}")
        if reviewer is not None:
            r = ask(base)
            if r.passed is False:
                false_alarms += [{"case": base["case"], **p} for p in r.problems]
        for m in mutants(base):
            result = verify(m.case)
            row = {"case": base["case"], "error_type": m.error_type, "layer": m.layer,
                   "change": m.change, "caught": not result.passed,
                   "caught_by": "code" if not result.passed else None,
                   "checks": sorted({p.check for p in result.problems})}
            if reviewer is not None and result.passed:
                r = ask(m.case)
                if r.passed is None:
                    unusable += 1
                    row["llm_note"] = "; ".join(r.notes)
                elif r.passed is False:
                    row.update(caught=True, caught_by="llm",
                               llm_issue="; ".join(p["issue"] for p in r.problems))
            rows.append(row)
    report = summarize(rows)
    if reviewer is not None:
        report["llm"] = {"model": reviewer.model, "calls": len(reviewer.calls),
                         "false_alarms_on_base_letters": false_alarms,
                         "unusable_replies": unusable}
    return report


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
                            "caught_by": sorted({c for r in v for c in r["checks"]}
                                                | ({"verifier LLM"} if any(
                                                    r["caught_by"] == "llm" for r in v) else set()))}
                        for k, v in sorted(by_type.items())},
            "misses": [r for r in rows if not r["caught"]],
            "rows": rows}


def render(report: dict, show_misses: bool) -> str:
    o, out = report["overall"], []
    who = "Deterministic verifier" + (" + verifier LLM" if "llm" in report else "")
    out.append(f"{who}: caught {o['caught']}/{o['total']} injected errors ({o['rate']:.0%})")
    for layer, r in report["by_layer"].items():
        meant = "the deterministic verifier's job" if layer == "code" else "for the verifier LLM"
        out.append(f"  {layer:5} errors ({meant}): {r['caught']}/{r['total']} ({r['rate']:.0%})")
    if "llm" in report:
        info = report["llm"]
        out.append(f"  verifier LLM {info['model']}: {info['calls']} calls, "
                   f"{len(info['false_alarms_on_base_letters'])} false alarm(s) on correct "
                   f"letters, {info['unusable_replies']} unusable repl(ies)")
        for fa in info["false_alarms_on_base_letters"]:
            out.append(f"    false alarm {fa['case']} line {fa['line']}: {fa['issue']}")
    out.append("\nBy error type:")
    for t, r in report["by_type"].items():
        out.append(f"  {t:26} {r['layer']:5} {r['caught']:3}/{r['total']:<3} ({r['rate']:.0%})"
                   f"  caught by: {', '.join(r['caught_by']) or '-'}")
    if show_misses and report["misses"]:
        out.append("\nMissed:")
        for r in report["misses"]:
            note = f" ({r['llm_note']})" if r.get("llm_note") else ""
            out.append(f"  [{r['layer']}] {r['case']} {r['error_type']}: {r['change']}{note}")
    return "\n".join(out)


def load(paths: list[Path]) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="+", type=Path, help="base case JSON files")
    ap.add_argument("--json", type=Path, help="write the full report here")
    ap.add_argument("--misses", action="store_true", help="list every missed error")
    ap.add_argument("--llm", action="store_true",
                    help="also ask the verifier LLM (VERIFIER_PROVIDER / VERIFIER_MODEL)")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--max-calls", type=int, default=40, help="verifier LLM calls allowed")
    args = ap.parse_args(argv)
    reviewer = None
    if args.llm:
        env = dict(llm._env(None))
        if args.provider:
            env["VERIFIER_PROVIDER"] = args.provider
        if args.model:
            env["VERIFIER_MODEL"] = args.model
        reviewer = llm.LLMClient.for_step("verifier", env=env, temperature=0, max_tokens=16000)
    try:
        report = score(load(args.cases), reviewer, args.max_calls)
    except BudgetExceeded as e:
        print(f"stopped: {e}", file=sys.stderr)
        return 2
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(render(report, args.misses))
    return 0


if __name__ == "__main__":
    sys.exit(main())
