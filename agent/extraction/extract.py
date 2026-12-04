"""Evidence extractor: one case's chart in, span-verified facts and coverage records out.

    python -m agent.extraction.extract data/synthea/built/mri-0001.json [--out result.json]

Reads only the bundle it is given (never data/scenarios/ or data/notes/; see chart.py). The model
comes from EXTRACTOR_PROVIDER / EXTRACTOR_MODEL (agent/llm/client.py). Output follows
schemas/extraction_result.schema.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

from agent.deid.gateway import Deidentifier, with_deid
from agent.extraction import notes as note_llm
from agent.extraction import structured
from agent.extraction.chart import Chart, load_chart
from agent.llm.client import LLMClient, LLMError, QuotaExhaustedError

EXTRACTOR_VERSION = "0.3.1"
# 0.2: verified values, incomplete coverage, documents, window to as_of
# 0.3: note prefilter, de-id gateway, initial-evaluation rehab visits, PMH history marked
# 0.3.1: prefilter also keeps notes with criterion 2-10 wording; one derived visit per note at most
# One coverage record each: `not_found` is an answer, a missing record is a bug (design s4).
REQUIRED_KINDS = ("symptom_onset", "symptom_course", "pain_character", "pain_score", "evaluation",
                  "medication_trial", "medication_response", "rehab_course",
                  "rehab_discharge_summary", "adl_interference", "activity_modification",
                  "red_flag", "order")
# a kind is also covered by facts of these kinds
COVERED_BY = {"rehab_course": ("rehab_course", "rehab_visit")}
FORBIDDEN_PARTS = (("data", "scenarios"), ("data", "notes"))


def extract_chart(chart: Chart, client: LLMClient, max_notes: int | None = None,
                  prefilter: bool = True, deid: bool = True) -> dict:
    """prefilter: skip in-window notes with neither back-pain nor criterion 2-10 wording
    (notes.relevant), listed in run.notes_filtered. deid: every model call goes through the
    de-identification gateway (agent/deid): the patient's identifiers are replaced before a
    prompt leaves and restored in the reply, so quotes still verify against the real note."""
    if max_notes is not None and max_notes < 1:
        raise ValueError("max_notes must be at least 1")
    if deid:
        patient = chart.resources.get(chart.patient_id) or {}
        client = with_deid(client, Deidentifier.from_chart(patient, chart.of_type("Coverage")))
    facts = structured.extract(chart)
    rejected: list[dict] = []
    value_dropped: list[dict] = []
    in_window = [n for n in chart.notes if chart.in_window(n.date)]
    filtered = [n.ref for n in in_window if prefilter and not note_llm.relevant(n)]
    candidates = [n for n in in_window if n.ref not in filtered]
    read = candidates[-max_notes:] if max_notes is not None else candidates  # the most recent
    failed: list[dict] = []
    for note in read:
        try:
            found, bad, dropped = note_llm.extract_note(client, note)
        except LLMError as e:  # recorded, never silent: the note was not read
            if isinstance(e, QuotaExhaustedError):  # out of quota or budget: stop the run
                raise
            failed.append({"doc_id": note.ref, "error": str(e)[:200]})
            continue
        facts += found
        rejected += bad
        value_dropped += dropped
    facts = [{"fact_id": f"F{i}", **f} for i, f in enumerate(facts, 1)]

    failed_ids = {f["doc_id"] for f in failed}
    searched_notes = [n.ref for n in read if n.ref not in failed_ids]
    read_ids = set(searched_notes)
    # failed or cut by max_notes; a note the prefilter skipped was read by code and found to carry
    # no back-pain or criterion wording (history and red flags included), so it does not make
    # absence incomplete
    unread = [n.ref for n in candidates if n.ref not in read_ids]
    coverage = []
    for kind in REQUIRED_KINDS:
        kinds = COVERED_BY.get(kind, (kind,))
        # a denied finding, a family member's condition, or a planned treatment or evaluation (a
        # referral, "consider PT", "to eval") is not evidence that it happened to the patient;
        # the MRI order is planned by nature
        ids = [f["fact_id"] for f in facts if f["type"] in kinds
               and f["value"].get("present") is not False
               and f["value"].get("subject") != "family"
               and (kind == "order" or f["value"].get("temporality") != "planned")]
        # not_found is only an answer when every in-window note was read; otherwise "incomplete"
        status = "found" if ids else ("incomplete" if unread else "not_found")
        coverage.append({"kind": kind, "status": status, "fact_ids": ids,
                         "searched": searched_notes + ["structured resources"],
                         **({"unread": unread} if unread and not ids else {})})
    return {
        "patient_id": chart.patient_id,
        "order_date": chart.order_date.isoformat() if chart.order_date else None,
        "as_of": chart.window_end.isoformat() if chart.window_end else None,
        "facts": facts, "coverage": coverage, "rejected": rejected,
        "value_dropped": value_dropped, "documents": documents(chart, read_ids),
        "run": {"extractor_version": EXTRACTOR_VERSION, "provider": client.provider.name,
                "model": client.model, "prompt_version": note_llm.PROMPT_VERSION,
                "prompt_sha256": note_llm.PROMPT_SHA256,
                "calls": [c.as_dict() for c in client.calls],
                "notes_read": len(read) - len(failed), "notes_failed": failed,
                "notes_unread": unread, "notes_filtered": filtered,
                "notes_skipped": len(chart.notes) - len(in_window), "deid": deid},
    }


def documents(chart: Chart, read_ids: set[str]) -> list[dict]:
    """Every note in the chart, so a citation can name its document ("orthopedic consult
    05/05/26, Dr X, MD") and a verifier can re-fetch the text from the EHR and check it is the
    text that was read (text_sha256 of the decoded UTF-8 text the char offsets index)."""
    return [{"doc_id": n.ref, "date": n.date.isoformat() if n.date else None, "type": n.type,
             "title": n.title, "author": n.author, "credential": n.credential,
             "specialty": n.specialty, "service": n.service,
             "text_sha256": hashlib.sha256(n.text.encode("utf-8")).hexdigest(),
             "read": n.ref in read_ids} for n in chart.notes]


def check_path(path: Path) -> None:
    parts = [p.lower() for p in path.resolve().parts]
    for a, b in FORBIDDEN_PARTS:
        if any(parts[i] == a and parts[i + 1] == b for i in range(len(parts) - 1)):
            raise SystemExit(f"refusing to read {path}: the extractor never reads {a}/{b}/")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("bundle", type=Path, help="a FHIR bundle (e.g. data/synthea/built/<case>.json)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--max-notes", type=int, help="read at most this many (most recent) notes; "
                    "the rest are reported unread and coverage becomes incomplete")
    ap.add_argument("--as-of", help="the PA submission date (YYYY-MM-DD); default: the latest "
                    "clinical date in the chart")
    args = ap.parse_args(argv)
    check_path(args.bundle)
    as_of = date.fromisoformat(args.as_of) if args.as_of else None
    chart = load_chart(json.loads(args.bundle.read_text(encoding="utf-8")), as_of=as_of)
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
