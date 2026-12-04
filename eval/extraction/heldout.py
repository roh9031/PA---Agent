"""The held-out run: the extractor on the test-split cases, reported as numbers only.

    python -m eval.extraction.heldout --max-calls 260 [--provider nvidia --model ...]

The dev evaluator (`eval.extraction.run`) refuses test-split cases, so nothing is ever tuned on
them. This runs once, at the end, for the honest headline: it reads each test case's bundle and
answer-key evidence like the dev evaluator, but it never prints, logs or saves note text, quotes,
fact text or any other content of a test note. Per case and in total it keeps only counts (gold
quotes and facts found, quote validity, made-up candidates, contradictions, FHIR evidence, notes
read / filtered / failed). The model's replies are cached apart from the dev cache, in
eval/runs/heldout-cache/ (gitignored): they quote test notes, so nobody on the extractor, drafter
or verifier side opens that folder.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from agent.extraction.chart import load_chart
from agent.extraction.extract import extract_chart
from agent.llm import client as llm
from eval.extraction import cases
from eval.extraction.match import score
from eval.extraction.run import RUNS, BudgetExceeded, CachingProvider

HELDOUT_CACHE = RUNS / "heldout-cache"


def test_cases() -> list[str]:
    """Every test-split case with committed notes (the spec is read for its split only)."""
    return [p.name for p in sorted(cases.NOTES.glob("mri-*"))
            if (cases.SCENARIOS / f"{p.name}.json").exists()
            and cases.split_of(p.name) == "test"]


def _test_only(case: str) -> None:
    if cases.split_of(case) != "test":
        raise ValueError(f"{case}: the held-out run reads test-split cases only")


def gold_notes(case: str) -> list[dict]:
    _test_only(case)
    out = []
    for p in sorted((cases.NOTES / case).glob("note-*.evidence.json")):
        m = json.loads(p.read_text(encoding="utf-8"))
        doc = "DocumentReference/" + m["slot"]["docref"].rsplit(":", 1)[-1]
        out.append({"doc_id": doc, "slot": m["slot"]["slot_id"],
                    "briefed": [f["id"] for f in m["facts"]],
                    "gold": [{"doc_id": doc, "kind": e["fact"], "quote": e["quote"],
                              "start": e["start"], "end": e["end"]} for e in m["evidence"]]})
    return out


def fhir_findings(case: str) -> list[dict]:
    _test_only(case)
    from datetime import date, timedelta
    spec = json.loads((cases.SCENARIOS / f"{case}.json").read_text(encoding="utf-8"))
    request = date.fromisoformat(spec["mri_request_date"])
    return [{"finding": f["finding"], "detail": f.get("detail"),
             "date": (request - timedelta(days=f["days_before_request"])).isoformat(),
             "fhir_only": f.get("documented_in") == ["fhir"]}
            for f in spec["findings"] if "fhir" in f.get("documented_in", [])]


def numbers(case: str, s: dict, run: dict) -> dict:
    """Only counts: nothing here comes from the text of a note."""
    f, fn = (int(x) for x in s["fact_recall"].split("/"))
    h, hn = (int(x) for x in s["fhir_recall"].split("/"))
    return {"case": case, "gold_quotes": s["gold_quotes"], "quotes_found": s["matched"],
            "gold_facts": fn, "facts_found": f, "quote_validity": s["quote_validity"],
            "rejected_quotes": s["rejected_quotes"], "made_up": len(s["made_up"]),
            "background_history": len(s.get("background_history", [])),
            "contradictions": len(s["contradictions"]), "fhir_found": h, "fhir_total": hn,
            "notes_read": run["notes_read"], "notes_filtered": len(run.get("notes_filtered", [])),
            "notes_failed": len(run["notes_failed"])}


def totals(rows: list[dict]) -> dict:
    keys = ("gold_quotes", "quotes_found", "gold_facts", "facts_found", "rejected_quotes",
            "made_up", "background_history", "contradictions", "fhir_found", "fhir_total",
            "notes_read", "notes_filtered", "notes_failed")
    t = {k: sum(r[k] for r in rows) for k in keys}
    t["cases"] = len(rows)
    return t


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-calls", type=int, required=True, help="real API calls allowed")
    ap.add_argument("--provider", default="nvidia")
    ap.add_argument("--model", default="minimaxai/minimax-m3.1-flash")
    args = ap.parse_args(argv)
    env = {**llm._env(None), "EXTRACTOR_PROVIDER": args.provider, "EXTRACTOR_MODEL": args.model}
    base = llm.LLMClient.for_step("extractor", env=env, temperature=0, max_tokens=8192)
    out_dir = RUNS / ("heldout-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    provider = CachingProvider(base.provider, HELDOUT_CACHE, args.max_calls, True,
                               out_dir / "progress.json")
    rows = []
    try:
        for case in test_cases():
            chart = load_chart(json.loads((cases.BUILT / f"{case}.json").read_text(encoding="utf-8")))
            client = llm.LLMClient("extractor", provider, base.model, temperature=0, max_tokens=8192)
            result = extract_chart(chart, client)
            rows.append(numbers(case, score(gold_notes(case), result, fhir_findings(case)),
                                result["run"]))
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "numbers.json").write_text(json.dumps({"rows": rows, "totals": totals(rows)},
                                                             indent=2) + "\n", encoding="utf-8")
            r = rows[-1]
            print(f"{case}: quotes {r['quotes_found']}/{r['gold_quotes']}, facts "
                  f"{r['facts_found']}/{r['gold_facts']}, made-up {r['made_up']}, contradictions "
                  f"{r['contradictions']}, notes {r['notes_read']} read / {r['notes_filtered']} "
                  f"filtered / {r['notes_failed']} failed", flush=True)
    except BudgetExceeded as e:
        print(f"stopped: {e}; {len(rows)} case(s) finished", file=sys.stderr)
    t = totals(rows)
    if rows:
        print(f"TOTAL {t['cases']} cases: quotes {t['quotes_found']}/{t['gold_quotes']} "
              f"({t['quotes_found'] / max(1, t['gold_quotes']):.1%}), facts {t['facts_found']}/"
              f"{t['gold_facts']}, made-up {t['made_up']}, contradictions {t['contradictions']}, "
              f"FHIR {t['fhir_found']}/{t['fhir_total']}; real calls {provider.real_calls}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
