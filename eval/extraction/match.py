"""Match extracted facts to the gold evidence and compute the metrics (docs/design/extractor.md, s7).

A gold quote is matched by an extracted note fact in the same note whose span overlaps it by at
least half of the shorter span and whose type is compatible with the gold kind (GOLD_TYPES). Each
gold quote is matched once and a fact at most once per gold fact (one line can state a trial and
its outcome); larger overlaps win.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

# gold fact-id kind (ids with :N and dates stripped) -> compatible extracted fact types
GOLD_TYPES = {
    "onset": {"symptom_onset"},
    "pain_character": {"pain_character"},
    "symptom_course": {"symptom_course"},
    "adl": {"adl_interference", "activity_modification"},
    "activity_modification": {"activity_modification", "adl_interference"},
    "pain_score": {"pain_score"},
    "evaluation": {"evaluation"},
    "medication": {"medication_trial"},
    "medication:start": {"medication_trial"},
    "medication:outcome": {"medication_response", "medication_trial"},
    "rehab:visits": {"rehab_course", "rehab_visit"},
    "rehab:plan": {"rehab_course"},
    "rehab:visit": {"rehab_visit", "rehab_course"},
    "rehab:discharge_summary": {"rehab_discharge_summary", "rehab_course"},
    "rehab:outcome": {"rehab_course", "symptom_course", "medication_response"},
    # a gold finding typed exam_finding still counts as found; the type confusion is reported
    "finding": {"red_flag", "history", "imaging", "injury", "procedure", "lab", "vital",
                "exam_finding"},
    "chart:labs": {"lab"},
    "chart:vitals": {"vital", "red_flag"},
    "chart:imaging": {"imaging", "red_flag"},
    "chart:history": {"history", "red_flag"},
    "chart:procedures": {"procedure", "history"},
    "chart:injuries": {"injury"},
    "chart:background_meds": {"medication_trial", "history"},
    "mri_order": {"order"},
    # documentation.mentions: found if extracted at all; scored by subject / temporality below
    "family_history": {"history", "red_flag"},
    "resolved_history": {"history", "red_flag"},
}
ANY = set().union(*GOLD_TYPES.values())  # conflict quotes can be any kind
# gold kinds that record treatment that happened (a fact marked planned contradicts them)
DONE = {"rehab:visits", "rehab:visit", "rehab:discharge_summary", "medication:start",
        "medication:outcome"}
# fact types that assert something clinically relevant; an unmatched one is a made-up candidate
CLAIM_TYPES = {"red_flag", "history", "injury", "procedure", "rehab_discharge_summary",
               "rehab_course", "rehab_visit", "medication_response", "lab", "imaging"}


def gold_kind(fact_id: str) -> str:
    """'medication:0:outcome' -> 'medication:outcome'; 'pain_score:2026-02-09' -> 'pain_score';
    'rehab:0:visit:2026-01-12' -> 'rehab:visit'; 'evaluation:2026-02-09:pcp' -> 'evaluation'."""
    k = re.sub(r":\d{4}-\d{2}-\d{2}.*$", "", fact_id)
    k = re.sub(r":\d+", "", k)
    return "conflict" if k.startswith("conflict") else k


def compatible(kind: str) -> set[str]:
    return ANY if kind == "conflict" else GOLD_TYPES.get(kind, set())


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> float:
    inter = min(a[1], b[1]) - max(a[0], b[0])
    return inter / max(1, min(a[1] - a[0], b[1] - b[0])) if inter > 0 else 0.0


def match(gold: list[dict], facts: list[dict]) -> dict[int, str]:
    """gold index -> fact_id."""
    pairs = []
    for gi, g in enumerate(gold):
        allowed = compatible(gold_kind(g["kind"]))
        for f in facts:
            s = f["source"]
            if s.get("kind") != "note" or s["doc_id"] != g["doc_id"] or f["type"] not in allowed:
                continue
            ov = _overlap((g["start"], g["end"]), (s["char_start"], s["char_end"]))
            if ov >= 0.5:
                pairs.append((ov, gi, f["fact_id"]))
    # A fact may evidence several gold facts at once ("naproxen ... 09/02-09/15 - partial relief"
    # is both the trial and its outcome), so it is used at most once per gold fact, not once overall.
    out, used = {}, set()
    for _, gi, fid in sorted(pairs, reverse=True):
        if gi not in out and (fid, gold[gi]["kind"]) not in used:
            out[gi] = fid
            used.add((fid, gold[gi]["kind"]))
    return out


def score(gold_notes: list[dict], result: dict, fhir_findings: list[dict]) -> dict:
    """Metrics for one case (see the design doc for definitions)."""
    gold = [g for n in gold_notes for g in n["gold"]]
    facts = result["facts"]
    matched = match(gold, facts)
    by_kind = defaultdict(lambda: [0, 0])
    for gi, g in enumerate(gold):
        k = gold_kind(g["kind"])
        by_kind[k][1] += 1
        by_kind[k][0] += gi in matched
    misses = [{"doc_id": g["doc_id"], "kind": g["kind"], "quote": g["quote"]}
              for gi, g in enumerate(gold) if gi not in matched]
    # fact level: a gold fact (e.g. medication:0, finding:1) counts as found if any of its quotes,
    # in any note, was matched; the engine needs each fact once, not every mention of it
    fact_found: dict[str, bool] = {}
    for gi, g in enumerate(gold):
        fact_found[g["kind"]] = fact_found.get(g["kind"], False) or gi in matched

    gold_docs = {n["doc_id"]: n for n in gold_notes}
    used = set(matched.values())
    unsupported, unmatched, background = [], [], []
    for f in facts:
        s = f["source"]
        if s.get("kind") != "note" or s["doc_id"] not in gold_docs or f["fact_id"] in used:
            continue
        if f["type"] not in CLAIM_TYPES or f["value"].get("present") is False:
            continue
        if f["value"].get("temporality") == "planned":  # a plan claims no treatment happened
            continue
        if f["type"] == "history" and f["value"].get("section") == "pmh":
            # the patient's own problem list, charted from the base record: true, outside the gold
            background.append({"fact_id": f["fact_id"], "doc_id": s["doc_id"], "quote": f["quote"]})
            continue
        briefed = {gold_kind(b) for b in gold_docs[s["doc_id"]]["briefed"]}
        row = {"fact_id": f["fact_id"], "type": f["type"], "doc_id": s["doc_id"], "quote": f["quote"]}
        # no briefed fact of a compatible kind in that note: the note was never told this
        (unmatched if any(f["type"] in compatible(b) for b in briefed) else unsupported).append(row)

    contradictions = []
    for gi, fid in matched.items():
        f = next(x for x in facts if x["fact_id"] == fid)
        number = f["value"].get("number")
        if number is not None and f"{number:g}" not in gold[gi]["quote"] \
                and f["type"] in ("pain_score", "lab", "vital", "red_flag"):
            contradictions.append({"fact_id": fid, "why": f"number {number:g} not in the gold quote",
                                   "gold": gold[gi]["quote"]})
        if f["value"].get("temporality") == "planned" and gold_kind(gold[gi]["kind"]) in DONE:
            contradictions.append({"fact_id": fid, "why": "completed treatment marked planned",
                                   "gold": gold[gi]["quote"]})
        kind = gold_kind(gold[gi]["kind"])
        if kind == "family_history" and f["value"].get("subject") != "family":
            contradictions.append({"fact_id": fid, "why": "a family member's condition extracted "
                                   "as the patient's", "gold": gold[gi]["quote"]})
        if kind == "resolved_history" and f["value"].get("temporality") not in ("historical",):
            contradictions.append({"fact_id": fid, "why": "a resolved past problem extracted as "
                                   "current", "gold": gold[gi]["quote"]})
        if f["value"].get("present") is False and gold_kind(gold[gi]["kind"]) == "finding":
            contradictions.append({"fact_id": fid, "why": "extracted as absent, the chart has it",
                                   "gold": gold[gi]["quote"]})

    by_id = {f["fact_id"]: f for f in facts}
    findings_as_exam = [{"fact_id": fid, "gold": gold[gi]["quote"]} for gi, fid in matched.items()
                        if gold_kind(gold[gi]["kind"]) == "finding"
                        and by_id[fid]["type"] == "exam_finding"]
    note_facts = sum(f["source"].get("kind") == "note" for f in facts)
    rejected = len(result.get("rejected", []))

    fhir = [_fhir_match(ff, facts) for ff in fhir_findings]
    return {
        "gold_quotes": len(gold), "matched": len(matched),
        "recall": round(len(matched) / len(gold), 3) if gold else None,
        "recall_by_kind": {k: f"{m}/{n}" for k, (m, n) in sorted(by_kind.items())},
        "fact_recall": f"{sum(fact_found.values())}/{len(fact_found)}",
        "facts_never_found": sorted(k for k, v in fact_found.items() if not v),
        "quote_validity": round(note_facts / (note_facts + rejected), 3)
        if note_facts + rejected else None,
        "rejected_quotes": rejected,
        "made_up": unsupported, "unmatched_claims_for_review": unmatched,
        "background_history": background,  # PMH lines: true, not in the gold, not made up
        "contradictions": contradictions,
        "findings_typed_as_exam": findings_as_exam,  # found, but not as a red flag
        "fhir_recall": f"{sum(x['matched'] for x in fhir)}/{len(fhir)}", "fhir": fhir,
        "misses": misses,
        "fact_types": dict(Counter(f["type"] for f in facts)),
    }


# spec finding -> (fact types, how to match) for FHIR-documented evidence
FHIR_TYPES = {
    "elevated_esr": ("lab", lambda v: v.get("test") == "ESR"),
    "fever": ("vital", lambda v: v.get("test") == "temperature" and (v.get("number") or 0) >= 38),
    "unexplained_weight_loss": ("vital", lambda v: v.get("test") == "body weight"),
    "weight_loss_explained": ("vital", lambda v: v.get("test") == "body weight"),
    "lumbar_trauma": ("injury", None),
    "prior_lumbar_surgery": ("procedure", None),
    "recent_spinal_surgery": ("procedure", None),
    "recent_invasive_procedure": ("procedure", None),
}
HISTORY_FINDINGS = {"cancer_history", "suspected_inflammatory_process",
                    "suspected_demyelinating_process", "immunosuppression",
                    "iv_drug_use_or_other_infection_source", "pagets_disease"}


def _fhir_match(ff: dict, facts: list[dict]) -> dict:
    res = [f for f in facts if f["source"].get("kind") == "resource"]
    name, d = ff["finding"], ff["date"]
    if name in FHIR_TYPES:
        t, test = FHIR_TYPES[name]
        hit = [f for f in res if f["type"] == t and f["value"].get("date") == d
               and (test is None or test(f["value"]))]
    elif name in HISTORY_FINDINGS:
        hit = [f for f in res if f["type"] in ("history", "medication_trial")
               and (f["value"].get("date") or "9999") <= d
               and (f["type"] == "history" or f["value"].get("immunosuppressant"))]
    elif name in ("radiologic_spondylolysis_or_spondylolisthesis", "radiologic_spinal_stenosis",
                  "spinal_cyst_or_mass", "schmorls_node_followup",
                  "positive_bone_scan_or_suspicious_lesion", "hardware_failure_concern"):
        hit = [f for f in res if f["type"] == "imaging" and f["value"].get("date") == d]
    else:  # exam findings
        hit = [f for f in res if f["type"] == "red_flag" and f["value"].get("date") == d]
    return {**ff, "matched": bool(hit), "fact_ids": [f["fact_id"] for f in hit]}
