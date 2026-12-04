"""What each clinical note may, must and must not say, derived from the scenario spec alone.

Shared by note_writer.py (to build the prompt) and auto_check.py (to check the result), so the rules the
LLM is given and the rules its output is checked against cannot drift apart.

A *slot* is one planned note (a DocumentReference from fhir_builder), described by a plain dict:
    index, slot_id, date (ISO), label, kind, source, order_visit, author {name, credential,
    specialty}, encounter {service, start, end}, related (text or None)
where `kind` is provider / telephone / rehab_initial / rehab_progress / rehab_discharge / radiology /
procedure / ed / nursing, and `source` is the documentation.conflicts source name it answers to
(pcp_note, pt_note, chiro_note, ortho_note, ed_note, radiology_note, nursing_note, <specialty>_note).

`facts_for(spec, slot, ctx)` returns the facts known at the slot's date. Each fact has an id, the text
the note writer is given, whether this note must state it (`required`), and a `check` used by
auto_check to confirm its evidence quote really states it. `TOPICS` is the lexicon of content that
could satisfy or muddy a criterion; a topic is allowed in a note only if a finding (documented in
notes) or a chart_data item the spec has, dated on or before the note, permits it.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from data.generators import chart_data as cdm

OUTCOME_TEXT = {
    "no_relief": "no relief",
    "partial": "partial relief only",
    "relief": "good relief",
    "intolerant": "stopped because of side effects (not tolerated)",
}
OUTCOME_CHECK = {  # a quote stating this outcome must match
    "no_relief": r"\bno\b|\bnot\b|n't|without|minimal|ineffective|fail|unhelpful|w/o",
    "partial": r"partial|partly|some|mild|modest|little|somewhat|slight|minimal",
    "relief": r"relie|improv|help|better|resolv|effective",
    "intolerant": r"tolera|side.?effect|adverse|upset|drows|sedat|nause|dizz|stopp|d/c",
}
SPECIALTY_TEXT = {
    "pcp": "primary care", "rheumatology": "rheumatology", "orthopedics": "orthopedics",
    "pain_management": "pain management", "neurology": "neurology", "neurosurgery": "neurosurgery",
    "physiatry": "physiatry", "emergency_medicine": "emergency medicine",
    "chiropractic": "chiropractic", "other": "a specialist",
}
MRI_STUDY = {"72148": "MRI L-spine w/o contrast", "72149": "MRI L-spine w/ contrast",
             "72158": "MRI L-spine w/o and w/ contrast"}
SHORT_SPECIALTY = {
    "pcp": "PCP", "rheumatology": "rheum", "orthopedics": "ortho", "pain_management": "pain mgmt",
    "neurology": "neuro", "neurosurgery": "neurosurg", "physiatry": "PM&R",
    "emergency_medicine": "ED", "chiropractic": "chiro", "other": "specialist",
}
REHAB_TEXT = {"physical_therapy": "physical therapy (PT)", "chiropractic": "chiropractic care"}
FACILITY_TEXT = {"cospt_back_neck": "COSPT Back and Neck",
                 "tmh_outpatient_rehab": "TMH Outpatient Rehab",
                 "other_pt_clinic": "an outpatient PT clinic"}

# --- the lexicon of criterion-relevant content -------------------------------------------------
# topic -> (pattern, findings that permit it, chart_data kinds that permit it). Patterns are matched
# case-insensitively at word starts; (?-i:...) marks case-sensitive acronyms.
TOPICS: dict[str, tuple[str, set[str], set[str]]] = {
    "weight_loss": (r"weight loss|wt\.? ?loss|lost \d+ ?(?:lb|pound|kg)|losing weight",
                    {"unexplained_weight_loss", "weight_loss_explained"}, {"vitals"}),
    "fever": (r"fevers?\b|febrile|pyrexi|chills|night sweats", {"fever"}, {"vitals"}),
    "cancer": (r"cancer|malignan|tumou?r|metasta|neoplas|oncolog|carcinoma|lymphoma|myeloma|chemo",
               {"cancer_history", "suspected_malignancy"}, {"history"}),
    "lesion": (r"lesions?\b|mass\b|masses\b|bone scan",
               {"positive_bone_scan_or_suspicious_lesion", "spinal_cyst_or_mass",
                "suspected_malignancy"}, {"imaging"}),
    "infection": ((r"infect|osteomyelitis|discitis|diskitis|abscess|septic|sepsis|bronchitis|"
                  r"pneumonia|cellulitis|(?-i:UTI)|pharyngitis|sinusitis"),
                  {"suspected_spinal_infection", "iv_drug_use_or_other_infection_source"},
                  {"history"}),
    "iv_drug_use": ((r"(?-i:IVDU)|IV drug|intravenous drug|inject(?:s|ed|ing)? (?:drugs|heroin)|"
                    r"heroin|needle (?:use|sharing)"),
                    {"iv_drug_use_or_other_infection_source"}, {"history"}),
    "esr": (r"(?-i:ESR)|sed rate|sedimentation", {"elevated_esr"}, {"labs"}),
    "other_labs": ((r"(?-i:CRP)|c-reactive|(?-i:WBC)|white (?:blood )?(?:cell )?count|leukocyt|"
                    r"alk(?:aline)? ?phos|(?-i:ALP)\b|lab(?:s|work)?\b|blood (?:work|test)"),
                   set(), {"labs"}),
    # a urinary tract infection (and its urine culture) is an infection, not a bladder symptom
    "bladder_bowel": ((r"bladder|bowel|incontinen|urinary(?![\s-]+tract[\s-]+infection)|"
                      r"urin(?:e|ation)(?![\s-]+cultures?\b)|retention|(?-i:B/B)|"
                      r"(?-i:B&B)|void(?:s|ing)?\b|stool"),
                      {"urinary_urgency_frequency_retention_or_overflow",
                       "urinary_symptoms_non_neurologic", "fecal_incontinence",
                       "cauda_equina_syndrome"}, set()),
    "saddle": (r"saddle|perineal|perianal numb", {"saddle_anesthesia", "cauda_equina_syndrome"},
               set()),
    "cauda_equina": (r"cauda equina|(?-i:CES)\b", {"cauda_equina_syndrome"}, set()),
    "weakness": (r"weak|foot ?drop|paresis|(?<![\d/])[0-4][+-]? ?/ ?5(?![\d/])",
                 {"muscle_weakness"}, set()),
    "sensory_loss": ((r"numb(?!er)|sensory (?:loss|deficit|change)|(?:decreased|diminished|reduced|altered|"
                     r"loss of) (?:sensation|light touch|pinprick)|hypoesthes|hypesthes|paresthes|"
                     # not the anesthetic: "Anesthesia: general", "under general anesthesia"
                     r"(?<!general )(?<!local )(?<!spinal )(?<!MAC )anesthesia"
                     r"(?!\s*:\s*(?:general|local|spinal|MAC|monitored|regional))|tingl"),
                     {"sensory_loss_severe_persistent_or_progressive", "saddle_anesthesia"}, set()),
    "reflexes": ((r"hyperreflex|hyporeflex|areflex|asymmetric (?:reflex|DTR)|reflex(?:es)? "
                 r"(?:are )?(?:asymmetr|diminished|absent|decreased|brisk)|clonus|babinski|"
                 r"hoffmann?|chaddock|oppenheim|upgoing|pathologic reflex"),
                 {"asymmetric_reflexes", "clonus", "pathologic_reflexes"}, set()),
    "spasticity": (r"spastic", {"spasticity", "gait_abnormality"}, set()),
    "neuro_gait": ((r"ataxi|wide[- ]based|steppage|romberg|unsteady|gait (?:abnormal|disturb|"
                   r"instab)|abnormal gait"),
                   {"gait_abnormality", "wide_based_gait_or_abnormal_romberg"}, set()),
    "antalgic": (r"antalgic|limp", {"antalgic_gait"}, set()),
    "trauma": ((r"trauma|falls?\b|fell\b|(?-i:MVA|MVC)|motor vehicle|accident|injur|fractur|"
               r"collision|assault|struck"),
               {"lumbar_trauma"}, {"injuries"}),
    "spine_surgery": ((r"surg|laminectomy|laminotomy|discectomy|diskectomy|fusion|hardware|"
                      r"post-?op|operat|incision"),
                      {"prior_lumbar_surgery", "recent_spinal_surgery",
                       "significant_new_postop_symptoms", "postop_complication_affecting_adls",
                       "hardware_failure_concern"}, {"procedures"}),
    # "epidural abscess" is an infection, not a procedure
    "invasive_procedure": ((r"epidural(?!\s+abscess)|(?-i:ESI)\b|steroid injection|injections?\b|nerve block|"
                           r"ablation|kyphoplasty|vertebroplasty"),
                           {"recent_invasive_procedure"}, {"procedures"}),
    "immunosuppression": ((r"immunosuppress|immunocompromis|transplant|methotrexate|tacrolimus|"
                          r"prednisone|steroids?\b|biologic|(?-i:HIV|AIDS)\b"),
                          {"immunosuppression"}, {"history", "background_meds"}),
    "inflammatory": ((r"rheumatoid|(?-i:RA)\b|lupus|(?-i:SLE)\b|ankylosing|spondyloarthr|"
                     r"sacroiliitis|inflammatory (?:back|arthr|process|disease)"),
                     {"suspected_inflammatory_process"}, {"history"}),
    "demyelinating": (r"multiple sclerosis|(?-i:MS)\b|demyelinat|(?-i:ALS)\b|amyotrophic",
                      {"suspected_demyelinating_process"}, {"history"}),
    "spondylolisthesis": (r"spondylolys|spondylolisthes|pars (?:defect|fracture)|listhesis",
                          {"radiologic_spondylolysis_or_spondylolisthesis"}, {"imaging"}),
    "stenosis": (r"stenosis|stenotic|claudicat",
                 {"radiologic_spinal_stenosis", "neurogenic_claudication"}, {"imaging"}),
    "extension_pain": ((r"worse (?:with|w/|on|when|while|after) (?:prolonged |long )?(?:standing|"
                       r"(?:lumbar )?extension|leaning back)|"
                       r"extension (?:aggravat|worsen|provok|reproduc)"),
                       {"pain_worse_standing_or_extension"}, set()),
    "pagets": (r"paget", {"pagets_disease"}, {"history", "imaging"}),
    "cyst": (r"syrinx|syringomyel|cysts?\b|schmorl", {"spinal_cyst_or_mass", "schmorls_node_followup"},
             {"imaging"}),
    "prior_imaging": ((r"x-?rays?\b|(?-i:XR)\b|radiograph|(?-i:CT)\b|(?-i:MRI) (?:show|reveal|"
                      r"demonstrat|was|from)|prior (?:imaging|(?-i:MRI))|imaging (?:show|reveal)"),
                      set(), {"imaging"}),
}
_COMPILED = {t: re.compile(rf"\b(?:{p})" if not p.startswith("(?<") else p, re.IGNORECASE)
             for t, (p, _, _) in TOPICS.items()}
# negation cues: the hit is negated if one of these comes earlier in the same clause / list
NEGATION = re.compile(r"\b(?:no|not|denies|denied|deny|denying|negative|neg|without|w/o|absent|"
                      r"none|nor|free of|never|non)\b|\(-\)|\bø", re.IGNORECASE)
STUDY_NAME = re.compile(r"\b(?:w/o|without|with and without|w/ and w/o|w/wo)\s+(?:IV\s+)?contrast\b",
                        re.IGNORECASE)
# on the same line only: a "- " bullet on the next line is not "stenosis -"
NEGATION_AFTER = re.compile(r"^[^\w\n]{0,3}(?:\(-\)|-(?!\w)|neg\b|negative|absent|denied|none|no\b)",
                            re.IGNORECASE)
INABILITY = re.compile(r"(?:unable|not (?:been )?able|inability|can'?t|cannot|couldn'?t)\s+"
                       r"(?:to\s+)?(?:fully\s+|completely\s+)?(?:(?:empty|void)\s+(?:her|his|the)\s+)?$",
                       re.IGNORECASE)
CLAUSE_END = re.compile(r"[.;\n!?]|\bbut\b|\bhowever\b|\breports\b|\bendorses\b|\bc/o\b", re.IGNORECASE)


RESULT_TOPICS = {"prior_imaging", "esr", "other_labs", "lesion"}


def topic_hits(text: str) -> list[tuple[str, int, int, bool]]:
    """(topic, start, end, negated) for every lexicon hit in `text`."""
    hits = []
    for topic, rx in _COMPILED.items():
        for m in rx.finditer(text):
            # a trailing "neg" after a test ("xrays neg") reports a result: the test itself is
            # still invented, so for tests only a preceding negation ("no prior imaging") counts
            after = topic not in RESULT_TOPICS
            neg = negated(text, m.start(), m.end(), after)
            # "unable to void", "has not been able to empty her bladder" report retention
            if neg and topic == "bladder_bowel" and INABILITY.search(text, max(0, m.start() - 40),
                                                                     m.start()):
                neg = False
            hits.append((topic, m.start(), m.end(), neg))
    return sorted(hits, key=lambda h: h[1])


def negated(text: str, start: int, end: int, after: bool = True) -> bool:
    """True if the term at text[start:end] sits in a negated clause ("denies fever, chills")."""
    clause_start = 0
    for m in CLAUSE_END.finditer(text, 0, start):
        clause_start = m.end()
    # "MRI w/o contrast ... to characterize the lesion": the study name negates nothing
    if NEGATION.search(STUDY_NAME.sub(" ", text[clause_start:start])):
        return True
    return after and bool(NEGATION_AFTER.match(text[end:end + 12]))


def finding_topics(finding: str) -> set[str]:
    return {t for t, (_, findings, _) in TOPICS.items() if finding in findings}


# --- dates ---------------------------------------------------------------------------------------

def request_date(spec: dict) -> date:
    return date.fromisoformat(spec["mri_request_date"])


def day(spec: dict, days_before: int) -> date:
    return request_date(spec) - timedelta(days=days_before)


def us(d: date) -> str:
    return f"{d.month:02d}/{d.day:02d}/{d.year % 100:02d}"


def ago(then: date, now: date) -> str:
    n = (now - then).days
    if n == 0:
        return "at this visit"
    if n < 14:
        return f"{n} days ago"
    weeks = n / 7
    return f"~{round(weeks)} wks ago"


def documented_in(f: dict) -> list[str]:
    return f.get("documented_in") or ["note"]


def note_findings(spec: dict) -> list[tuple[int, dict]]:
    return [(i, f) for i, f in enumerate(spec["findings"]) if "note" in documented_in(f)]


def fhir_only_findings(spec: dict) -> list[dict]:
    return [f for f in spec["findings"] if documented_in(f) == ["fhir"]]


# weight_loss_explained detail -> how the brief names the cause, and what a quote must say (ADR 0010)
WEIGHT_LOSS_CAUSE = {
    "intentional_diet": ("intentional, from a diet the pt chose", r"diet|calori|intentional"),
    "exercise_program": ("intentional, from a new exercise program", r"exercis|training|gym|intentional"),
}


def finding_text(f: dict) -> str:
    if f["finding"] == "weight_loss_explained":
        return (f"weight loss, {WEIGHT_LOSS_CAUSE[f['detail']][0]} (state the cause; not "
                "unexplained)")
    text = f["finding"].replace("_", " ")
    if f.get("value") is not None:
        text += f" (MRC grade {f['value']}/5)"
    if f.get("detail"):
        text += f", {f['detail'].replace('_', ' ')}"
    return text


# --- conflicts -----------------------------------------------------------------------------------

def conflict_value(spec: dict, slot: dict, fact: str, **where) -> tuple[object, int, int] | None:
    """(value, conflict index, value index) this note states for `fact` under
    documentation.conflicts, or None if no conflict names this note's source. The source "notes"
    names every note (the other value is then FHIR's or the patient's)."""
    for j, c in enumerate(spec["documentation"].get("conflicts", [])):
        if c["fact"] != fact or any(c.get(k) != v for k, v in where.items()):
            continue
        for k, src in enumerate(c.get("sources", [])):
            if src in (slot["source"], "notes") and k < len(c.get("values", [])):
                return c["values"][k], j, k
    return None


def unquantified(spec: dict, slot: dict, course: int) -> int | None:
    for j, c in enumerate(spec["documentation"].get("conflicts", [])):
        if (c["fact"] == "rehab_visits_unquantified" and c.get("course") == course
                and slot["source"] in c.get("sources", [slot["source"]])):
            return j
    return None


# --- facts ---------------------------------------------------------------------------------------

def _fact(fid: str, text: str, required: bool, check: dict | None = None) -> dict:
    return {"id": fid, "text": text, "required": required, "check": check or {}}


def _drug(name: str) -> str:
    return name.split(" ")[0].lower()


def _strength(name: str) -> str | None:
    m = re.search(r"(\d+(?:\.\d+)?) ?mg", name)
    return m.group(1) if m else None


def pain_text(ep: dict) -> tuple[str, dict]:
    lat = {"left": "left", "right": "right", "bilateral": "both", "none": None}[ep["laterality"]]
    if ep["pain_type"] == "axial":
        return "axial LBP, no radiation into legs", {"any": [r"back|LBP"]}
    leg = {"left": "L leg", "right": "R leg", "both": "both legs"}.get(lat, "leg")
    lead = "LBP w/ " if ep["pain_type"] == "axial_and_radicular" else ""
    words = {"left": r"\bL\b|left|lt\b|\(L\)", "right": r"\bR\b|right|rt\b|\(R\)",
             "both": r"bilat|both|\bB/L\b|\bBL\b"}
    check = {"any": [r"radiat|radic|sciatica|down|shoot|into"]}
    if lat:
        check["all"] = [words[lat]]
    return f"{lead}radicular pain radiating down {leg}", check


def facts_for(spec: dict, slot: dict, ctx: dict) -> list[dict]:
    """Facts known on the slot's date, in chart order. `ctx` holds the patient context from the base
    bundle (age, sex, background conditions / medications); see note_writer.patient_context."""
    when = date.fromisoformat(slot["date"])
    ep, kind = spec["episode"], slot["kind"]
    onset = day(spec, ep["onset_days_before_request"])
    full = kind in ("provider", "rehab_initial", "ed") or slot["order_visit"]
    out: list[dict] = []

    if kind == "radiology":
        return _chart_facts(spec, slot, when, only_related=True)

    # first note of the case: the history must be complete there too
    first = slot.get("first_note", False)
    hist_required = (slot["order_visit"] or first or kind in ("rehab_initial", "ed")) \
        and kind != "nursing"

    # onset (possibly a documentation conflict)
    conflict = conflict_value(spec, slot, "onset_days_before_request")
    onset_days = conflict[0] if conflict else ep["onset_days_before_request"]
    onset_d = day(spec, onset_days)
    fid = f"conflict:{conflict[1]}:{conflict[2]}" if conflict else "onset"
    # earliest documented care, as in ground_truth._first_care (ADR 0009: a later onset is resolvable)
    first_care = min([day(spec, e["days_before_request"]) for e in spec["evaluations"]]
                     + [day(spec, t["start_days_before_request"]) for t in spec["medication_trials"]]
                     + [day(spec, v) for c in spec["rehab_courses"]
                        for v in c["visits_days_before_request"]], default=when)
    if onset_d <= when and conflict and onset_d > first_care:
        # a conflicting onset later than the start of care can only be a charting error: put it
        # where such errors occur (a templated onset-date field), never as a narrated duration
        out.append(_fact(fid, f"onset date field reads {us(onset_d)} (a data-entry error: chart it "
                         "only as the note's recorded onset date, with no duration and no comment)",
                         hist_required or bool(conflict), {"onset": onset_d.isoformat()}))
    elif onset_d <= when:
        out.append(_fact(fid, f"LBP onset {us(onset_d)}, {ago(onset_d, when)}",
                         hist_required, {"onset": onset_d.isoformat()}))
    # a note dated before the episode began (e.g. the operative note of an earlier surgery) knows
    # nothing about this episode's pain, course or function
    in_episode = when >= onset
    text, check = pain_text(ep)
    if in_episode:
        out.append(_fact("pain_character", text, hist_required, check))
    if in_episode and (when > onset + timedelta(days=21) or slot["order_visit"]):
        course = {"improving": "improving", "unchanged": "unchanged, not improving",
                  "worsening": "worsening"}[ep["symptom_course"]]
        out.append(_fact("symptom_course", f"course despite treatment: {course}",
                         slot["order_visit"],
                         {"any": [{"improving": r"improv|better",
                                   "unchanged": r"unchanged|\bno\b.{0,20}(?:improv|change|better)|"
                                                r"not (?:improv|better)|persist|same|"
                                                r"plateau|fail",
                                   "worsening": r"wors|progress|increas"}[ep["symptom_course"]]]}))
    for i, adl in enumerate(ep["adl_interference"] if in_episode else []):
        out.append(_fact(f"adl:{i}", f"ADLs: {adl}", hist_required,
                         {"words": adl}))
    for i, mod in enumerate(ep["activity_modification"] if in_episode else []):
        out.append(_fact(f"activity_modification:{i}", f"activity mod: {mod}",
                         hist_required, {"words": mod}))

    for s in ep["pain_scores"]:
        d = day(spec, s["days_before_request"])
        if d == when:
            out.append(_fact(f"pain_score:{d.isoformat()}", f"pain {s['score']}/10 at this visit",
                             True, {"number": s["score"], "per": "10"}))
        elif d < when and full:
            out.append(_fact(f"pain_score:{d.isoformat()}",
                             f"pain {s['score']}/10 on {us(d)}", False,
                             {"number": s["score"], "per": "10"}))

    for e in spec["evaluations"]:
        d = day(spec, e["days_before_request"])
        if d < when and full:
            out.append(_fact(f"evaluation:{d.isoformat()}:{e['specialty']}",
                             f"seen by {SHORT_SPECIALTY[e['specialty']]} {us(d)} for LBP", slot["order_visit"],
                             {"any": [_specialty_rx(e["specialty"])]}))

    for i, t in enumerate(spec["medication_trials"]):
        start = day(spec, t["start_days_before_request"])
        end = day(spec, t["end_days_before_request"])
        if start > when:
            continue
        drug = _drug(t["name"])
        med_check = {"all": [drug]}
        if start == when:
            out.append(_fact(f"medication:{i}:start", f"new Rx this visit: {t['name']}", kind != "nursing",
                             med_check))
        else:
            status = (f"{us(start)}-{us(end)}, stopped" if end <= when
                      else f"started {us(start)}, ongoing")
            out.append(_fact(f"medication:{i}", f"{t['name']}: {status}",
                             slot["order_visit"] or (hist_required and kind != "rehab_initial"),
                             med_check))
        conflict = conflict_value(spec, slot, "medication_outcome", trial=i)
        outcome = conflict[0] if conflict else t["outcome"]
        if end <= when and outcome != "undocumented":
            fid = f"conflict:{conflict[1]}:{conflict[2]}" if conflict else f"medication:{i}:outcome"
            out.append(_fact(fid, f"{drug} -> {OUTCOME_TEXT[outcome]}",
                             slot["order_visit"] or bool(conflict),
                             {"all": [drug, OUTCOME_CHECK[outcome]]}))
        elif end <= when:
            out.append(_fact(f"medication:{i}:outcome_undocumented",
                             f"{drug}: response NOT documented, do not describe how well it "
                             "worked", False))

    for c, course in enumerate(spec["rehab_courses"]):
        out += _rehab_facts(spec, slot, when, c, course)

    for i, f in note_findings(spec):
        d = day(spec, f["days_before_request"])
        if d <= when:
            conflict = conflict_value(spec, slot, "finding_present", finding=f["finding"])
            if conflict and conflict[0] is False:
                out.append(_fact(f"conflict:{conflict[1]}:{conflict[2]}",
                                 f"Document that {finding_text(f)} is ABSENT / denied on {us(when)}",
                                 True, {"negated_topics": sorted(finding_topics(f["finding"]))}))
                continue
            # required in the note written that day, else in the first full note after it
            check = {"topics": sorted(finding_topics(f["finding"]))}
            if f["finding"] == "weight_loss_explained":
                check["any"] = [WEIGHT_LOSS_CAUSE[f["detail"]][1]]
            out.append(_fact(f"finding:{i}", f"Finding on {us(d)}: {finding_text(f)}",
                             d == when or (slot.get("first_after", {}).get(str(i)) is True),
                             check))

    for i, m in mentions(spec):
        # charted with the history: required wherever the full history is
        out.append(_fact(f"{m['mention']}:{i}", MENTION_TEXT[m["mention"]].format(detail=m["detail"]),
                         hist_required or kind == "provider",
                         {"topics": [m["topic"]], "any": [MENTION_CUE[m["mention"]]]}))

    out += _chart_facts(spec, slot, when, only_related=kind == "procedure")

    if slot["order_visit"]:
        study = MRI_STUDY.get(spec["cpt"], "MRI lumbar spine")
        out.append(_fact("mri_order", f"plan: {study}, prior auth requested", True, {"all": [r"MRI"]}))
    return out


def _specialty_rx(specialty: str) -> str:
    return {"pcp": r"PCP|primary|family|internal|Dr\.", "orthopedics": r"ortho",
            "rheumatology": r"rheum", "pain_management": r"pain", "neurology": r"neuro",
            "neurosurgery": r"neuro|spine", "physiatry": r"physiat|PM&R|PMR",
            "emergency_medicine": r"\bED\b|ER\b|emergency", "chiropractic": r"chiro",
            "other": r"\w"}[specialty]


def _rehab_facts(spec: dict, slot: dict, when: date, c: int, course: dict) -> list[dict]:
    visits = sorted(day(spec, v) for v in course["visits_days_before_request"])
    done = [v for v in visits if v <= when]
    if not done:
        return []
    pt = course["kind"] == "physical_therapy"
    short = "PT" if pt else "chiro"
    kind, out = slot["kind"], []
    own = kind.startswith("rehab") and slot["source"] == ("pt_note" if pt else "chiro_note")
    last = visits[-1]
    finished = last <= when
    conflict = conflict_value(spec, slot, "rehab_visit_count", course=c)
    unq = unquantified(spec, slot, c)
    count = conflict[0] if conflict else len(done)
    fid = f"conflict:{conflict[1]}:{conflict[2]}" if conflict else f"rehab:{c}:visits"
    if own and when in visits:
        n = visits.index(when) + 1
        label = "IE (visit 1)" if n == 1 else f"visit #{n}"
        prior = f"; course began {us(done[0])}" if n > 1 else ""
        if not (conflict and n > count):  # a note never says "visit #6" of its own "2 visits"
            out.append(_fact(f"rehab:{c}:visit:{when.isoformat()}",
                             f"{short} {label} at this visit{prior}", True,
                             {"number": n} if n > 1 else {"any": [r"eval|initial|IE\b"]}))
        if kind == "rehab_discharge":
            out.append(_fact(fid, f"{short} x{count} visits total, {us(done[0])}-{us(done[-1])}",
                             True, {"number": count}))
        if n == 1:
            plan = "weekly" if len(visits) > 1 and (visits[1] - visits[0]).days == 7 else ""
            out.append(_fact(f"rehab:{c}:plan", f"POC: {short} {'1x/wk, ' if plan else ''}"
                             f"{len(visits)} visits", False,
                             {"number": len(visits)}))
    elif unq is not None and not own:
        out.append(_fact(f"conflict:{unq}:unquantified",
                         f"pt did some {short} (do NOT state how many visits or dates)", True,
                         {"no_number": True}))
    elif kind not in ("nursing",) and (slot["order_visit"] or kind in ("provider", "telephone", "ed")
                                         or kind == "rehab_discharge"):
        span = f"{us(done[0])}-{us(done[-1])}"
        out.append(_fact(fid, f"{short} x{count} visits {span}"
                         + (", completed" if finished else ", ongoing"),
                         slot["order_visit"] or kind == "rehab_discharge" or bool(conflict),
                         {"number": count}))
    if course.get("facility") and pt and (own or slot["order_visit"]):
        out.append(_fact(f"rehab:{c}:facility", f"PT at {FACILITY_TEXT[course['facility']]}",
                         False, {"words": FACILITY_TEXT[course["facility"]]}))
    if finished and course["outcome"] != "undocumented":
        disc = kind == "rehab_discharge" and own
        out.append(_fact(f"rehab:{c}:outcome", f"{short} -> {OUTCOME_TEXT[course['outcome']]}",
                         slot["order_visit"] or disc,
                         {"any": [OUTCOME_CHECK[course["outcome"]]]}))
    if course["discharge_summary"] and finished:
        if kind == "rehab_discharge" and own:
            out.append(_fact(f"rehab:{c}:discharge_summary",
                             f"this is the {short} discharge summary: d/c from {short} "
                             f"{us(last)}", True, {"any": [r"discharg|d/c"]}))
        elif slot["order_visit"]:
            out.append(_fact(f"rehab:{c}:discharge_summary",
                             f"{short} d/c summary {us(last)} on file, reviewed",
                             True, {"any": [r"discharg|d/c"]}))
    return out


def _chart_facts(spec: dict, slot: dict, when: date, *, only_related: bool) -> list[dict]:
    """chart_data items dated on or before the note. Items showing a FHIR-only finding are never
    offered (that finding must not reach any note)."""
    cd = spec.get("chart_data") or {}
    hidden = {f["finding"] for f in fhir_only_findings(spec)}
    shown = {(k, w): f for f, k, _, _, w in cdm.shows(spec)}
    out = []
    related = slot.get("related_key")

    def offer(key: str, kind: str, what: str, d: date | None, text: str, check: dict) -> None:
        if d is not None and d > when:
            return
        if shown.get((kind, what)) in hidden:
            return
        is_related = related == key
        if only_related and not is_related:
            return
        out.append(_fact(f"chart:{key}", text, is_related or (d == when and slot["kind"] != "nursing"),
                         check))

    for i, lab in enumerate(cd.get("labs", [])):
        d = day(spec, lab["days_before_request"])
        unit = cdm.LABS[lab["test"]]["unit"]
        lo, hi = cdm.lab_range(lab["test"], ctx_sex(spec))
        flag = "HIGH" if lab["value"] > hi else ("LOW" if lab["value"] < lo else "normal")
        what = f"{lab['test']} {lab['value']} (high)"
        offer(f"labs:{i}", "labs", what, d, f"Lab {us(d)}: {lab['test'].replace('_', ' ')} "
              f"{lab['value']} {unit} ({flag}; ref {lo}-{hi})", {"number": lab["value"]})
    for i, v in enumerate(cd.get("vitals", [])):
        d = day(spec, v["days_before_request"])
        if v["vital"] == "body_temperature":
            f = round(v["value"] * 9 / 5 + 32, 1)
            offer(f"vitals:{i}", "vitals", f"temperature {v['value']} C", d,
                  f"Temperature {us(d)}: {v['value']} C ({f} F)", {"number": v["value"]})
        else:
            offer(f"vitals:{i}", "vitals", f"weight {v['change_percent']}% from baseline", d,
                  f"Weight {us(d)}: {v['change_percent']}% change from prior baseline weight",
                  {"number": abs(v["change_percent"])})
    for i, im in enumerate(cd.get("imaging", [])):
        d = day(spec, im["days_before_request"])
        name = cdm.IMAGING[im["study"]][2]
        if any(f in hidden for f in im["shows"]):
            continue
        offer(f"imaging:{i}", "imaging", f"{im['study']} shows {(im['shows'] or [''])[0]}", d,
              f"{name} on {us(d)}. Impression: {im['impression']}", {"words": im["impression"]})
    for i, h in enumerate(cd.get("history", [])):
        if "from_base" in h:
            continue  # the base record's own condition: it is in the patient context
        onset = day(spec, h["onset_days_before_request"])
        res = h.get("resolved_days_before_request")
        text = f"History: {h['condition'].replace('_', ' ')} since {us(onset)}"
        if res is not None:
            text += f", resolved / in remission since {us(day(spec, res))}"
        offer(f"history:{i}", "history", h["condition"], None, text,
              {"words": h["condition"].replace("_", " ")})
    for i, m in enumerate(cd.get("background_meds", [])):
        start = day(spec, m["start_days_before_request"])
        end = m.get("end_days_before_request")
        text = f"Ongoing medication: {m['name']} since {us(start)}"
        if end is not None and day(spec, end) <= when:
            text = (f"Past medication: {m['name']}, {us(start)}-{us(day(spec, end))}, course "
                    "completed, NOT taken now (never list it as a current med)")
        offer(f"background_meds:{i}", "background_meds", m["name"], start, text,
              {"all": [_drug(m["name"])]})
    for i, p in enumerate(cd.get("procedures", [])):
        d = day(spec, p["days_before_request"])
        level = f" at {p['level']}" if p.get("level") else ""
        offer(f"procedures:{i}", "procedures", p["procedure"], d,
              f"{p['procedure'].replace('_', ' ')}{level} on {us(d)}",
              {"words": p["procedure"].replace("lumbar_", "").replace("_", " ")})
    for i, inj in enumerate(cd.get("injuries", [])):
        d = day(spec, inj["days_before_request"])
        offer(f"injuries:{i}", "injuries", inj["injury"], d,
              f"{cdm.MECHANISMS[inj['mechanism']]} on {us(d)} causing "
              f"{inj['injury'].replace('_', ' ')}", {"words": inj["injury"].replace("_", " ")})
    return out


def ctx_sex(spec: dict) -> str:
    sex = spec["base_patient"]["sex"]
    return sex if sex in ("male", "female") else "male"


def permitted_topics(spec: dict, when: date) -> dict[str, str]:
    """topic -> why it is allowed in a note dated `when` (a note-documented finding or a chart item
    dated on or before it)."""
    allowed = {}
    for _, f in note_findings(spec):
        if day(spec, f["days_before_request"]) <= when:
            for t in finding_topics(f["finding"]):
                allowed.setdefault(t, f"finding {f['finding']}")
    cd = spec.get("chart_data") or {}
    hidden = {f["finding"] for f in fhir_only_findings(spec)}
    shown = {(k, w): f for f, k, _, _, w in cdm.shows(spec)}
    for kind, items in cd.items():
        for item in items:
            dkey = item.get("days_before_request", item.get("start_days_before_request",
                                                             item.get("onset_days_before_request")))
            if dkey is not None and day(spec, dkey) > when:
                continue
            what = _what(kind, item)
            if shown.get((kind, what)) in hidden:
                continue
            for t, (_, _, kinds) in TOPICS.items():
                if kind in kinds and _item_topic(kind, item, t):
                    allowed.setdefault(t, f"chart_data {kind}")
            # an imaging impression is spec text: what it states (not negates) may be charted
            # from the report date on, e.g. "lesion, neoplasm not excluded" before the clinician
            # documents a suspicion of malignancy
            if kind == "imaging":
                for t, _, _, neg in topic_hits(item.get("impression", "")):
                    if not neg:
                        allowed.setdefault(t, "chart_data imaging impression")
    return allowed


# documentation.mentions: a condition the notes name without it being the patient's current
# problem (a family member's cancer, a resolved cauda equina from years ago). The answer key
# ignores mentions (they are traps); the topic may appear only next to its cue, in the same clause.
MENTION_CUE = {
    "family_history": r"\b(?:mother|father|mom|dad|sister|brother|sibling|aunt|uncle|grand\w*|"
                      r"cousin|daughter|son|family|fhx?|fh|fam hx)\b",
    # a past cue that says the problem is over, not merely old ("prior", "treated" and a bare year
    # are too common to excuse a forbidden topic)
    "resolved_history": r"\b(?:resolved|remote hx|in remission|history of|hx of|h/o|s/p|"
                        r"years? ago|in (?:19|20)\d{2})\b",
}
# the cue must be in the same clause as the topic: up to a period, semicolon or line break
MENTION_CLAUSE = re.compile(r"[.;\n]")
MENTION_TEXT = {
    "family_history": ("Family history only (NOT the patient's own): {detail}. Chart it under family "
                       "history, naming the relative; the patient has no such history."),
    "resolved_history": ("Past history, resolved: {detail}. Chart it in PMH as resolved / remote "
                         "with when it happened; it is not a current problem or finding."),
}


# resolved_history is allowed only on topics whose past occurrence satisfies no criterion: the
# answer key ignores mentions, so a resolved problem the policy still counts would give a wrong key.
# These are current-state signs (C2's objective deficits, C9's extension pain) that a resolved
# episode no longer shows. Excluded, because the policy counts the history however old or names it
# with no recency window: cancer and lesions / bone scans (C3), weight loss (C3), immunosuppression,
# inflammatory and demyelinating disease (C4: chronic, "in remission" still counts), trauma (C5's
# 90 days: an undated "h/o fall" may be recent), infection, fever, ESR, IV drug use and invasive
# procedures (C6 supports), spine surgery (C7: any prior lumbar surgery; C6: recent surgery),
# spondylolisthesis and stenosis (C8 / C9: radiologic, structural), cyst / Schmorl's node and
# Paget's (C10: follow-up of a known finding). Labs and prior imaging name no criterion but have
# no "resolved" form. family_history takes any topic: no criterion counts a relative's condition.
RESOLVED_HISTORY_TOPICS = frozenset({
    "bladder_bowel", "saddle", "cauda_equina", "weakness", "sensory_loss", "reflexes", "spasticity",
    "neuro_gait", "antalgic", "extension_pain",
})


def mention_problems(spec: dict) -> list[str]:
    """Mentions the answer key would get wrong (scripts/validate_schemas.py runs this)."""
    return [f"documentation.mentions[{i}]: resolved_history on topic {m.get('topic')!r} is not "
            f"allowed: a past {m.get('topic')} can still satisfy a criterion, and ground_truth.py "
            f"ignores mentions; encode it as a finding instead (resolved_history topics: "
            f"{', '.join(sorted(RESOLVED_HISTORY_TOPICS))})"
            for i, m in enumerate(spec["documentation"].get("mentions", []))
            if m.get("mention") == "resolved_history"
            and m.get("topic") not in RESOLVED_HISTORY_TOPICS]


def mentions(spec: dict) -> list[tuple[int, dict]]:
    if problems := mention_problems(spec):
        raise ValueError(f"{spec.get('case_id')}: {problems[0]}")
    return list(enumerate(spec["documentation"].get("mentions", [])))


# The answer key's finding categories that read as labels, not charting: prompt note-writer-6 bans
# them by name and auto_check fails a note (written with that prompt or later) that has one, in any
# case, with spaces, underscores or hyphens. Clinical terms that happen to be finding names
# ("neurogenic claudication", "cauda equina syndrome") are ordinary charting and are not listed.
CATEGORY_NAMES = ("suspected malignancy", "suspected spinal infection",
                  "suspected inflammatory process", "suspected demyelinating process",
                  "pain worse standing or extension")
CATEGORY_NAME_RX = re.compile(r"\b(?:" + "|".join(r"[\s_-]+".join(map(re.escape, n.split()))
                                                  for n in CATEGORY_NAMES) + r")\b", re.IGNORECASE)
CATEGORY_NAME_PROMPT = 6  # first note-writer prompt version that bans CATEGORY_NAMES


def mention_ok(spec: dict, topic: str, text: str, start: int, end: int) -> bool:
    """A hit on `topic` at text[start:end] is one of the spec's mentions: the topic is a mention's
    and that mention's cue is in the same clause (MENTION_CLAUSE)."""
    begin = max((m.end() for m in MENTION_CLAUSE.finditer(text, 0, start)), default=0)
    stop = MENTION_CLAUSE.search(text, end)
    clause = text[begin:stop.start() if stop else len(text)]
    return any(m["topic"] == topic and re.search(MENTION_CUE[m["mention"]], clause, re.IGNORECASE)
               for _, m in mentions(spec))


def _what(kind: str, item: dict) -> str:
    if kind == "labs":
        return f"{item['test']} {item['value']} (high)"
    if kind == "vitals":
        return (f"temperature {item.get('value')} C" if item["vital"] == "body_temperature"
                else f"weight {item.get('change_percent')}% from baseline")
    if kind == "imaging":
        return f"{item['study']} shows {(item['shows'] or [''])[0]}"
    if kind == "history":
        return item.get("condition") or f"base {item.get('from_base')} history"
    if kind == "background_meds":
        return item["name"]
    if kind == "procedures":
        return item["procedure"]
    return item.get("injury", "")


# history.from_base category -> the topic the base record's own condition permits
FROM_BASE_TOPIC = {"rheumatoid_arthritis": "inflammatory", "hiv": "immunosuppression",
                   "cancer": "cancer", "immunosuppressant": "immunosuppression"}


def from_base_topics(spec: dict) -> set[str]:
    """Topics the spec takes from the base patient's own record (history.from_base): its conditions
    and medications on those topics belong in every note's patient context."""
    return {FROM_BASE_TOPIC[h["from_base"]] for h in (spec.get("chart_data") or {}).get("history", [])
            if "from_base" in h}


def _item_topic(kind: str, item: dict, topic: str) -> bool:
    """Whether this chart item makes `topic` legitimate to mention."""
    text = " ".join(str(v) for v in item.values()).replace("_", " ")
    if kind == "imaging":
        return topic == "prior_imaging" or bool(_COMPILED[topic].search(text)) or (
            topic == "lesion" and item["study"] == "bone_scan")
    if kind == "labs":
        return topic == ("esr" if item["test"] == "esr" else "other_labs")
    if kind == "vitals":
        return (topic == "fever" and item["vital"] == "body_temperature") or (
            topic == "weight_loss" and item["vital"] == "body_weight"
            and item.get("change_percent", 0) <= -cdm.WEIGHT_LOSS_PERCENT)
    if kind == "procedures":
        surgery = item["procedure"] in ("lumbar_laminectomy", "lumbar_discectomy", "lumbar_fusion")
        return topic == ("spine_surgery" if surgery else "invasive_procedure")
    if kind == "injuries":
        return topic == "trauma"
    if kind == "history" and "from_base" in item:
        return FROM_BASE_TOPIC[item["from_base"]] == topic
    if kind == "history":
        hist = item.get("condition", "")
        return bool(_COMPILED[topic].search(hist.replace("_", " "))) or {
            "lung_cancer": "cancer", "breast_cancer": "cancer", "prostate_cancer": "cancer",
            "multiple_myeloma": "cancer", "iv_drug_use": "iv_drug_use", "hiv": "immunosuppression",
            "urinary_tract_infection": "infection", "multiple_sclerosis": "demyelinating",
            "als": "demyelinating", "rheumatoid_arthritis": "inflammatory",
            "lupus": "inflammatory", "ankylosing_spondylitis": "inflammatory",
            "pagets_disease": "pagets"}.get(hist) == topic
    if kind == "background_meds":
        return topic == "immunosuppression"
    return False


def known_dates(spec: dict, when: date) -> set[date]:
    """Every spec date on or before `when` (plus conflict onsets): dates a note may mention."""
    ds = {when, day(spec, spec["episode"]["onset_days_before_request"])}
    ds |= {day(spec, s["days_before_request"]) for s in spec["episode"]["pain_scores"]}
    ds |= {day(spec, e["days_before_request"]) for e in spec["evaluations"]}
    for t in spec["medication_trials"]:
        ds |= {day(spec, t["start_days_before_request"]), day(spec, t["end_days_before_request"])}
    for c in spec["rehab_courses"]:
        ds |= {day(spec, v) for v in c["visits_days_before_request"]}
    ds |= {day(spec, f["days_before_request"]) for f in spec["findings"]}
    for items in (spec.get("chart_data") or {}).values():
        for item in items:
            for k in ("days_before_request", "start_days_before_request",
                      "onset_days_before_request", "resolved_days_before_request",
                      "end_days_before_request"):
                if item.get(k) is not None:
                    ds.add(day(spec, item[k]))
    for c in spec["documentation"].get("conflicts", []):
        if c["fact"] == "onset_days_before_request":
            ds |= {day(spec, v) for v in c["values"]}
    return {d for d in ds if d <= when}


def annotate_slots(spec: dict, slots: list[dict]) -> list[dict]:
    """Mark the first note of the case and, for each note-documented finding with no note on its own
    day, the first non-nursing note after it (where that finding must then be stated)."""
    slots = sorted(slots, key=lambda s: (s["date"], s["index"]))
    for s in slots:
        s["first_note"] = s is slots[0]
        s["first_after"] = {}
    for i, f in note_findings(spec):
        d = day(spec, f["days_before_request"]).isoformat()
        if any(s["date"] == d for s in slots):
            continue
        later = [s for s in slots if s["date"] > d and s["kind"] not in ("nursing", "radiology")]
        if later:
            later[0]["first_after"][str(i)] = True
    return slots
