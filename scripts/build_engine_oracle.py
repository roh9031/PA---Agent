"""Build the policy engine's dev-case fixtures: the facts a correct extractor would emit for each dev
case, so the engine and the rulebook can be checked against the answer key before the extractor's own
output exists.

- Structured facts come from the extractor's own structured path (no LLM), run on the built bundle
  from a checkout of the `extractor` branch (see below).
- Note facts are the gold evidence quotes in data/notes/<case>/note-N.evidence.json, typed and valued
  from the spec as a perfect note reader would (the quote is the fact's text, so the rulebook's word
  lists still have to recognise real note wording).

This is an oracle, an upper bound: it tests the rulebook and the engine, never the extractor, and it
is evaluation-side only (the engine never reads a spec). Dev split only: a test-split case is refused,
and test-split notes are never opened. Writes data/engine_oracle/<case>.json (gitignored: part of
each file comes from the built bundles, which are never committed), which tests/test_engine_oracle.py
checks against each spec's `expected`; that test skips when the files are absent, as in CI.
Rebuild them after a new data release or a change to the extractor's structured path.

Usage:
    git worktree add --detach /tmp/extractor origin/extractor
    cd /tmp/extractor && PYTHONPATH=. python - <<'EOF'
    import json, pathlib
    from agent.extraction.chart import load_chart
    from agent.extraction import structured
    built, out = pathlib.Path("<repo>/data/synthea/built"), pathlib.Path("/tmp/structured")
    out.mkdir(exist_ok=True)
    for p in sorted(built.glob("mri-*.json")):
        facts = structured.extract(load_chart(json.loads(p.read_text())))
        for i, f in enumerate(facts, 1):
            f["fact_id"] = f"S{i}"
        (out / p.name).write_text(json.dumps({"facts": facts}))
    EOF
    python scripts/build_engine_oracle.py --structured /tmp/structured [case ...]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from data.generators.fhir_builder import SPECIALTY_TEXT

SPECS = ROOT / "data" / "scenarios"
NOTES = ROOT / "data" / "notes"
BUILT = ROOT / "data" / "synthea" / "built"
OUT = ROOT / "data" / "engine_oracle"

# The extractor's fact type for each spec finding a note states (its KINDS in
# agent/extraction/notes.py on the extractor branch).
FINDING_TYPE = {
    **dict.fromkeys(["urinary_urgency_frequency_retention_or_overflow", "urinary_symptoms_non_neurologic",
                     "fecal_incontinence", "spasticity", "sensory_loss_severe_persistent_or_progressive",
                     "muscle_weakness", "asymmetric_reflexes", "clonus", "pathologic_reflexes",
                     "gait_abnormality", "antalgic_gait", "cauda_equina_syndrome", "saddle_anesthesia",
                     "suspected_malignancy", "unexplained_weight_loss", "weight_loss_explained",
                     "suspected_inflammatory_process", "suspected_demyelinating_process",
                     "suspected_spinal_infection", "fever", "significant_new_postop_symptoms",
                     "postop_complication_affecting_adls", "neurogenic_claudication",
                     "pain_worse_standing_or_extension", "wide_based_gait_or_abnormal_romberg"],
                    "red_flag"),
    **dict.fromkeys(["cancer_history", "immunosuppression", "iv_drug_use_or_other_infection_source",
                     "pagets_disease"], "history"),
    **dict.fromkeys(["positive_bone_scan_or_suspicious_lesion", "radiologic_spondylolysis_or_spondylolisthesis",
                     "radiologic_spinal_stenosis", "hardware_failure_concern", "spinal_cyst_or_mass",
                     "schmorls_node_followup"], "imaging"),
    **dict.fromkeys(["recent_spinal_surgery", "recent_invasive_procedure", "prior_lumbar_surgery"],
                    "procedure"),
    "lumbar_trauma": "injury",
    "elevated_esr": "lab",
}
CHART_TYPE = {"labs": "lab", "vitals": "vital", "imaging": "imaging", "history": "history",
              "procedures": "procedure", "injuries": "injury", "background_meds": "medication_trial"}


class Oracle:
    def __init__(self, spec: dict):
        self.spec = spec
        self.request = date.fromisoformat(spec["mri_request_date"])

    def ago(self, days: int) -> str:
        return (self.request - timedelta(days=days)).isoformat()

    def finding(self, f: dict, present=True) -> dict:
        value = {"present": present, "date": self.ago(f["days_before_request"])}
        if f.get("value") is not None:
            value["number"] = f["value"]
        if FINDING_TYPE[f["finding"]] == "imaging":
            value["conclusion"] = None  # filled with the quote below
        return {"type": FINDING_TYPE[f["finding"]], "value": value}

    def fact(self, key: str) -> dict | None:
        """The fact a perfect note reader emits for one gold evidence key; None for the order (the
        structured path has it)."""
        spec, parts = self.spec, key.split(":")
        kind = parts[0]
        if kind == "onset":
            return {"type": "symptom_onset",
                    "value": {"date": self.ago(spec["episode"]["onset_days_before_request"])}}
        if kind in ("pain_character", "symptom_course", "activity_modification"):
            return {"type": kind, "value": {}}
        if kind == "adl":
            return {"type": "adl_interference", "value": {}}
        if kind == "pain_score":
            day = parts[1]
            score = next(p["score"] for p in spec["episode"]["pain_scores"]
                         if self.ago(p["days_before_request"]) == day)
            return {"type": "pain_score", "value": {"number": score, "date": day}}
        if kind == "evaluation":
            return {"type": "evaluation", "value": {"date": parts[1],
                                                    "specialty": SPECIALTY_TEXT[parts[2]]}}
        if kind == "medication":
            trial = spec["medication_trials"][int(parts[1])]
            if len(parts) > 2 and parts[2] == "outcome":
                return {"type": "medication_response",
                        "value": {"response": trial["outcome"], "drug": trial["name"]}}
            return {"type": "medication_trial",
                    "value": {"drug": trial["name"], "temporality": "current",
                              "date": self.ago(trial["start_days_before_request"])}}
        if kind == "rehab":
            course = spec["rehab_courses"][int(parts[1])]
            sub = parts[2]
            if sub == "visits":
                return {"type": "rehab_course", "value": {"count": len(course["visits_days_before_request"])}}
            if sub == "visit":
                return {"type": "rehab_visit", "value": {"date": parts[3]}}
            if sub == "discharge_summary":
                return {"type": "rehab_discharge_summary", "value": {}}
            if sub == "plan":
                return {"type": "rehab_course", "value": {"temporality": "planned"}}
            return {"type": "rehab_course", "value": {}}  # outcome
        if kind == "finding":
            return self.finding(spec["findings"][int(parts[1])])
        if kind == "chart":
            item = spec["chart_data"][parts[1]][int(parts[2])]
            return self.chart_fact(parts[1], item)
        if kind == "conflict":
            return self.conflict(spec["documentation"]["conflicts"][int(parts[1])], int(parts[2]))
        if kind == "mri_order":
            return None
        raise ValueError(f"{spec['case_id']}: no oracle for gold key {key!r}")

    def chart_fact(self, kind: str, item: dict) -> dict:
        value: dict = {}
        days = item.get("days_before_request", item.get("onset_days_before_request",
                                                        item.get("start_days_before_request")))
        if days is not None:
            value["date"] = self.ago(days)
        if kind == "labs":
            value |= {"test": item["test"].upper(), "number": item["value"]}
        elif kind == "vitals" and item.get("vital") == "body_temperature":
            value |= {"test": "temperature", "number": item["value"], "unit": "C"}
        elif kind == "history":
            resolved = item.get("resolved_days_before_request") is not None
            value["temporality"] = "historical" if resolved else "current"
        elif kind == "background_meds":
            ended = item.get("end_days_before_request") is not None
            value |= {"drug": item["name"], "temporality": "historical" if ended else "current",
                      "status": "completed" if ended else "active"}
        return {"type": CHART_TYPE[kind], "value": value}

    def conflict(self, c: dict, which: int) -> dict:
        v = c["values"][which] if "values" in c else None
        if c["fact"] == "onset_days_before_request":
            return {"type": "symptom_onset", "value": {"date": self.ago(v)}}
        if c["fact"] == "rehab_visit_count":
            return {"type": "rehab_course", "value": {"count": v}}
        if c["fact"] == "rehab_visits_unquantified":
            return {"type": "rehab_course", "value": {}}
        if c["fact"] == "medication_outcome":
            trial = self.spec["medication_trials"][c["trial"]]
            return {"type": "medication_response", "value": {"response": v, "drug": trial["name"]}}
        if c["fact"] == "finding_present":
            f = next(f for f in self.spec["findings"] if f["finding"] == c["finding"])
            return self.finding(f, present=v)
        raise ValueError(f"no oracle for conflict {c['fact']!r}")

    def note_facts(self) -> list[dict]:
        facts = []
        paths = sorted((NOTES / self.spec["case_id"]).glob("note-*.evidence.json"),
                       key=lambda p: int(p.name.split("-")[1].split(".")[0]))
        for path in paths:
            ev = json.loads(path.read_text(encoding="utf-8"))
            slot = ev["slot"]
            for i, e in enumerate(ev["evidence"]):
                fact = self.fact(e["fact"])
                if fact is None:
                    continue
                value = {"text": e["quote"], **fact["value"], "date_of_note": slot["date"]}
                if "conclusion" in value:
                    value["conclusion"] = e["quote"]
                facts.append({"fact_id": f"N{slot['index']}.{i}", "type": fact["type"], "value": value,
                              "source": {"kind": "note", "doc_id": slot["docref"],
                                         "char_start": e["start"], "char_end": e["end"]},
                              "quote": e["quote"], "gold": e["fact"]})
        return facts


def birth_date(case_id: str) -> str:
    bundle = json.loads((BUILT / f"{case_id}.json").read_text(encoding="utf-8"))
    return next(e["resource"]["birthDate"] for e in bundle["entry"]
                if e["resource"]["resourceType"] == "Patient")


def build(case_id: str, structured_dir: Path) -> dict:
    spec = json.loads((SPECS / f"{case_id}.json").read_text(encoding="utf-8"))
    if spec["split"] != "dev":
        raise SystemExit(f"{case_id} is a {spec['split']} case: the oracle is for dev cases only")
    structured = json.loads((structured_dir / f"{case_id}.json").read_text(encoding="utf-8"))["facts"]
    return {"case_id": case_id, "request_date": spec["mri_request_date"],
            "chart": {"Patient.birthDate": birth_date(case_id)},
            "facts": [*structured, *Oracle(spec).note_facts()]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--structured", type=Path, required=True,
                        help="the extractor's structured facts per case (see the module docstring)")
    parser.add_argument("cases", nargs="*")
    args = parser.parse_args()
    cases = args.cases or sorted(p.name for p in NOTES.glob("mri-*") if p.is_dir())
    OUT.mkdir(parents=True, exist_ok=True)
    for case_id in cases:
        fixture = build(case_id, args.structured)
        head = json.dumps({k: v for k, v in fixture.items() if k != "facts"}, indent=1)[:-2]
        body = ",\n".join("  " + json.dumps(fact) for fact in fixture["facts"])  # one fact per line
        text = f'{head},\n "facts": [\n{body}\n ]\n}}\n'
        json.loads(text)
        (OUT / f"{case_id}.json").write_text(text, encoding="utf-8")
        print(f"{case_id}: {len(fixture['facts'])} facts")


if __name__ == "__main__":
    main()
