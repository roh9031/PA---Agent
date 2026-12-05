"""LLM extraction from note text, one call per note (docs/design/extractor.md, s3 path 2 and s6).

The model returns, per fact, its kind, a normalized value and an exact quote; it never returns
offsets. Code finds the quote in the note (first unused occurrence), computes the offsets and checks
the span with agent.verification.deterministic.spans.verify_span. A quote that is not verbatim in its
note is rejected and reported, never repaired: no fuzzy matching. Every value field the model
attaches is then checked against the quote (agent.extraction.values); unsupported fields are dropped
and reported in `value_dropped`.
"""

from __future__ import annotations

import hashlib
import re

from agent.extraction import values
from agent.extraction.chart import Note
from agent.llm.client import LLMClient, LLMError
from agent.verification.deterministic.spans import verify_span

PROMPT_VERSION = "extractor-5"  # 2: exam_finding kind; medication lists and visit counts
# 3: plans, referrals and "consider X" are temporality="planned", never completed treatment
# 4: general rules (never phrases from dev notes): a drug prescribed at this visit is current;
#    suspicions and injuries told in a history are facts; home remedies are not medications; PT
#    tolerance is not a medication response; a last visit is not a discharge summary
# 5: no quoted examples at all (several resembled dev-note wording), plain descriptions instead;
#    a rehab initial evaluation is also a rehab visit; sleep disturbance from pain is an ADL limit

KINDS = {
    "symptom_onset": "when the back or leg pain began: a date, or a duration counted back from the note "
                     "date",
    "symptom_course": "whether symptoms are improving, unchanged or worsening despite treatment",
    "pain_character": "where the pain is (axial low back, radiating down a leg, which side)",
    "pain_score": "a 0-10 pain score",
    "evaluation": "an evaluation or visit by a clinician for the back pain (who, specialty, date)",
    "medication_trial": "a medication tried or started for the pain (drug, dose, dates); each drug "
                        "in a medication list or treatment history is its own fact",
    "medication_response": "the patient's response to a medication (relief, partial, no relief, "
                           "side effects / stopped)",
    "rehab_course": "a physical therapy or chiropractic course: how many visits were completed, "
                    "dates, plan of care",
    "rehab_visit": "one physical therapy or chiropractic visit, including a visit-number line and "
                   "the initial evaluation",
    "rehab_discharge_summary": "a PT or chiropractic discharge summary (this note is one, or one is "
                               "referred to as received)",
    "adl_interference": "a daily activity the pain prevents or limits, including sleep",
    "activity_modification": "an activity the patient changed or stopped because of the pain",
    "red_flag": "a neurological or other warning finding: bladder or bowel symptoms, saddle "
                "anesthesia, cauda equina, weakness with a grade, sensory loss, reflex changes, "
                "clonus, Babinski, gait abnormality, wide-based gait, Romberg, claudication, pain "
                "worse with standing or extension, fever, suspected infection, suspected malignancy, "
                "unexplained or explained weight loss, new post-operative symptoms or complications, "
                "hardware concern. Only these: a normal or routine exam result is exam_finding",
    "exam_finding": "any other examination result: straight-leg raise, range of motion, "
                    "tenderness, spasm, normal strength, reflexes or sensation",
    "history": "past or current conditions that matter for back imaging: cancer, immune or "
               "inflammatory disease, MS/ALS, HIV, transplant, IV drug use, infections, Paget's",
    "lab": "a lab value (ESR, CRP, WBC, alkaline phosphatase)",
    "vital": "temperature or weight",
    "imaging": "an imaging result (X-ray, CT, MRI, bone scan) and its finding",
    "procedure": "a spine surgery or spinal injection, with date and level",
    "injury": "a trauma: fall, collision, assault, sports injury, and when; or a strain while lifting",
    "order": "the MRI being ordered or requested",
}

SYSTEM = """You extract evidence from one clinical note for a prior-authorization review of a lumbar
spine MRI. You report what the note says; you never decide whether a criterion is met.

Rules:
- Every fact needs a "quote" copied character for character from the note: same spelling (keep the
  note's typos and abbreviations), same punctuation, same capitals. Keep quotes short: the smallest
  span that states the fact, usually one clause or line. Never join text from two places.
- Report negated findings too, with present=false: a warning sign the patient denies or the exam
  finds absent is still a red_flag, with present false. A family member's condition is subject="family". A past, resolved problem is
  temporality="historical".
- A plan is not treatment that happened. A referral, a recommendation, an order, a treatment that
  depends on a condition, an intention for the future and a proposed schedule of therapy sessions
  are temporality="planned". Never report a plan as a completed course, a visit or a medication trial with temporality
  "current".
- A medication prescribed, started, added or sent to the pharmacy at this visit is a
  medication_trial with temporality "current", even though the patient has not taken it yet. Only a
  drug the clinician is still considering, or will start only if something happens, is "planned".
- A clinician's suspicion or working diagnosis of a serious cause (an inflammatory, demyelinating,
  infectious or malignant process) is its own red_flag fact, wherever the note states it: the
  assessment, the history or the reason for a referral.
- An injury told in the history (a fall, collision or strain and when it happened) is its own injury
  fact, separate from any imaging result that describes what the injury caused.
- medication_trial and medication_response are for drugs only. Heat, ice, rest, stretching, a brace
  and other home or self-care measures are not medications; a patient tolerating a therapy session,
  exercises or a manual treatment is not a medication response.
- rehab_discharge_summary is only for a note that calls itself a discharge or discharge summary, or
  says the patient was discharged from PT or chiropractic care, or says such a summary was received.
  The last scheduled visit or the end of a plan of care alone is a rehab_visit or rehab_course.
- A PT or chiropractic initial evaluation is also a rehab_visit (the first visit of the course),
  besides any evaluation fact it supports.
- Sleep the pain disturbs (waking from pain, unable to sleep, unable to lie in a position) is an
  adl_interference fact, not a red_flag.
- If the note gives two different values for the same thing, report both as separate facts.
- Never infer what the note does not say. No fact is better than a guessed one.
- Leave a value field null when the note does not state it.
- Keep "text" short (a few words); the quote carries the detail.

Fact kinds:
""" + "\n".join(f"- {k}: {v}" for k, v in KINDS.items())

NULLABLE_STR = {"type": ["string", "null"]}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["facts"],
    "properties": {"facts": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["kind", "quote", "present", "subject", "temporality", "text", "number", "unit",
                     "date", "drug", "response", "count", "specialty", "side"],
        "properties": {
            "kind": {"enum": sorted(KINDS)},
            "quote": {"type": "string"},
            "present": {"type": ["boolean", "null"]},
            "subject": {"enum": ["patient", "family", None]},
            "temporality": {"enum": ["current", "historical", "planned", None]},
            "text": {"type": "string", "description": "the fact in plain words"},
            "number": {"type": ["number", "null"], "description": "a score, grade, value or dose"},
            "unit": NULLABLE_STR,
            "date": {"type": ["string", "null"], "description": "YYYY-MM-DD only if the note states "
                                                               "the date"},
            "drug": NULLABLE_STR,
            "response": {"enum": ["relief", "partial", "no_relief", "intolerant", None]},
            "count": {"type": ["integer", "null"], "description": "a number of visits"},
            "specialty": NULLABLE_STR,
            "side": {"enum": ["left", "right", "bilateral", None]},
        }}}},
}
PROMPT_SHA256 = hashlib.sha256((SYSTEM + str(SCHEMA)).encode()).hexdigest()


def prompt(note: Note) -> str:
    who = ", ".join(x for x in (note.author, note.credential, note.specialty) if x) or "unknown"
    return (f"Note {note.id}\nDate: {note.date}\nType: {note.type}\nTitle: {note.title}\n"
            f"Author: {who}\nSetting: {note.service or 'unknown'}\n"
            f"----- note text -----\n{note.text}\n----- end of note -----\n\n"
            "Extract every fact of the kinds listed. Return JSON only.")


def locate(text: str, quote: str, used: set[tuple[int, int]]) -> tuple[int, int] | None:
    """The first occurrence of `quote` in `text` not already used by another fact, else the first."""
    if not quote:
        return None
    hits, start = [], text.find(quote)
    while start != -1:
        hits.append((start, start + len(quote)))
        start = text.find(quote, start + 1)
    if not hits:
        return None
    return next((h for h in hits if h not in used), hits[0])


VALUE_FIELDS = ("present", "subject", "temporality", "text", "number", "unit", "date", "drug",
                "response", "count", "specialty", "side")


def extract_note(client: LLMClient, note: Note) -> tuple[list[dict], list[dict], list[dict]]:
    """(facts, rejected, value_dropped) for one note. Facts cite the note's real id.

    rejected: items that cannot be facts (malformed, unknown kind, quote not verbatim).
    value_dropped: value fields removed from a kept fact because its quote does not back them."""
    result = client.generate_json(SYSTEM, prompt(note), SCHEMA)
    items = result.data.get("facts")
    if not isinstance(items, list):
        raise LLMError(f"reply has no facts list (got {type(items).__name__})")
    facts, rejected, value_dropped, used = [], [], [], set()
    for item in items:
        problem = values.shape_problem(item)
        kind = item.get("kind") if isinstance(item, dict) else None
        if problem is None and kind not in KINDS:
            problem = f"unknown kind {kind!r}"
        if problem:
            rejected.append({"doc_id": note.ref, "kind": str(kind or ""),
                             "quote": item.get("quote", "") if isinstance(item, dict) else "",
                             "reason": problem})
            continue
        quote = item["quote"]
        span = locate(note.text, quote, used)
        if span is None:
            rejected.append({"doc_id": note.ref, "kind": kind, "quote": quote,
                             "reason": "quote not found verbatim in the note"})
            continue
        typed, bad = values.clean_types({k: item.get(k) for k in VALUE_FIELDS})
        checked, unsupported = values.check(kind, typed, quote, note, span[0])
        for field, val, why in bad + unsupported:
            value_dropped.append({"doc_id": note.ref, "kind": kind, "quote": quote,
                                  "field": field, "value": val, "reason": why})
        fact = {"type": kind, "value": checked,
                "source": {"kind": "note", "doc_id": note.ref, "char_start": span[0],
                           "char_end": span[1]},
                "quote": quote}
        if not verify_span(note.text, fact):  # cannot fail after locate(); kept as the hard gate
            rejected.append({"doc_id": note.ref, "kind": kind, "quote": quote,
                             "reason": "span check failed"})
            continue
        fact["value"].setdefault("date_of_note", note.date.isoformat() if note.date else None)
        if kind == "history" and in_pmh_section(note.text, span[0]):
            fact["value"]["section"] = "pmh"  # the patient's background problem list
        used.add(span)
        facts.append(fact)
    return facts + initial_evaluation_visits(note, facts), rejected, value_dropped


# --- code rules on the model's facts (no model call) ------------------------------------------

REHAB_NOTE = re.compile(r"physical therap|chiroprac|\bPT\b|\bDC\b", re.IGNORECASE)
# an initial evaluation only: not a re-evaluation, a progress exam or a discharge exam
INITIAL_EVAL = re.compile(r"\binitial\s+(?:eval|exam|assess|consult|visit)|(?-i:\bIE\b)|"
                          r"\bnew[- ]p(?:atien)?t\s+(?:eval|exam|assess|consult|visit)|"
                          r"\beval(?:uation)?\s*(?:and|&|/)\s*plan of care", re.IGNORECASE)
PMH_LINE = re.compile(r"^\s*(?:PMH|PSH|past (?:medical|surgical) h(?:istory|x)|medical hx|hx)\b",
                      re.IGNORECASE)


def _rehab_note(note: Note) -> bool:
    return bool(note.credential in ("PT", "DC") or REHAB_NOTE.search(note.specialty or "")
                or REHAB_NOTE.search(note.type or "") or REHAB_NOTE.search(note.service or ""))


def initial_evaluation_visits(note: Note, facts: list[dict]) -> list[dict]:
    """A PT / chiropractic initial evaluation is also the course's first visit. The model often
    files it only as an `evaluation`; this adds the one `rehab_visit` it implies, on the verified
    span of the first evaluation fact that names an initial evaluation (marked derived). One note
    is one visit: nothing is added when the model already gave a rehab visit from this note, from
    whatever line (C1(a) counts visits, so a second one from the same note would inflate it)."""
    if not _rehab_note(note) or any(f["type"] == "rehab_visit" for f in facts):
        return []
    for f in facts:
        if f["type"] == "evaluation" and INITIAL_EVAL.search(f["quote"]):
            value = {"text": "rehab visit (initial evaluation)",
                     "date_of_note": f["value"].get("date_of_note"),
                     "derived": "initial_evaluation"}
            return [{"type": "rehab_visit", "source": dict(f["source"]), "quote": f["quote"],
                     "value": {k: v for k, v in value.items() if v is not None}}]
    return []


def in_pmh_section(text: str, start: int) -> bool:
    """The span is on a past-medical-history line ("PMH: ..."), quote included."""
    end = text.find("\n", start)
    line = text[text.rfind("\n", 0, start) + 1:end if end != -1 else len(text)]
    return bool(PMH_LINE.match(line))


# The note prefilter. A note in the window is sent to the model when it has back-pain wording OR
# any wording of what criteria 2-10 rest on, so a skipped note carries no evidence for any
# criterion and coverage may still say not_found for it. The criterion terms matter for background
# notes (Synthea visits for other problems): they can name the cancer, HIV, immunosuppressant,
# fever or weight loss behind C3 / C4 / C6 without a word about the back, and the gold never covers
# them, so the dev check alone could not show they are safe to skip. Only notes with neither are
# skipped (listed in run.notes_filtered).
BACK_TERMS = (r"low(?:er)? back|\bLBP\b|lumb|\bL[1-5]\b|\bL[1-5]-|\bS1\b|sciatic|radicul|"
              r"\bback\b[^.\n]{0,30}\bpain|back ?ache|spinal|spine|\bSLR\b|straight[- ]leg|"
              r"physical therap|chiroprac|\bMRI\b|(?-i:\bPT\b)")
CRITERION_TERMS = (
    # C2: neurological deficit
    r"bladder|bowel|urinary|urine|fecal|incontinen|saddle|cauda equina|numb|tingl|paresthe|"
    r"sensory|weakness|foot drop|reflex|clonus|babinski|spastic|gait|"
    # C3: malignancy, unexplained weight loss
    r"cancer|carcinoma|malignan|neoplas|tumou?r|metasta|lymphoma|leuk(?:a)?emia|myeloma|sarcoma|"
    r"oncolog|chemo|radiation|radiotherap|weight loss|lost weight|lost \d+ ?(?:lb|pound|kg)|"
    # C4: immunosuppression, inflammatory or demyelinating disease
    r"immunosuppress|immunocompromis|transplant|steroid|prednison|methotrexate|tacrolimus|"
    r"cyclosporin|mycophenol|azathioprin|rheumatoid|lupus|ankylosing|spondyl|multiple sclerosis|demyelinat|"
    r"amyotrophic|human immunodeficiency|(?-i:\bHIV\b|\bAIDS\b|\bRA\b|\bSLE\b|\bMS\b|\bALS\b)|"
    # C5: trauma
    r"trauma|fractur|\bfall\b|\bfell\b|motor vehicle|\bMV[AC]\b|accident|injur|"
    # C6: infection, IV drug use
    r"fever|febrile|infect|osteomyel|discitis|abscess|sepsis|septic|bacterem|\bESR\b|"
    r"sed(?:imentation)? rate|\bIV drug|intravenous drug|\bIVDU|inject\w* drug|heroin|"
    # C7: prior surgery
    r"surg|laminectomy|laminotomy|discectomy|fusion|hardware|post-?op|"
    # C8-C10: imaging findings, cyst / mass, Paget
    r"stenosis|claudication|syrinx|cyst|\bmass\b|lesion|schmorl|paget|bone scan")
RELEVANT = re.compile(BACK_TERMS + "|" + CRITERION_TERMS, re.IGNORECASE)


def relevant(note: Note) -> bool:
    return bool(RELEVANT.search(note.text))
