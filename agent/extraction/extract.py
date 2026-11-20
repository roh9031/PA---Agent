"""Evidence extractor: one case's chart in, span-verified facts and coverage records out.

    python -m agent.extraction.extract data/synthea/built/mri-0001.json [--out result.json]

Reads only the bundle it is given (never data/scenarios/ or data/notes/; see chart.py). The model
comes from EXTRACTOR_PROVIDER / EXTRACTOR_MODEL (agent/llm/client.py). Output follows
schemas/extraction_result.schema.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent.extraction import notes as note_llm
from agent.extraction import structured
from agent.extraction.chart import Chart, load_chart
from agent.llm.client import LLMClient, LLMError, QuotaExhaustedError

EXTRACTOR_VERSION = "0.1"
# One coverage record each: `not_found` is an answer, a missing record is a bug (design s4).
REQUIRED_KINDS = ("symptom_onset", "symptom_course", "pain_character", "pain_score", "evaluation",
                  "medication_trial", "medication_response", "rehab_course",
                  "rehab_discharge_summary", "adl_interference", "activity_modification",
                  "red_flag", "order")
# a kind is also covered by facts of these kinds
COVERED_BY = {"rehab_course": ("rehab_course", "rehab_visit")}
FORBIDDEN_PARTS = (("data", "scenarios"), ("data", "notes"))


def extract_chart(chart: Chart, client: LLMClient, max_notes: int | None = None) -> dict:
    facts = structured.extract(chart)
    rejected: list[dict] = []
    read = [n for n in chart.notes if chart.in_window(n.date)]
    if max_notes is not None:
        read = read[-max_notes:]  # the most recent ones
    failed: list[dict] = []
    for note in read:
        try:
            found, bad = note_llm.extract_note(client, note)
        except LLMError as e:  # recorded, never silent: the note was not read
            if isinstance(e, QuotaExhaustedError):  # out of quota or budget: stop the run
                raise
            failed.append({"doc_id": note.ref, "error": str(e)[:200]})
            continue
        facts += found
        rejected += bad
    facts = [{"fact_id": f"F{i}", **f} for i, f in enumerate(facts, 1)]

    failed_ids = {f["doc_id"] for f in failed}
    searched_notes = [n.ref for n in read if n.ref not in failed_ids]
    coverage = []
    for kind in REQUIRED_KINDS:
        kinds = COVERED_BY.get(kind, (kind,))
        # a denied finding, or a planned treatment or evaluation (a referral, "consider PT", "to
        # eval"), is not evidence that it happened; the MRI order is planned by nature
        ids = [f["fact_id"] for f in facts if f["type"] in kinds
               and f["value"].get("present") is not False
               and (kind == "order" or f["value"].get("temporality") != "planned")]
        coverage.append({"kind": kind, "status": "found" if ids else "not_found", "fact_ids": ids,
                         "searched": searched_notes + ["structured resources"]})
    return {
        "patient_id": chart.patient_id,
        "order_date": chart.order_date.isoformat() if chart.order_date else None,
        "facts": facts, "coverage": coverage, "rejected": rejected,
        "run": {"extractor_version": EXTRACTOR_VERSION, "provider": client.provider.name,
                "model": client.model, "prompt_version": note_llm.PROMPT_VERSION,
                "prompt_sha256": note_llm.PROMPT_SHA256,
                "calls": [c.as_dict() for c in client.calls],
                "notes_read": len(read) - len(failed), "notes_failed": failed,
                "notes_skipped": len(chart.notes) - len(read)},
    }


def check_path(path: Path) -> None:
    parts = [p.lower() for p in path.resolve().parts]
    for a, b in FORBIDDEN_PARTS:
        if any(parts[i] == a and parts[i + 1] == b for i in range(len(parts) - 1)):
            raise SystemExit(f"refusing to read {path}: the extractor never reads {a}/{b}/")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("bundle", type=Path, help="a FHIR bundle (e.g. data/synthea/built/<case>.json)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--max-notes", type=int, help="read at most this many (most recent) notes")
    args = ap.parse_args(argv)
    check_path(args.bundle)
    chart = load_chart(json.loads(args.bundle.read_text(encoding="utf-8")))
    result = extract_chart(chart, LLMClient.for_step("extractor", temperature=0),
                           max_notes=args.max_notes)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    print(f"{len(result['facts'])} facts, {len(result['rejected'])} rejected quotes, "
          f"{result['run']['notes_read']} notes read", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
