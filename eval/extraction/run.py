"""Run the evidence extractor on dev cases and score it against the gold (credit-aware).

    python -m eval.extraction.run mri-0001 mri-0104            # iterate on 1-2 dev cases
    python -m eval.extraction.run --all-dev --max-calls 120    # milestone run
    python -m eval.extraction.run mri-0001 --dry-run           # oracle model, no API calls

Real calls go through the step's configured client (EXTRACTOR_PROVIDER / EXTRACTOR_MODEL, or
--provider/--model) wrapped in an on-disk response cache (eval/runs/cache/, gitignored): re-running
after a code-only change costs nothing. --max-calls aborts before the budget is overspent.
Results are saved as the run goes (report.json after every finished case, progress.json after every
real call), so a run stopped part-way still shows what it spent and finished; a rerun serves the
finished notes from the cache.
--dry-run answers every note with its own gold quotes (an oracle), to test the pipeline and the
metrics at zero cost. Test-split cases are refused (cases.require_dev).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

from agent.extraction.chart import load_chart
from agent.extraction.extract import extract_chart
from agent.llm import client as llm
from eval.extraction import cases
from eval.extraction.match import score

RUNS = cases.ROOT / "eval" / "runs"


class BudgetExceeded(llm.QuotaExhaustedError):
    """The run's --max-calls budget would be exceeded (stops the run like an exhausted quota)."""


class CachingProvider(llm.Provider):
    """Wraps a provider: answers from eval/runs/cache when the same request was made before, and
    counts real calls against a budget."""

    def __init__(self, inner: llm.Provider, cache_dir: Path, max_calls: int | None,
                 use_cache: bool = True, progress: Path | None = None):
        self.inner, self.cache_dir, self.max_calls, self.use_cache = (inner, cache_dir, max_calls,
                                                                      use_cache)
        self.name = inner.name
        self.real_calls = self.cache_hits = 0
        self.errors: list[str] = []  # failed real calls (each retry counts against the budget)
        self.progress = progress  # rewritten after every real call, so a stopped run shows its spend

    def _save_progress(self) -> None:
        if self.progress is None:
            return
        self.progress.parent.mkdir(parents=True, exist_ok=True)
        self.progress.write_text(json.dumps({
            "real_calls": self.real_calls, "max_calls": self.max_calls,
            "cache_hits": self.cache_hits, "failed_calls": len(self.errors),
            "errors": self.errors}, indent=2) + "\n", encoding="utf-8")

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        key = hashlib.sha256(json.dumps([self.inner.name, model, system, prompt, schema,
                                         temperature, max_tokens]).encode()).hexdigest()
        path = self.cache_dir / f"{key}.json"
        if self.use_cache and path.exists():
            self.cache_hits += 1
            return llm.Response(**json.loads(path.read_text(encoding="utf-8")))
        if self.max_calls is not None and self.real_calls >= self.max_calls:
            raise BudgetExceeded(f"--max-calls {self.max_calls} reached")
        self.real_calls += 1
        try:
            resp = self.inner.complete(model, system, prompt, schema, temperature=temperature,
                                       max_tokens=max_tokens)
        except llm.LLMError as e:
            self.errors.append(f"{type(e).__name__}: {str(e)[:200]}")
            self._save_progress()
            raise
        if _is_json_object(resp.text):  # a truncated or non-JSON reply is never cached, so a
            self.cache_dir.mkdir(parents=True, exist_ok=True)  # rerun asks the model again
            path.write_text(json.dumps(resp.__dict__), encoding="utf-8")
        self._save_progress()
        return resp


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except (json.JSONDecodeError, TypeError):
        return False


def oracle(gold_notes: list[dict]) -> llm.FakeProvider:
    """A fake model that answers each note with the gold quotes found in its text."""
    from eval.extraction.match import GOLD_TYPES, gold_kind
    quotes = [g for n in gold_notes for g in n["gold"]]

    def reply(system, prompt, schema):
        facts = []
        for g in quotes:
            if g["quote"] in prompt:
                kind = min(GOLD_TYPES.get(gold_kind(g["kind"]), {"symptom_onset"}))
                facts.append({"kind": kind, "quote": g["quote"], "present": True,
                              "subject": "patient", "temporality": "current", "text": g["kind"],
                              "number": None, "unit": None, "date": None, "drug": None,
                              "response": None, "count": None, "specialty": None, "side": None})
        return {"facts": facts}
    return llm.FakeProvider(reply)


def run_case(case: str, client: llm.LLMClient) -> dict:
    cases.require_dev(case)
    chart = load_chart(cases.bundle(case))
    result = extract_chart(chart, client)
    return {"case": case, "result": result,
            "score": score(cases.gold_notes(case), result, cases.fhir_findings(case))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="*")
    ap.add_argument("--all-dev", action="store_true", help="every dev case with notes (milestone)")
    ap.add_argument("--dry-run", action="store_true", help="oracle model, no API calls")
    ap.add_argument("--max-calls", type=int, default=20, help="real API calls allowed (default 20)")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    args = ap.parse_args(argv)
    todo = cases.dev_cases() if args.all_dev else args.cases
    if not todo:
        ap.error("name dev cases or pass --all-dev")
    for c in todo:
        cases.require_dev(c)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = RUNS / stamp
    reports = []
    base = None
    if not args.dry_run:
        env = {**llm._env(None)}
        if args.provider:
            env["EXTRACTOR_PROVIDER"] = args.provider
        if args.model:
            env["EXTRACTOR_MODEL"] = args.model
        base = llm.LLMClient.for_step("extractor", env=env, temperature=0, max_tokens=8192)
        base.provider = CachingProvider(base.provider, RUNS / "cache", args.max_calls,
                                        not args.no_cache, out_dir / "progress.json")
    try:
        for c in todo:
            if args.dry_run:
                client = llm.LLMClient("extractor", oracle(cases.gold_notes(c)), "oracle")
            else:
                client = llm.LLMClient("extractor", base.provider, base.model,
                                       temperature=0, max_tokens=8192)
            reports.append(run_case(c, client))
            save_report(out_dir, reports)  # a run stopped part-way keeps its finished cases
            print_case(reports[-1])
    except BudgetExceeded as e:
        print(f"stopped: {e}; {len(reports)} case(s) finished", file=sys.stderr)
    save_report(out_dir, reports)
    if base is not None:
        print(f"real API calls {base.provider.real_calls}, cache hits {base.provider.cache_hits}; "
              f"report {out_dir / 'report.json'}")
        for err in base.provider.errors:
            print(f"  failed call: {err}")
    else:
        print(f"report {out_dir / 'report.json'}")
    return 0


def save_report(out_dir: Path, reports: list[dict]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(reports, indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8")


def print_case(r: dict) -> None:
    s, run = r["score"], r["result"]["run"]
    tokens = sum((c.get("input_tokens") or 0) + (c.get("output_tokens") or 0) for c in run["calls"])
    print(f"{r['case']}: recall {s['matched']}/{s['gold_quotes']} ({s['recall']}), facts "
          f"{s['fact_recall']} (never found: {', '.join(s['facts_never_found']) or 'none'}), quote "
          f"validity {s['quote_validity']}, rejected {s['rejected_quotes']}, made-up "
          f"{len(s['made_up'])}, contradictions {len(s['contradictions'])}, red flags typed "
          f"as exam {len(s['findings_typed_as_exam'])}, review "
          f"{len(s['unmatched_claims_for_review'])}, FHIR {s['fhir_recall']}, notes "
          f"{run['notes_read']} read / {run['notes_skipped']} skipped / "
          f"{len(run['notes_failed'])} failed, {len(run['calls'])} calls, {tokens} tokens")
    for nf in run["notes_failed"]:
        print(f"  note failed: {nf['doc_id']}: {nf['error']}")
    sys.stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
