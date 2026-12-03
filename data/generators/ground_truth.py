"""Ground-truth labels (`expected`) for mri_lumbar scenario specs.

INDEPENDENCE RULE: this module is the answer key the agent is graded against. It must never import from,
or be imported by, the agent's policy/criteria engine (agent/, mcp_servers/payer_policy/), and it must not
read the policy JSON in policies/. It is a separate, hand-written encoding of the policy that works only on
the scenario spec. If the agent and the answer key shared code, a bug in that code would be graded as
correct and evaluation would be circular. tests/test_ground_truth.py enforces the import rule.

Source policy: Capital Health Plan, Precertification of Outpatient Lumbar Spine MRI (CPT 72148/72149/72158),
policies/mri_lumbar/MRI-Lumbar-Spine-Criteria-Outpatient-COM-1.pdf (UMWG 12/11/25).
Decision rules: docs/decisions/0004-criterion-1a-discharge-summary.md, 0005-ground-truth-decision-rule.md,
0006 (named PT programs), 0007 (antalgic gait), 0008 (non-neurological urinary symptoms),
0009 (conflicting documentation).

All scenario dates are integer days before mri_request_date, so labels never depend on the request date.

Usage:
    python -m data.generators.ground_truth data/scenarios/*.json           # print decisions
    python -m data.generators.ground_truth --write data/scenarios/*.json   # store `expected` in each spec
    python -m data.generators.ground_truth --preview data/scenarios/mri-1001.json
        # before a base patient is assigned: uses age_range, never writes (authors run this before a PR)
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

GROUND_TRUTH_VERSION = "1.6"  # 1.6: a non-billable order diagnosis code adds a flag

# ICD-10-CM codes that are not billable (e.g. the retired M54.5), from the verified code table: the
# codes only, never anything about a case. An MRI order carrying one gets a flag (the decision is
# unchanged: the payer criteria are about the chart, the code is an order-quality problem).
VERIFIED_CODES = Path(__file__).resolve().parent / "config" / "verified_codes.json"
NONBILLABLE = frozenset(v["code"] for v in json.loads(VERIFIED_CODES.read_text(encoding="utf-8"))
                        ["icd10cm"].values() if v.get("billable") is False)

MET, NOT_MET, INSUFFICIENT = "MET", "NOT_MET", "INSUFFICIENT_EVIDENCE"

# Policy thresholds, in days before the request unless noted.
MIN_AGE = 13
ELIGIBLE_ORDERERS = {"MD", "DO"}
MIN_SYMPTOM_DAYS = 42  # "beyond 6 weeks": strictly more than 42 days
LOOKBACK_DAYS = 183  # "in the last 6 months"
MIN_TREATMENT_DAYS = 42  # "6 weeks of documented conservative treatment"
MIN_REHAB_VISITS = 3
NAMED_PT_FACILITIES = {"cospt_back_neck", "tmh_outpatient_rehab"}  # programs named in 1(a)
ELIGIBLE_EVALUATORS = {
    "pcp", "rheumatology", "orthopedics", "pain_management", "neurology", "neurosurgery",
}
MAX_WEAKNESS_GRADE = 3  # "objective muscle weakness of <= 3" (MRC grade)
TRAUMA_DAYS = 90  # "within the last 3 months", read as 90 days inclusive (ADR 0011)
POSTOP_DAYS = 365  # "surgery within the past 6 months to 1 year" read as within 365 days
MIN_SIGNIFICANT_PAIN = 5  # "pain scale of at least 5 on the 0 to 10 pain scale"

C2_FINDINGS = {
    "urinary_urgency_frequency_retention_or_overflow", "fecal_incontinence", "spasticity",
    "sensory_loss_severe_persistent_or_progressive", "asymmetric_reflexes", "clonus",
    "pathologic_reflexes", "gait_abnormality", "cauda_equina_syndrome", "saddle_anesthesia",
}  # muscle_weakness is handled separately because it has a grade threshold
# Antalgic gait (limping from pain) is not an objective neurological deficit, so it never satisfies C2's
# gait abnormality (ADR 0007). It maps to no criterion. Finding `detail` is ignored here by design.
NON_NEUROLOGICAL_GAIT = "antalgic_gait"
# Urinary symptoms with a documented non-neurological cause (e.g. a known UTI) are not an objective
# neurological deficit either (ADR 0008). They map to no criterion.
NON_NEUROLOGICAL_URINARY = "urinary_symptoms_non_neurologic"
# Weight loss with a documented cause (e.g. an intentional diet) is not C3's "unexplained weight loss"
# (ADR 0010). It maps to no criterion.
EXPLAINED_WEIGHT_LOSS = "weight_loss_explained"
# Documentation conflicts (ADR 0009): each fact is re-evaluated only within its own criterion step.
CONFLICT_C1_COMPONENT = {"onset_days_before_request": "duration", "rehab_visit_count": "1a_rehab",
                         "medication_outcome": "1c_medication"}
C3_SUPPORT = {"cancer_history", "unexplained_weight_loss", "positive_bone_scan_or_suspicious_lesion"}
C4_FINDINGS = {
    "immunosuppression", "suspected_inflammatory_process", "suspected_demyelinating_process",
}
C6_SUPPORT = {
    "fever", "elevated_esr", "recent_spinal_surgery", "positive_bone_scan_or_suspicious_lesion",
    "iv_drug_use_or_other_infection_source", "recent_invasive_procedure",
}
C7_SUPPORT_ANY_TIME = {"postop_complication_affecting_adls", "hardware_failure_concern"}
C9_SUPPORT = {"pain_worse_standing_or_extension", "wide_based_gait_or_abnormal_romberg"}
C10_FINDINGS = {"spinal_cyst_or_mass", "schmorls_node_followup", "pagets_disease"}


@dataclass(frozen=True)
class GroundTruthConfig:
    # Criterion 1(a): True = strict footnote reading (>= 3 sessions AND a discharge summary);
    # False = body-text reading (>= 3 sessions OR a discharge summary). See ADR 0004.
    require_discharge_summary: bool = True
    # Criterion 1(a): True = PT counts only at a named program (COSPT Back and Neck, TMH Outpatient
    # Rehab); False = the named programs are examples only. Chiropractic care is unaffected. ADR 0006.
    require_named_pt_facility: bool = False


def combine(results: list[str]) -> str:
    """ALL-of combination: any NOT_MET wins, then any INSUFFICIENT_EVIDENCE, else MET."""
    if NOT_MET in results:
        return NOT_MET
    if INSUFFICIENT in results:
        return INSUFFICIENT
    return MET


def _best(results: list[str]) -> str:
    """ANY-of combination: any MET wins, then any INSUFFICIENT_EVIDENCE, else NOT_MET."""
    if MET in results:
        return MET
    if INSUFFICIENT in results:
        return INSUFFICIENT
    return NOT_MET


def _validate(spec: dict) -> None:
    cid = spec["case_id"]
    for med in spec["medication_trials"]:
        if med["start_days_before_request"] < med["end_days_before_request"]:
            raise ValueError(f"{cid}: medication {med['name']!r} ends before it starts")
    for c in _conflicts(spec):
        fact, values = c["fact"], c.get("values", [])
        if fact in ("rehab_visit_count", "rehab_visits_unquantified") and not (
                0 <= c["course"] < len(spec["rehab_courses"])):
            raise ValueError(f"{cid}: conflict {fact} names rehab course {c['course']}, "
                             "which does not exist")
        if fact == "medication_outcome" and not 0 <= c["trial"] < len(spec["medication_trials"]):
            raise ValueError(f"{cid}: conflict {fact} names trial {c['trial']}, which does not exist")
        if fact == "finding_present" and c["finding"] not in C2_FINDINGS:
            raise ValueError(f"{cid}: conflict on {c['finding']}: only C2 findings (not muscle "
                             "weakness) may conflict in v1")
        primary = _primary(spec, c)
        if fact != "rehab_visits_unquantified" and primary not in values:
            raise ValueError(f"{cid}: conflict {fact}: the spec's own value {primary!r} must be one "
                             f"of {values} (it is what the builder writes to FHIR)")
        care = _first_care(spec)
        if fact == "onset_days_before_request" and care is not None and primary < care:
            raise ValueError(f"{cid}: conflict {fact}: the spec's own onset ({primary} d) postdates "
                             f"documented care ({care} d); the spec's value must be the true onset")


def _conflicts(spec: dict) -> list[dict]:
    return spec.get("documentation", {}).get("conflicts", [])


def _first_care(spec: dict) -> int | None:
    """Days before the request of the earliest documented care for the episode: an evaluation, a
    medication start or a rehab visit (None if there is none)."""
    days = ([e["days_before_request"] for e in spec["evaluations"]]
            + [m["start_days_before_request"] for m in spec["medication_trials"]]
            + [v for r in spec["rehab_courses"] for v in r["visits_days_before_request"]])
    return max(days, default=None)


def _resolvable(spec: dict, c: dict) -> list:
    """Conflict values a careful reader can rule out from the rest of the chart (ADR 0009): an onset
    later than documented care for the same episode is impossible, so it is a charting error."""
    care = _first_care(spec)
    if c["fact"] != "onset_days_before_request" or care is None:
        return []
    return [v for v in c["values"] if v < care]


def _in_window(course: dict) -> list[int]:
    return sorted((v for v in course["visits_days_before_request"] if v <= LOOKBACK_DAYS),
                  reverse=True)


def _primary(spec: dict, c: dict):
    """The value the spec itself records for a conflicting fact."""
    fact = c["fact"]
    if fact == "onset_days_before_request":
        return spec["episode"]["onset_days_before_request"]
    if fact == "rehab_visit_count":
        return len(_in_window(spec["rehab_courses"][c["course"]]))
    if fact == "medication_outcome":
        return spec["medication_trials"][c["trial"]]["outcome"]
    if fact == "finding_present":
        return any(f["finding"] == c["finding"] for f in spec["findings"])
    return None


def _flag(c: dict) -> str:
    where = {"rehab_visit_count": c.get("course"), "rehab_visits_unquantified": c.get("course"),
             "medication_outcome": c.get("trial"), "finding_present": c.get("finding")}.get(c["fact"])
    return f"conflicting_evidence:{c['fact']}" + ("" if where is None else f":{where}")


def _variant(spec: dict, c: dict, value) -> dict:
    """A copy of the spec with one conflicting fact set to `value`."""
    s = copy.deepcopy(spec)
    fact = c["fact"]
    if fact == "onset_days_before_request":
        s["episode"]["onset_days_before_request"] = value
    elif fact == "rehab_visit_count":
        course = s["rehab_courses"][c["course"]]
        visits = _in_window(course) or [1]
        # Only the count matters for 1(a): keep the most recent visits, or repeat the last one.
        course["visits_days_before_request"] = (visits + [visits[-1]] * value)[:value]
    elif fact == "medication_outcome":
        s["medication_trials"][c["trial"]]["outcome"] = value
    elif fact == "finding_present":
        s["findings"] = [f for f in s["findings"] if f["finding"] != c["finding"]]
        if value:
            s["findings"].append({"finding": c["finding"], "days_before_request": 0})
    return s


def _resolve_conflicts(spec: dict, cfg: GroundTruthConfig, c1_components: dict, criteria: dict,
                       why: list[str]) -> list[str]:
    """Apply ADR 0009 in place: a conflicting fact whose plausible values lead to different results
    makes its own criterion step INSUFFICIENT_EVIDENCE; a value the chart itself rules out (an onset
    after documented care) is not plausible. Returns the flags (one per conflict, changed or not)."""
    flags = []
    for c in _conflicts(spec):
        flags.append(_flag(c))
        if c["fact"] == "rehab_visits_unquantified":
            continue  # applied inside 1(a) (see _criterion_1)
        ruled_out = _resolvable(spec, c)
        values = [v for v in c["values"] if v not in ruled_out]
        if c["fact"] == "finding_present":
            results = {v: _criteria_2_to_10(_variant(spec, c, v), [])["C2"] for v in values}
            target = "C2"
        else:
            key = CONFLICT_C1_COMPONENT[c["fact"]]
            results = {v: _criterion_1(_variant(spec, c, v), cfg, [])[1][key] for v in values}
            target = f"C1 {key}"
        shown = ", ".join(f"{v} -> {r}" for v, r in results.items())
        if ruled_out:
            shown += "; " + ", ".join(f"{v} postdates documented care from {_first_care(spec)} d, "
                                      "resolvable" for v in ruled_out)
        if len(set(results.values())) > 1:
            if target == "C2":
                criteria["C2"] = INSUFFICIENT
            else:
                c1_components[CONFLICT_C1_COMPONENT[c["fact"]]] = INSUFFICIENT
            why.append(f"Conflicting documentation on {c['fact']} ({shown}): {target} -> "
                       f"{INSUFFICIENT} (ADR 0009)")
        else:
            how = ("resolved from the chart" if len(values) == 1 else
                   "same result for every plausible value" if ruled_out else "same result either way")
            why.append(f"Conflicting documentation on {c['fact']} ({shown}): {how}, flagged only "
                       "(ADR 0009)")
    return flags


def _gates(spec: dict, why: list[str]) -> dict[str, str]:
    age = spec["base_patient"]["age_at_request"]
    if age is None:
        raise ValueError(f"{spec['case_id']}: age_at_request is unassigned; run "
                         "data.generators.select_base_patients --write first")
    cred = spec["order"]["orderer_credential"]
    age_ok = age >= MIN_AGE
    cred_ok = cred in ELIGIBLE_ORDERERS
    why.append(f"Gate age: {age} y ({'>=' if age_ok else '<'} {MIN_AGE}) -> "
               f"{MET if age_ok else NOT_MET}")
    why.append(f"Gate orderer: {cred} ({'' if cred_ok else 'not '}MD/DO) -> "
               f"{MET if cred_ok else NOT_MET}")
    return {"age": MET if age_ok else NOT_MET, "orderer": MET if cred_ok else NOT_MET}


def _criterion_1(spec: dict, cfg: GroundTruthConfig, why: list[str]) -> tuple[str, dict[str, str]]:
    ep = spec["episode"]
    c: dict[str, str] = {}

    onset = ep["onset_days_before_request"]
    c["duration"] = MET if onset > MIN_SYMPTOM_DAYS else NOT_MET
    why.append(f"C1 duration: symptoms {onset} d (need > {MIN_SYMPTOM_DAYS}) -> {c['duration']}")

    c["failed_to_improve"] = NOT_MET if ep["symptom_course"] == "improving" else MET
    why.append(f"C1 failed to improve: course {ep['symptom_course']} -> {c['failed_to_improve']}")

    # Conservative treatment inside the 6-month lookback: medication trials (clipped to the window)
    # and rehab visits. Its span must cover >= 6 weeks.
    meds = [m for m in spec["medication_trials"] if m["end_days_before_request"] <= LOOKBACK_DAYS]
    visits = [v for r in spec["rehab_courses"] for v in r["visits_days_before_request"]
              if v <= LOOKBACK_DAYS]
    starts = [min(m["start_days_before_request"], LOOKBACK_DAYS) for m in meds] + visits
    ends = [m["end_days_before_request"] for m in meds] + visits
    span = max(starts) - min(ends) if starts else 0
    c["treatment_6_weeks"] = MET if span >= MIN_TREATMENT_DAYS else NOT_MET
    why.append(f"C1 treatment span in last 6 months: {span} d (need >= {MIN_TREATMENT_DAYS}) "
               f"-> {c['treatment_6_weeks']}")

    # 1(a): judged per rehab course; the best course counts. A course whose visits the notes never
    # quantify ("did some PT") cannot be verified: INSUFFICIENT_EVIDENCE (ADR 0009).
    unquantified = {c["course"] for c in _conflicts(spec) if c["fact"] == "rehab_visits_unquantified"}
    course_results = []
    for i, r in enumerate(spec["rehab_courses"]):
        n = sum(1 for v in r["visits_days_before_request"] if v <= LOOKBACK_DAYS)
        ds = r["discharge_summary"]
        if n == 0:
            res = NOT_MET
        elif cfg.require_discharge_summary:
            res = (MET if ds else INSUFFICIENT) if n >= MIN_REHAB_VISITS else NOT_MET
        else:
            res = MET if (n >= MIN_REHAB_VISITS or ds) else NOT_MET
        facility = r.get("facility")
        if cfg.require_named_pt_facility and r["kind"] == "physical_therapy":
            # A non-named clinic fails outright; an undocumented facility is a fixable gap.
            if facility is None:
                res = combine([res, INSUFFICIENT])
            elif facility not in NAMED_PT_FACILITIES:
                res = NOT_MET
        if i in unquantified and n:
            res = INSUFFICIENT
        course_results.append(res)
        note = ", visits not quantified in the notes" if i in unquantified else ""
        why.append(f"C1(a) {r['kind']}: {n} visits in last 6 months, discharge summary "
                   f"{'yes' if ds else 'no'}, facility {facility or 'not documented'}{note} -> {res}")
    c["1a_rehab"] = _best(course_results)
    if not course_results:
        why.append(f"C1(a) no PT or chiropractic course -> {NOT_MET}")

    evaluators = sorted({e["specialty"] for e in spec["evaluations"]
                         if e["days_before_request"] <= LOOKBACK_DAYS
                         and e["specialty"] in ELIGIBLE_EVALUATORS})
    c["1b_evaluation"] = MET if evaluators else NOT_MET
    why.append(f"C1(b) eligible evaluation in last 6 months: {', '.join(evaluators) or 'none'} "
               f"-> {c['1b_evaluation']}")

    if not meds:
        c["1c_medication"] = NOT_MET
    elif any(m["outcome"] != "undocumented" for m in meds):
        c["1c_medication"] = MET
    else:
        c["1c_medication"] = INSUFFICIENT
    outcomes = ", ".join(f"{m['name']}: {m['outcome']}" for m in meds) or "none"
    why.append(f"C1(c) medication trial with documented response: {outcomes} -> {c['1c_medication']}")

    has_function = bool(ep["adl_interference"] or ep["activity_modification"])
    c["1d_function"] = MET if has_function else NOT_MET
    why.append(f"C1(d) ADL interference / activity modification -> {c['1d_function']}")

    result = combine(list(c.values()))
    why.append(f"C1 overall -> {result}")
    return result, c


def _criteria_2_to_10(spec: dict, why: list[str]) -> dict[str, str]:
    findings = spec["findings"]
    present = {f["finding"] for f in findings}

    def days(name: str) -> list[int]:
        return [f["days_before_request"] for f in findings if f["finding"] == name]

    weak = [f["value"] for f in findings if f["finding"] == "muscle_weakness"]
    c2_hits = sorted(present & C2_FINDINGS)
    c2_hits += [f"muscle_weakness {g}/5" for g in weak if g <= MAX_WEAKNESS_GRADE]

    localized = spec["episode"]["pain_type"] in ("axial", "axial_and_radicular")
    c3 = "suspected_malignancy" in present and localized and bool(present & C3_SUPPORT)

    c7_recent = "significant_new_postop_symptoms" in present and any(
        d <= POSTOP_DAYS for d in days("prior_lumbar_surgery"))
    c7 = "prior_lumbar_surgery" in present and (c7_recent or bool(present & C7_SUPPORT_ANY_TIME))

    scores = sorted(spec["episode"]["pain_scores"], key=lambda s: s["days_before_request"])
    latest_pain = scores[0]["score"] if scores else None
    c8_pain = latest_pain is not None and latest_pain >= MIN_SIGNIFICANT_PAIN
    c8 = ("radiologic_spondylolysis_or_spondylolisthesis" in present
          and (c8_pain or "neurogenic_claudication" in present))

    c9 = ("radiologic_spinal_stenosis" in present and "neurogenic_claudication" in present
          and bool(present & C9_SUPPORT))

    met = {
        "C2": bool(c2_hits),
        "C3": c3,
        "C4": bool(present & C4_FINDINGS),
        "C5": any(d <= TRAUMA_DAYS for d in days("lumbar_trauma")),
        "C6": "suspected_spinal_infection" in present and bool(present & C6_SUPPORT),
        "C7": c7,
        "C8": c8,
        "C9": c9,
        "C10": bool(present & C10_FINDINGS),
    }
    if c2_hits:
        why.append(f"C2 objective neuro deficit: {', '.join(c2_hits)} -> {MET}")
    for g in weak:
        if g > MAX_WEAKNESS_GRADE:
            why.append(f"C2 muscle weakness {g}/5 is above the <= {MAX_WEAKNESS_GRADE} threshold")
    if NON_NEUROLOGICAL_GAIT in present:
        why.append("C2 antalgic gait is pain-related, not an objective neurological deficit; "
                   "it does not count as gait abnormality (ADR 0007)")
    if NON_NEUROLOGICAL_URINARY in present:
        why.append("C2 urinary symptoms with a documented non-neurological cause are not an "
                   "objective neurological deficit (ADR 0008)")
    if EXPLAINED_WEIGHT_LOSS in present:
        why.append("C3 weight loss with a documented cause is not unexplained weight loss (ADR 0010)")
    # name the findings each red-flag criterion looked at, so an author can check them against the PDF
    relevant = {
        "C3": {"suspected_malignancy", EXPLAINED_WEIGHT_LOSS} | C3_SUPPORT, "C4": C4_FINDINGS,
        "C5": {"lumbar_trauma"},
        "C6": {"suspected_spinal_infection"} | C6_SUPPORT,
        "C7": {"prior_lumbar_surgery", "significant_new_postop_symptoms"} | C7_SUPPORT_ANY_TIME,
        "C8": {"radiologic_spondylolysis_or_spondylolisthesis", "neurogenic_claudication"},
        "C9": {"radiologic_spinal_stenosis", "neurogenic_claudication"} | C9_SUPPORT,
        "C10": C10_FINDINGS,
    }
    context = {
        "C3": f"pain type {spec['episode']['pain_type']}",
        "C5": f"trauma {', '.join(f'{d} d' for d in days('lumbar_trauma'))} ago "
              f"(need <= {TRAUMA_DAYS})",
        "C7": f"surgery {', '.join(f'{d} d' for d in days('prior_lumbar_surgery'))} ago",
        "C8": f"latest pain {latest_pain}/10 (need >= {MIN_SIGNIFICANT_PAIN})",
    }
    for cid in ("C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10"):
        hits = sorted(present & relevant[cid])
        if hits:
            extra = f"; {context[cid]}" if cid in context else ""
            why.append(f"{cid} red-flag criterion: {', '.join(hits)}{extra} -> "
                       f"{MET if met[cid] else NOT_MET}")
    if not any(met.values()):
        why.append(f"C2-C10: no qualifying red-flag findings -> {NOT_MET}")
    return {cid: MET if ok else NOT_MET for cid, ok in met.items()}


def compute_expected(spec: dict, config: GroundTruthConfig | None = None) -> dict:
    """Return the `expected` block for a scenario spec. Pure function of the spec and config."""
    cfg = config or GroundTruthConfig()
    _validate(spec)
    why: list[str] = []

    gates = _gates(spec, why)
    c1, c1_components = _criterion_1(spec, cfg, why)
    criteria = {"C1": c1, **_criteria_2_to_10(spec, why)}
    flags = _resolve_conflicts(spec, cfg, c1_components, criteria, why)
    for code in (spec.get("order") or {}).get("diagnosis_codes", []):
        if code in NONBILLABLE:
            flags.append(f"nonbillable_order_code:{code}")
            why.append(f"Order diagnosis code {code} is not billable (retired / header): flagged")
    if combine(list(c1_components.values())) != c1:
        criteria["C1"] = combine(list(c1_components.values()))
        why.append(f"C1 overall after documentation conflicts -> {criteria['C1']}")

    # Gates are evaluated first; a met criterion never overrides a failed gate. Criteria are still
    # reported so the agent's criteria agreement can be scored on gate-failure cases too.
    if gates["age"] != MET:
        decision, reason = "DENIED", "administrative_age_not_eligible"
    elif gates["orderer"] != MET:
        decision, reason = "DENIED", "administrative_orderer_not_eligible"
    elif MET in criteria.values():
        decision, reason = "APPROVED", None
    elif INSUFFICIENT in criteria.values():
        decision, reason = "NEEDS_INFO", None
    else:
        decision, reason = "DENIED", "criteria_not_met"

    met_ids = [k for k, v in criteria.items() if v == MET]
    if reason and reason.startswith("administrative"):
        why.append(f"Decision: DENIED ({reason}); gate failure overrides criteria "
                   f"{', '.join(met_ids) or 'none'} met. Route to physician reviewer.")
    elif decision == "APPROVED":
        why.append(f"Decision: APPROVED; met {', '.join(met_ids)}")
    elif decision == "NEEDS_INFO":
        missing = [k for k, v in criteria.items() if v == INSUFFICIENT]
        why.append(f"Decision: NEEDS_INFO; {', '.join(missing)} missing required documentation")
    else:
        why.append("Decision: DENIED (criteria_not_met); no criterion met. Route to physician reviewer.")

    return {
        "ground_truth_version": GROUND_TRUTH_VERSION,
        "config": asdict(cfg),
        "gates": gates,
        "criteria_results": criteria,
        "c1_components": c1_components,
        "expected_decision": decision,
        "denial_reason": reason,
        "flags": flags,
        "explanation": why,
    }


def preview_expected(spec: dict, config: GroundTruthConfig | None = None) -> dict:
    """`expected` for a spec whose base patient is not assigned yet, using base_patient.age_range.

    A preview only: marked "preview": true and never written to a spec (the schema rejects that key).
    Refuses an age range that crosses 13, because the age gate would then depend on the patient.
    """
    bp = spec["base_patient"]
    if bp["age_at_request"] is not None:
        exp = compute_expected(spec, config)
    else:
        lo, hi = bp["age_range"]["min"], bp["age_range"]["max"]
        if lo < MIN_AGE <= hi:
            raise ValueError(f"{spec['case_id']}: age_range {lo}-{hi} crosses {MIN_AGE}, so the age "
                             "gate depends on the patient; narrow the range to preview")
        trial = copy.deepcopy(spec)
        trial["base_patient"]["age_at_request"] = lo
        exp = compute_expected(trial, config)
        exp["explanation"][0] = (f"Gate age: range {lo}-{hi} y, patient not assigned yet "
                                 f"({'>=' if lo >= MIN_AGE else '<'} {MIN_AGE}) -> "
                                 f"{exp['gates']['age']}")
    exp["preview"] = True
    return exp


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("specs", nargs="+", type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="store `expected` back into each spec")
    mode.add_argument("--preview", action="store_true",
                      help="compute from age_range before a patient is assigned; never writes")
    ap.add_argument("--lenient-discharge-summary", action="store_true",
                    help="criterion 1(a) body-text reading (visits OR discharge summary)")
    ap.add_argument("--require-named-pt-facility", action="store_true",
                    help="criterion 1(a): PT counts only at the programs the policy names")
    args = ap.parse_args(argv)
    cfg = GroundTruthConfig(require_discharge_summary=not args.lenient_discharge_summary,
                            require_named_pt_facility=args.require_named_pt_facility)

    for path in args.specs:
        spec = json.loads(path.read_text(encoding="utf-8"))
        try:
            expected = preview_expected(spec, cfg) if args.preview else compute_expected(spec, cfg)
        except ValueError as exc:
            print(f"ERROR {exc}", file=sys.stderr)
            return 1
        reason = f" ({expected['denial_reason']})" if expected["denial_reason"] else ""
        tag = "PREVIEW (not written; final labels need an assigned patient) " if args.preview else ""
        print(f"{tag}{spec['case_id']}: {expected['expected_decision']}{reason}")
        for line in expected["explanation"]:
            print(f"    {line}")
        if args.write:
            spec["expected"] = expected
            path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
