"""Check generated clinical notes against their scenario spec (no LLM, no network).

Reads data/notes/<case_id>/note-N.txt + note-N.evidence.json (written by note_writer.py) and the spec,
and reports, per note and per case:

- evidence: every quote is an exact substring of its note at the recorded offsets; every fact the
  note was required to state has a quote, and the quote really states it (the number, drug, outcome
  wording, laterality, ...);
- numbers and dates: pain scores (N/10), strength grades (N/5), ages, mg strengths, drug names, visit
  counts, calendar dates and durations mentioned anywhere in the note must match the spec (dates on
  or before the note; durations between known dates); no invented vitals, labs, weights or
  outcome-measure scores;
- content: no criterion-relevant topic (weight loss, fever, cancer, infection, neuro deficits,
  trauma, surgery, ...) unless a note-documented finding or chart_data item permits it, and no note
  negates a finding the spec has (outside documentation.conflicts);
- FHIR-only findings: their topics appear in no note at all;
- discharge summary: a PT / chiropractic discharge summary is mentioned only if the spec has one;
- conflicts: each documentation.conflicts value appears in a note of each source it names;
- laterality: no radiating pain on the wrong side;
- realism: no pasted briefing wording ("before this note", "(91 days)", "on it since", lists of
  every visit date, CPT / billing lines), a long note uses some clinical shorthand, declared typos
  are real and never in a drug name or number (warning if a note over 800 characters has none), and
  without copy_forward no long sentence repeats from an earlier note (warning).
- category names: no note names an answer-key category verbatim (note_facts.CATEGORY_NAMES,
  "suspected malignancy", ...; notes written with prompt note-writer-6 or later);
- misspelled_findings: each finding has a quote whose declared typo is in the finding's own words.

Usage:
    python -m data.generators.auto_check mri-0001 [...]     # exit 1 if any error
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from data.generators import note_facts as nf

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "data" / "scenarios"
NOTES = ROOT / "data" / "notes"

# generic and brand names of drugs a back-pain note might mention -> generic
DRUGS = {
    "ibuprofen": "ibuprofen", "advil": "ibuprofen", "motrin": "ibuprofen",
    "naproxen": "naproxen", "aleve": "naproxen", "naprosyn": "naproxen",
    "meloxicam": "meloxicam", "mobic": "meloxicam", "diclofenac": "diclofenac",
    "voltaren": "diclofenac", "celecoxib": "celecoxib", "celebrex": "celecoxib",
    "ketorolac": "ketorolac", "toradol": "ketorolac", "etodolac": "etodolac",
    "nabumetone": "nabumetone", "acetaminophen": "acetaminophen", "tylenol": "acetaminophen",
    "apap": "acetaminophen", "paracetamol": "acetaminophen",
    "cyclobenzaprine": "cyclobenzaprine", "flexeril": "cyclobenzaprine",
    "methocarbamol": "methocarbamol", "robaxin": "methocarbamol", "tizanidine": "tizanidine",
    "zanaflex": "tizanidine", "baclofen": "baclofen", "carisoprodol": "carisoprodol",
    "soma": "carisoprodol", "metaxalone": "metaxalone", "skelaxin": "metaxalone",
    "gabapentin": "gabapentin", "neurontin": "gabapentin", "pregabalin": "pregabalin",
    "lyrica": "pregabalin", "duloxetine": "duloxetine", "cymbalta": "duloxetine",
    "amitriptyline": "amitriptyline", "nortriptyline": "nortriptyline",
    "tramadol": "tramadol", "ultram": "tramadol", "oxycodone": "oxycodone",
    "percocet": "oxycodone", "hydrocodone": "hydrocodone", "norco": "hydrocodone",
    "vicodin": "hydrocodone", "morphine": "morphine", "codeine": "codeine",
    "prednisone": "prednisone", "methylprednisolone": "methylprednisolone",
    "medrol": "methylprednisolone", "dexamethasone": "dexamethasone",
    "lidocaine": "lidocaine", "lidoderm": "lidocaine",
    "methotrexate": "methotrexate", "tacrolimus": "tacrolimus",
}
DRUG_RX = re.compile(r"\b(" + "|".join(sorted(DRUGS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
PAIN_RX = re.compile(r"(?<![\d/])(\d{1,2})\s?(?:/|out of)\s?10\b(?!/)", re.IGNORECASE)
MMT_RX = re.compile(r"(?<![\d/.])([0-5])[+-]?\s?/\s?5(?![\d/])")
AGE_RX = re.compile(r"\b(\d{1,3})\s?(?:yo|y/o|y\.o\.|yr old|year old|-year-old|year-old|yoM|yoF|"
                    r"yo\s?[MF])\b", re.IGNORECASE)
# a drug strength, not a lab concentration ("CRP 14 mg/L", "B12 5 mg/mL" are not doses)
MG_RX = re.compile(r"\b(\d+(?:\.\d+)?)\s?mg\b(?!\s?/\s?(?:d?l|ml)\b)", re.IGNORECASE)
COUNT_RX = [
    re.compile(r"(?<![/\d])\b(\d{1,2})[ \t](?:total[ \t])?(?:PT[ \t]|physical therapy[ \t]|"
               r"therapy[ \t]|chiro(?:practic)?[ \t]|rehab[ \t]|treatment[ \t])?"
               r"(?:visits?|sessions?|treatments?|appts?|appointments?)\b", re.IGNORECASE),
    re.compile(r"\b(?:PT|physical therapy|therapy|chiro(?:practic)?|visits?|sessions?)\s?(?:x|×)"
               r"\s?(\d{1,2})\b(?!\s?(?:/|per|wk|week|day|min|rep|set|sec))", re.IGNORECASE),
]
ORDINAL_RX = re.compile(r"\b(?:visit|session|tx|treatment)\s?(?:#|no\.?\s?)?(\d{1,2})\b(?!\s?(?:x|/))",
                        re.IGNORECASE)
DATE_RXS = [
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b"), "mdy"),
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s(\d{1,2})"
                r"(?:st|nd|rd|th)?(?:,?\s(\d{4}))?\b"), "mon"),
]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
# "x3 days" has no word boundary before the 3, so an "x" may stand right before the number
DURATION_RX = re.compile(r"(?:\b|(?<=[xX]))(\d+(?:\.\d+)?)\s?(?:-\s?)?"
                         r"(days?|wks?|weeks?|mos?|months?|yrs?|years?)\b", re.IGNORECASE)
# durations that are plans or goals, not facts: "f/u in 2-3 wks", "LTG (6 weeks):", "POC x 6 wks",
# and prescription lengths: "TID w/ food x2 wks"
DURATION_SKIP = re.compile(r"(?:f/u|follow[- ]?up|RTC|return|recheck|re-?eval|reassess|\bin|every|"
                           r"\bq|per|/|next|within|STG|LTG|goals?|POC|plan(?: of care)?|by|"
                           r"frequency|duration|BID|TID|QID|qHS|food|meals)"
                           r"[\s(:,x~]*(?:\w+\s){0,1}~?"
                           r"(?:\d+\s?(?:-|–|to|or)\s?)?$", re.IGNORECASE)
INVENTED = [  # measurements the spec never provides, unless chart_data does
    ("vital signs", re.compile(r"\b(?:BP|blood pressure)\s*:?\s*\d{2,3}/\d{2,3}|\b(?:HR|pulse|RR|"
                               r"SpO2|O2 sat|sats?)\s*:?\s*\d{2,3}\b", re.IGNORECASE), None),
    ("temperature", re.compile(r"\b(?:temp|T)\s*:?\s*\d{2,3}(?:\.\d)?\s?(?:°|F\b|C\b|deg)", re.IGNORECASE),
     "vitals"),
    ("weight / BMI", re.compile(r"\b\d{2,3}(?:\.\d)?\s?(?:lbs?|kg|pounds)\b|\bBMI\s*:?\s*\d", re.IGNORECASE),
     "vitals"),
    ("outcome-measure score", re.compile(r"\b(?:ODI|Oswestry|NDI|LEFS|FABQ|PSFS|RMDQ|Roland)\D{0,12}"
                                         r"\d", re.IGNORECASE), None),
    ("range-of-motion degrees", re.compile(r"\b\d{1,3}\s?(?:°|deg\b|degrees)", re.IGNORECASE), None),
    ("percentage", re.compile(r"\b\d{1,3}\s?%"), "vitals"),
]
DISCHARGE_RX = re.compile(r"discharge summary|d/c summary|discharged (?:from|to)|discharge from "
                          r"(?:PT|physical therapy|therapy|chiro)|(?:PT|therapy|chiro)\s(?:d/c|discharge)|"
                          r"d/c(?:'d|ed)? (?:from|to) (?:PT|therapy|HEP|home)", re.IGNORECASE)
WRONG_SIDE = {
    "left": re.compile(r"\b(?:right|rt\.?|R)\s(?:leg|LE|lower extremity|buttock|calf|thigh|foot|"
                       r"hip|sciatica)", re.IGNORECASE),
    "right": re.compile(r"\b(?:left|lt\.?|L)\s(?:leg|LE|lower extremity|buttock|calf|thigh|foot|"
                        r"hip|sciatica)", re.IGNORECASE),
}


# wording of note_facts' briefing that a clinician would never write: pasted, not charted
BRIEFING = re.compile(r"before this note|functional limitation \(ADLs\)|of the course|visits so far on|"
                      r"pain score today|earlier pain score|symptom course despite|taking since|"
                      r"result of (?:physical therapy|chiropractic)|this note IS|"
                      r"for this back pain|course finished|started today\b(?! )|"
                      r"new Rx this visit|response NOT documented|"
                      r"\(\d+ days?\)|on it since|sx despite tx|still taking|"
                      r"(?:\d{1,2}/\d{1,2}/\d{2,4},\s*){3,}\d{1,2}/\d{1,2}/\d{2,4}|"
                      r"\bCPT\b|\bbill(?:ed|ing)\b|\bADLs:|activity mod:|course despite treatment|"
                      r"\w ?-> ?\w|background meds", re.IGNORECASE)
# shorthand used in running text (section headers like HPI / ROS and sigs like BID don't count); a
# long note with almost none of it reads as written by a machine
SHORTHAND = re.compile(r"\b(?:pt|hx|w/o?|d/c|f/u|s/p|c/o|LBP|HEP|NSAIDs?|bilat|LE|SLR|DTRs?|"
                       r"sx|tx|yo|y/o|prn|RTC|pt's|wks?|mos?|bc|d/t|c/w|"
                       r"neg|pos|ther ex|abd|lumb|L-?spine|eval)(?![\w])|\bx ?\d", re.IGNORECASE)
MIN_SHORTHAND = 4  # distinct forms, in notes over 600 characters
TYPO_MIN_CHARS = 800  # a note this long with no declared typo gets a warning
SHARED_SENTENCE = 50  # identical sentences this long in two notes get a warning (no copy_forward)
# texture must not change a treatment response or the symptom course
IMPROVE_RX = re.compile(r"\b(?:better|improv\w*|help(?:ed|s|ing|ful)?|eas(?:ed|es|ier|ing)|"
                        r"relie(?:f|ved)|less (?:pain|sore\w*))\b"
                        r"(?!\s+(?:with|when|if|after|by|on|lying|sitting|standing)\b)",
                        re.IGNORECASE)
OVERCLAIM_RX = re.compile(r"\b(?:resolv\w*|complete(?:ly)? reli\w*|full relief|much better|"
                          r"significant(?:ly)? (?:better|improv\w*|relief)|pain[- ]free)\b",
                          re.IGNORECASE)
PLAN_BEFORE = re.compile(r"(?:\bto|\bgoals?|expect\w*|hope\w*|\bwill|\bshould|\bmay|\baim\w*|"
                         r"\bif|benefit\w*|potential)\W+(?:[\w/]+\W+){0,2}$", re.IGNORECASE)
WEAK_BEFORE = re.compile(r"(?:\b(?:minimal(?:ly)?|marginal(?:ly)?|barely|any)|n't)\W+$",
                         re.IGNORECASE)
REHAB_RX = re.compile(r"\bPT\b|physical therapy|\btherapy\b|chiro\w*|adjustments?")
SYMPTOM_RX = re.compile(r"\b(?:pain|sx|symptoms?|LBP|back|leg)\b", re.IGNORECASE)


def problem(check: str, message: str, note: str | None = None, severity: str = "error") -> dict:
    return {"check": check, "severity": severity, "note": note, "message": message}


def load_notes(case_dir: Path) -> list[dict]:
    """Every saved note of a case: {"text", "meta"} in slot order."""
    notes = []
    for meta_path in sorted(case_dir.glob("note-*.evidence.json"),
                            key=lambda p: int(p.name.split(".")[0].split("-")[1])):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        text = (case_dir / f"{meta_path.name.split('.')[0]}.txt").read_text(encoding="utf-8")
        notes.append({"text": text, "meta": meta})
    return notes


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _words(text: str) -> set[str]:
    stop = {"the", "a", "an", "to", "of", "at", "than", "for", "on", "in", "and", "or", "with",
            "longer", "more", "any", "anything", "from", "his", "her", "their"}
    return {w for w in re.findall(r"[a-z]+", text.lower()) if w not in stop and len(w) > 2}


def _corrected(quote: str, typos: list[tuple[str, str]]) -> str:
    """The quote with each declared typo replaced by its intended word."""
    for typo, correct in typos:
        quote = re.sub(rf"(?<!\w){re.escape(typo)}(?!\w)", lambda _m, c=correct: c, quote)
    return quote


def _prompt_number(meta: dict) -> int:
    """The note-writer prompt version a saved note was written with ("note-writer-6" -> 6); a
    draft being checked before it is saved has no generation record and gets the newest rules."""
    version = (meta.get("generation") or {}).get("prompt_version")
    m = re.fullmatch(r"note-writer-(\d+)", version or "")
    return int(m.group(1)) if m else 10**6


def _misspells_finding(fact: dict, quote: str, typos: list[tuple[str, str]]) -> bool:
    """Whether a declared typo in `quote` is in the finding's own words: once corrected, it
    overlaps a hit of the finding's check (its topic lexicon, or its `any` / `all` patterns), so
    "asymetric reflexes" counts and "asymmetric reflexes, pt anxous" does not."""
    if not typos:
        return False
    by_typo = dict(typos)
    rx = re.compile("|".join(rf"(?<!\w){re.escape(t)}(?!\w)"
                             for t in sorted(by_typo, key=len, reverse=True)))
    fixed, spans, pos = [], [], 0
    for m in rx.finditer(quote):
        fixed.append(quote[pos:m.start()])
        start = sum(map(len, fixed))
        fixed.append(by_typo[m.group(0)])
        spans.append((start, start + len(by_typo[m.group(0)])))
        pos = m.end()
    fixed.append(quote[pos:])
    text = "".join(fixed)
    c = fact.get("check") or {}
    pats = [nf._COMPILED[t] for t in c.get("topics", [])]
    pats += [re.compile(p, re.IGNORECASE) for p in (*c.get("any", []), *c.get("all", []))]
    return any(h.start() < b and a < h.end()
               for p in pats for h in p.finditer(text) for a, b in spans)


def _states(fact: dict, quote: str) -> str | None:
    """None if `quote` states the fact per its check, else why not."""
    c = fact.get("check") or {}
    q = quote
    for rx in c.get("all", []):
        if not re.search(rx, q, re.IGNORECASE):
            return f"quote lacks /{rx}/"
    if c.get("any") and not any(re.search(rx, q, re.IGNORECASE) for rx in c["any"]):
        return f"quote matches none of {c['any']}"
    if "number" in c:
        n = c["number"]
        nums = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", q)}
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
        nums |= {float(v) for w, v in words.items() if re.search(rf"\b{w}\b", q, re.IGNORECASE)}
        if float(n) not in nums:
            return f"quote does not contain {n}"
    if c.get("words"):
        want = _words(c["words"])
        have = _words(q)
        if want and len(want & have) < max(1, (len(want) + 1) // 2):
            return f"quote shares too few words with {c['words']!r}"
    if c.get("onset") and not _mentions_onset(q, date.fromisoformat(c["onset"]), fact):
        return "quote gives neither the onset date nor a matching duration"
    if c.get("topics") and not any(nf._COMPILED[t].search(q) for t in c["topics"]):
        return f"quote mentions none of the topics {c['topics']}"
    if c.get("negated_topics"):
        hits = [h for h in nf.topic_hits(q) if h[0] in c["negated_topics"]]
        if not hits or not all(h[3] for h in hits):
            return "quote does not deny the finding"
    if c.get("no_number") and re.search(r"\d", q):
        return "quote gives a number for unquantified visits"
    return None


def _mentions_onset(quote: str, onset: date, fact: dict) -> bool:
    for d in _dates(quote, onset + timedelta(days=400)):
        if abs((d - onset).days) <= 1:
            return True
    when = fact.get("_when")
    if when:
        for days in _durations(quote):
            if _duration_ok(days[0], days[1], [(when - onset).days]):
                return True
    return False


def _dates(text: str, when: date) -> list[date]:
    out = []
    for rx, fmt in DATE_RXS:
        for m in rx.finditer(text):
            try:
                if fmt == "mdy":
                    y = int(m.group(3))
                    y = y + 2000 if y < 100 else y
                    out.append(date(y, int(m.group(1)), int(m.group(2))))
                elif fmt == "ymd":
                    out.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
                else:
                    mon = MONTHS[m.group(1).lower()[:3]]
                    y = int(m.group(3)) if m.group(3) else when.year
                    d = date(y, mon, int(m.group(2)))
                    if not m.group(3) and d > when:
                        d = date(y - 1, mon, int(m.group(2)))
                    out.append(d)
            except ValueError:
                continue
    return out


def _durations(text: str) -> list[tuple[float, str, int]]:
    out = []
    for m in DURATION_RX.finditer(text):
        if DURATION_SKIP.search(text[max(0, m.start() - 14):m.start()]):
            continue
        out.append((float(m.group(1)), m.group(2).lower(), m.start()))
    return out


def _duration_ok(value: float, unit: str, intervals: list[int]) -> bool:
    days, tol = {"d": (1, 2), "w": (7, 7), "m": (30.4, 20), "y": (365, 183)}[unit[0]]
    return any(abs(value * days - i) <= tol for i in intervals)


def check_note(spec: dict, note: dict, permitted: dict | None = None) -> list[dict]:
    """Problems with one note (text + meta from note_writer)."""
    meta, text = note["meta"], note["text"]
    slot, ctx = meta["slot"], meta["patient"]
    name = slot["slot_id"]
    when = date.fromisoformat(slot["date"])
    out: list[dict] = []
    facts = {f["id"]: f for f in nf.facts_for(spec, slot, ctx)}
    for f in facts.values():
        f["_when"] = when
    surname = slot["author"]["name"].split()[-1]
    if not re.search(rf"\b{re.escape(surname)}\b", text, re.IGNORECASE):
        out.append(problem("author", f"the note never names its author ({slot['author']['name']}); "
                           "sign or head it with that name", name))

    # 1. evidence quotes
    quoted: dict[str, list[str]] = {}
    for ev in meta["evidence"]:
        q = ev["quote"]
        if not q or q not in text:
            out.append(problem("evidence_verbatim", f"quote for {ev['fact']} is not in the note: "
                               f"{q!r}", name))
            continue
        if text[ev["start"]:ev["end"]] != q:
            out.append(problem("evidence_offsets", f"offsets for {ev['fact']} do not match", name))
        if ev["fact"] not in facts:
            out.append(problem("evidence_fact", f"evidence names unknown fact {ev['fact']}", name))
            continue
        quoted.setdefault(ev["fact"], []).append(q)
    typos = [(x.get("typo", ""), x.get("correct", "")) for x in meta.get("typos", [])
             if x.get("typo")]
    misspelled = "misspelled_findings" in spec["documentation"]["doc_style"]
    for fid, f in facts.items():
        if fid in quoted:
            # a declared typo stands for its correction ("asymetric achiles reflex")
            reasons = [_states(f, _corrected(q, typos)) for q in quoted[fid]]
            if misspelled and fid.startswith("finding:") and not any(
                    _misspells_finding(f, q, typos) for q in quoted[fid]):
                out.append(problem("misspelling", f"{fid}: doc style misspelled_findings, but no "
                                   "quote of this finding has a declared misspelling in the "
                                   "finding's own words", name))
            if all(reasons):
                out.append(problem("evidence_states_fact", f"{fid}: {reasons[0]} "
                                   f"({quoted[fid][0]!r}; fact: {f['text']})", name))
        elif f["required"]:
            out.append(problem("required_fact", f"required fact {fid} has no evidence quote "
                               f"({f['text']})", name))

    if _prompt_number(meta) >= nf.CATEGORY_NAME_PROMPT:
        for m in nf.CATEGORY_NAME_RX.finditer(text):
            out.append(problem("category_name", f"{m.group(0)!r} is the answer key's finding "
                               "category, not charting; chart the finding in clinical words", name))
    for m in BRIEFING.finditer(text):
        out.append(problem("pasted_briefing", f"{m.group(0)!r} is the writer's briefing wording, "
                           "not charting; rewrite it as a clinician would", name))
    forms = {m.group(0).lower().replace(" ", "") for m in SHORTHAND.finditer(text)}
    # radiology reports are dictated and formal, so they are not expected to use clinic shorthand
    if len(text) > 600 and len(forms) < MIN_SHORTHAND and slot["kind"] != "radiology":
        out.append(problem("too_clean", f"only {len(forms)} kinds of clinical shorthand "
                           f"({sorted(forms)}); real notes use abbreviations (pt, hx, w/, f/u, ...)",
                           name))
    out += check_typos(spec, slot, text, meta.get("typos", []))
    out += check_numbers(spec, slot, ctx, text, when, facts)
    out += check_content(spec, slot, text, when, permitted)
    out += check_responses(spec, slot, text)
    return out


def check_responses(spec: dict, slot: dict, text: str) -> list[dict]:
    """Texture must not touch a criterion fact: no improvement wording attached to a treatment that
    gave no relief or whose response is undocumented, no over-claiming a partial response, and no
    improving symptoms when the spec's course is unchanged or worsening. Each improvement word is
    attributed to the nearest treatment named before it in its sentence."""
    name, out = slot["slot_id"], []
    conflicts = spec["documentation"].get("conflicts", [])
    skip_trials = {c.get("trial") for c in conflicts if c["fact"] == "medication_outcome"}
    outcome: dict[str, str | None] = {}
    for i, t in enumerate(spec["medication_trials"]):
        drug = DRUGS.get(nf._drug(t["name"]), nf._drug(t["name"]))
        value = None if i in skip_trials else t["outcome"]
        outcome[drug] = value if outcome.get(drug, value) == value else None
    rehab = {c["outcome"] for c in spec["rehab_courses"]}
    outcome["_rehab"] = rehab.pop() if len(rehab) == 1 else None
    course = spec["episode"]["symptom_course"]
    for m in re.finditer(r"[^.;!?\n]+", text):
        s = m.group(0)
        mentions = sorted([(d.start(), DRUGS[d.group(1).lower()]) for d in DRUG_RX.finditer(s)]
                          + [(r.start(), "_rehab") for r in REHAB_RX.finditer(s)])
        hits = ([(h, False) for h in IMPROVE_RX.finditer(s)]
                + [(h, True) for h in OVERCLAIM_RX.finditer(s)])
        for h, overclaim in hits:
            before = s[:h.start()]
            if (nf.negated(s, h.start(), h.end(), after=False) or PLAN_BEFORE.search(before)
                    or WEAK_BEFORE.search(before)):
                continue
            prior = [t for p, t in mentions if p < h.start()]
            target = prior[-1] if prior else (mentions[0][1] if mentions else None)
            ctx = _clean(s)
            if target is None:
                if course != "improving" and SYMPTOM_RX.search(s):
                    out.append(problem("response_drift", f"{h.group(0)!r} but the spec's symptom "
                                       f"course is {course}: ...{ctx}...", name))
                continue
            value = outcome.get(target)
            what = "PT / rehab" if target == "_rehab" else target
            if value in ("no_relief", "undocumented") or (value == "partial" and overclaim):
                said = {"no_relief": "gave no relief", "undocumented": "has no documented response",
                        "partial": "gave only partial relief"}[value]
                out.append(problem("response_drift", f"{h.group(0)!r} attached to {what}, which "
                                   f"{said} in the spec: ...{ctx}...", name))
    return out


def check_typos(spec: dict, slot: dict, text: str, typos: list[dict]) -> list[dict]:
    """Declared typos must be real (in the note, differ from the intended word) and must not touch
    a drug name or a number; a long note with none gets a warning."""
    name, out = slot["slot_id"], []
    drugs = set(DRUGS) | {nf._drug(t["name"]) for t in spec["medication_trials"]}
    for x in typos:
        typo, correct = x.get("typo", ""), x.get("correct", "")
        if not typo or not re.search(rf"(?<!\w){re.escape(typo)}(?!\w)", text):
            out.append(problem("typo", f"declared typo {typo!r} is not in the note", name))
        elif typo.lower() == correct.lower():
            out.append(problem("typo", f"declared typo {typo!r} equals its correction", name))
        elif re.search(r"\d", typo + correct) or correct.lower() in drugs:
            out.append(problem("typo", f"typo {typo!r} touches a number or drug name ({correct!r})",
                               name))
    if len(text) > TYPO_MIN_CHARS and not typos:
        out.append(problem("typo", f"a {len(text)}-character note with no typos", name,
                           severity="warning"))
    return out


def check_numbers(spec: dict, slot: dict, ctx: dict, text: str, when: date,
                  facts: dict) -> list[dict]:
    name, out = slot["slot_id"], []
    scores = {s["score"] for s in spec["episode"]["pain_scores"]
              if nf.day(spec, s["days_before_request"]) <= when}
    for m in PAIN_RX.finditer(text):
        if int(m.group(1)) not in scores:
            out.append(problem("pain_score", f"pain score {m.group(0)!r} is not a spec score on or "
                               f"before {when} ({sorted(scores)})", name))
    weak = {int(f["value"]) for f in spec["findings"] if f["finding"] == "muscle_weakness"
            and "note" in nf.documented_in(f) and nf.day(spec, f["days_before_request"]) <= when}
    for m in MMT_RX.finditer(text):
        if int(m.group(1)) != 5 and int(m.group(1)) not in weak:
            out.append(problem("strength_grade", f"strength {m.group(0)!r} not in the spec", name))
    for m in AGE_RX.finditer(text):
        if int(m.group(1)) != ctx["age"]:
            out.append(problem("age", f"age {m.group(0)!r}; patient is {ctx['age']}", name))

    allowed_drugs = {nf._drug(t["name"]) for t in spec["medication_trials"]
                     if nf.day(spec, t["start_days_before_request"]) <= when}
    allowed_drugs |= {nf._drug(m["name"]) for m in (spec.get("chart_data") or {})
                      .get("background_meds", [])}
    allowed_drugs |= {DRUGS.get(w.lower(), w.lower()) for m in ctx.get("medications", [])
                      for w in re.findall(r"[A-Za-z]+", m)}
    for m in DRUG_RX.finditer(text):
        generic = DRUGS[m.group(1).lower()]
        if generic not in allowed_drugs:
            out.append(problem("medication", f"mentions {m.group(1)!r}, which is not a spec trial "
                               "or a background medication", name))
    strengths = {nf._strength(t["name"]) for t in spec["medication_trials"]}
    strengths |= {nf._strength(m["name"]) for m in (spec.get("chart_data") or {})
                  .get("background_meds", [])}
    strengths |= {s for m in ctx.get("medications", []) for s in re.findall(r"(\d+(?:\.\d+)?) ?MG", m,
                                                                            re.IGNORECASE)}
    for m in MG_RX.finditer(text):
        if m.group(1) not in strengths and str(float(m.group(1))).rstrip("0").rstrip(".") \
                not in strengths:
            out.append(problem("dose", f"dose {m.group(0)!r} matches no spec or background "
                               "medication", name))

    counts: set[int] = set()
    ordinals = 0
    for c, course in enumerate(spec["rehab_courses"]):
        done = [v for v in course["visits_days_before_request"] if nf.day(spec, v) <= when]
        hit = nf.conflict_value(spec, slot, "rehab_visit_count", course=c)
        # a note that states a conflicting count never also states (or numbers visits up to) FHIR's
        counts.add(hit[0] if hit else len(done))
        ordinals = max(ordinals, min(len(done), hit[0]) if hit else len(done))
        if slot["kind"].startswith("rehab"):
            counts.add(len(course["visits_days_before_request"]))  # plan of care
    for rx in COUNT_RX:
        for m in rx.finditer(text):
            if int(m.group(1)) not in counts:
                out.append(problem("visit_count", f"visit count {m.group(0)!r} matches no spec "
                                   f"count ({sorted(counts)})", name))
    for m in ORDINAL_RX.finditer(text):
        if not 1 <= int(m.group(1)) <= max(ordinals, 1):
            out.append(problem("visit_number", f"{m.group(0)!r} but only {ordinals} visits by "
                               "this date", name))

    known = nf.known_dates(spec, when) | {date.fromisoformat(ctx["birth_date"])}
    known |= {date.fromisoformat(d) for d in ctx.get("context_dates", [])}
    for d in _dates(text, when):
        if d > when:
            out.append(problem("date", f"date {d} is after the note ({when})", name))
        elif d not in known:
            out.append(problem("date", f"date {d} is not a spec date", name))
    anchors = sorted(known | {when})
    intervals = sorted({abs((a - b).days) for a in anchors for b in anchors})
    for value, unit, pos in _durations(text):
        if not _duration_ok(value, unit, intervals):
            out.append(problem("duration", f"duration {text[pos:pos + 20]!r} matches no interval "
                               "between known dates", name))

    chart = spec.get("chart_data") or {}
    for label, rx, kind in INVENTED:
        if kind and chart.get(kind):
            continue
        for m in rx.finditer(text):
            out.append(problem("invented_measurement", f"{label} {m.group(0)!r} is not in the spec",
                               name))
    lat = spec["episode"]["laterality"]
    if lat in WRONG_SIDE and spec["episode"]["pain_type"] != "axial":
        for m in WRONG_SIDE[lat].finditer(text):
            if not nf.negated(text, m.start(), m.end()):
                out.append(problem("laterality", f"{m.group(0)!r} but the spec's pain is {lat}",
                                   name))
    return out


def check_content(spec: dict, slot: dict, text: str, when: date,
                  permitted: dict | None = None) -> list[dict]:
    name, out = slot["slot_id"], []
    permitted = nf.permitted_topics(spec, when) if permitted is None else permitted
    present = {t for _, f in nf.note_findings(spec) for t in nf.finding_topics(f["finding"])}
    hidden = {t for f in nf.fhir_only_findings(spec) for t in nf.finding_topics(f["finding"])}
    hidden -= present
    denied_ok = set()
    for c in spec["documentation"].get("conflicts", []):
        if c["fact"] == "finding_present":
            denied_ok |= nf.finding_topics(c["finding"])
    # the spec's own imaging impressions, where the note repeats them word for word: "No acute
    # fracture" in an X-ray after a fall negates the fracture, not the spec's trauma finding
    impression_spans = []
    for item in (spec.get("chart_data") or {}).get("imaging", []):
        imp = item.get("impression", "").strip()
        i = text.find(imp) if imp else -1
        while i != -1:
            impression_spans.append((i, i + len(imp)))
            i = text.find(imp, i + 1)
    for topic, start, end, neg in nf.topic_hits(text):
        term = text[start:end]
        ctx = _clean(text[max(0, start - 40):end + 25])
        in_impression = any(a <= start and end <= b for a, b in impression_spans)
        if topic in hidden:
            out.append(problem("fhir_only_in_note", f"{term!r} ({topic}): that finding is "
                               f"documented only in FHIR and must not be in any note: ...{ctx}...",
                               name))
        elif neg and topic in present and topic not in denied_ok and not in_impression:
            out.append(problem("negates_spec_finding", f"negated {term!r} ({topic}) but the spec "
                               f"has that finding: ...{ctx}...", name))
        elif not neg and topic not in permitted and not nf.mention_ok(spec, topic, text, start,
                                                                       end):
            out.append(problem("forbidden_content", f"{term!r} ({topic}) is not in the spec: "
                               f"...{ctx}...", name))

    courses = spec["rehab_courses"]
    ok = any(c["discharge_summary"] and c["visits_days_before_request"]
             and nf.day(spec, min(c["visits_days_before_request"])) <= when for c in courses)
    for m in DISCHARGE_RX.finditer(text):
        if not ok and not nf.negated(text, m.start(), m.end()):
            out.append(problem("discharge_summary", f"{m.group(0)!r} but the spec has no "
                               "discharge summary (by this date)", name))
    return out


def check_case(spec: dict, notes: list[dict]) -> dict:
    """The auto-check report for one case."""
    problems: list[dict] = []
    for note in notes:
        problems += check_note(spec, note)
    slots = [n["meta"]["slot"] for n in notes]
    if len(notes) != spec["documentation"]["notes_count"]:
        problems.append(problem("notes_count", f"{len(notes)} notes, spec says "
                                f"{spec['documentation']['notes_count']}"))
    if (any(s["kind"] == "rehab_discharge" for s in slots)
            and not any(c["discharge_summary"] for c in spec["rehab_courses"])):
        problems.append(problem("discharge_summary", "a discharge-summary note exists but no "
                                "rehab course has discharge_summary: true"))
    for j, c in enumerate(spec["documentation"].get("conflicts", [])):
        for k, src in enumerate(c.get("sources", [])):
            if src in ("fhir", "patient"):
                continue
            fid = f"conflict:{j}:{k}" if c["fact"] != "rehab_visits_unquantified" \
                else f"conflict:{j}:unquantified"
            if not any(ev["fact"] == fid for n in notes for ev in n["meta"]["evidence"]):
                value = c["values"][k] if k < len(c.get("values", [])) else "unquantified"
                problems.append(problem("conflict", f"conflict {j} ({c['fact']}) value {value!r} "
                                        f"does not appear in any {src}"))
    if "copy_forward" not in spec["documentation"]["doc_style"]:
        problems += shared_sentences(notes)
    if "copy_forward" in spec["documentation"]["doc_style"]:
        texts = [n["text"] for n in notes]
        if not any(_shares_block(texts[i], texts[:i]) for i in range(1, len(texts))):
            problems.append(problem("copy_forward", "doc_style copy_forward but no note copies a "
                                    "block from an earlier one", severity="warning"))
    errors = [p for p in problems if p["severity"] == "error"]
    return {"case_id": spec["case_id"], "notes": len(notes),
            "evidence_quotes": sum(len(n["meta"]["evidence"]) for n in notes),
            "errors": len(errors), "warnings": len(problems) - len(errors), "problems": problems}


def _sentences(text: str) -> list[str]:
    text = re.sub(r'"[^"\n]*"', " ", text)  # direct patient quotes may repeat
    return [_clean(s) for s in re.split(r"[.;!?\n]+", text) if len(_clean(s)) >= SHARED_SENTENCE]


def shared_sentences(notes: list[dict]) -> list[dict]:
    """Warnings for long sentences repeated word for word from an earlier note."""
    out, seen = [], {}
    for n in notes:
        name = n["meta"]["slot"]["slot_id"]
        for s in _sentences(n["text"]):
            key = s.lower()
            if key in seen and seen[key] != name:
                out.append(problem("shared_sentence", f"repeats a sentence from {seen[key]}: {s!r}",
                                   name, severity="warning"))
            seen.setdefault(key, name)
    return out


def _shares_block(text: str, earlier: list[str], size: int = 80) -> bool:
    flat = _clean(text)
    return any(flat[i:i + size] in _clean(e) for e in earlier
               for i in range(0, max(0, len(flat) - size), 20))


def render(report: dict) -> str:
    lines = [(f"{report['case_id']}: {report['notes']} notes, {report['evidence_quotes']} evidence "
             f"quotes, {report['errors']} error(s), {report['warnings']} warning(s)")]
    for p in report["problems"]:
        where = f" [{p['note']}]" if p["note"] else ""
        lines.append(f"  {p['severity'].upper():7s} {p['check']}{where}: {p['message']}")
    if not report["problems"]:
        lines.append("  all checks passed")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="+")
    ap.add_argument("--scenarios-dir", type=Path, default=SCENARIOS)
    ap.add_argument("--notes-dir", type=Path, default=NOTES)
    args = ap.parse_args(argv)
    failed = False
    for case in args.cases:
        spec = json.loads((args.scenarios_dir / f"{case}.json").read_text(encoding="utf-8"))
        notes = load_notes(args.notes_dir / case)
        if not notes:
            print(f"{case}: no notes in {args.notes_dir / case}")
            failed = True
            continue
        report = check_case(spec, notes)
        print(render(report))
        failed |= report["errors"] > 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
