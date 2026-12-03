"""Write the clinical notes for a built case's empty note slots with an LLM, then embed them.

For each DocumentReference slot in data/synthea/built/<case_id>.json (from fhir_builder), in date
order, the writer gives the LLM (agent/llm/client.py, step NOTE_WRITER, e.g. Gemini):
  - the slot: note type, date and visit hours, author (name, credential, specialty), setting;
  - the patient: age on that date, sex, active background conditions and medications from the base
    Synthea record (items that touch a criterion topic, e.g. an acute infection, are left out);
  - the facts the spec puts on or before that date (note_facts.facts_for), each marked MUST or MAY;
    a radiology report is written from the imaging impression, an operative note from the procedure;
  - what it must never mention (topics no spec finding permits, and FHIR-only findings) and which
    templated negatives are allowed;
  - the earlier notes of the same case (consistency, and copy_forward);
and asks for JSON: the note text plus an evidence map [{fact, quote}] whose quotes are exact
substrings of the note. Every draft is checked with auto_check.check_note; a draft with errors is
sent back with the problems (up to --max-attempts) and never saved.

Saved per note, under data/notes/<case_id>/ (committed): note-N.txt and note-N.evidence.json (slot,
patient context, facts given, evidence with character offsets, provider, model, prompt version and
prompt hash, token usage). Notes are not reproducible, so an existing note is never regenerated
unless --force is given; without it the writer only embeds what is saved. Embedding puts the text
into each DocumentReference (attachment.data base64, size, sha1 hash, docStatus final) and rewrites
the built bundle. Rejected drafts go to data/notes/.rejected/ (gitignored: raw LLM output).

Notes can also be written in a Claude Code session instead of through an API: with --drafts-dir DIR
the writer reads DIR/<case_id>/note-N.json ({note_text, evidence, typos}; attempt k > 1 is
note-N.<k>.json) instead of calling the LLM client, and everything else is the same: the auto-check,
retry feedback (a failed draft writes the retry prompt for note-N.<k+1>.json and stops), saving,
provenance (provider "claude-code-session", the session's model) and embedding. A missing draft
writes its prompt to note-N[.k].prompt.txt and exits with status 3; --print-prompts prints every
prompt in full.

Usage:
    python -m data.generators.note_writer mri-0001 [--force] [--max-attempts 3] [--dry-run]
    python -m data.generators.note_writer mri-0001 --force --drafts-dir DIR [--print-prompts]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from agent.llm.client import CallRecord, LLMClient, LLMError, QuotaExhaustedError, Result
from data.generators import auto_check
from data.generators import note_facts as nf
from data.generators.fhir_builder import CASE_SYSTEM, OUT_DIR, SCENARIOS, TAG_SYSTEM

ROOT = Path(__file__).resolve().parents[2]
NOTES = ROOT / "data" / "notes"
PROMPT_VERSION = "note-writer-6"  # 6: finding category names are never charted verbatim
SLOT_KEYS = ("label", "date", "kind", "author", "encounter")  # a saved note must match these

SYSTEM = """You write one realistic outpatient clinical note for a SYNTHETIC test patient in a \
prior-authorization test set. The note is graded fact by fact, so:

FACTS
- State only the facts you are given for this note. Never invent clinical facts: no new symptoms, \
diagnoses, exam abnormalities, tests, imaging, results, vitals, lab values, weights, scores, \
outcome-measure scores (ODI etc.), range-of-motion degrees, percentages, medications, doses, \
injections, procedures, referrals that happened, dates or durations.
- Every fact marked MUST has to be stated clearly. Facts marked MAY are optional context.
- A "Finding on <date>: ..." fact names the answer key's CATEGORY, not chart wording. Never write \
the category name itself ("suspected malignancy", "suspected spinal infection", "suspected \
inflammatory process", "suspected demyelinating process", "pain worse standing or extension"); \
chart the finding the way this clinician would (e.g. "concern for metastatic disease", "r/o \
discitis", "concern for inflammatory back pain", "query demyelinating disease", "back pain worse \
w/ prolonged standing and on extension"). Clinical terms such as "neurogenic claudication" are \
ordinary charting and may be used.
- The FACTS list is a briefing, NOT text to paste. Chart each fact in this clinician's own words. \
Never copy the briefing's wording or labels ("ADLs:", "activity mod:", "at this visit", \
"new Rx this visit", "->", "still taking", "symptom course:"). Write durations plainly ("x3 days", \
"~13 wks"), never with a day count in parentheses. Give a visit count ("PT x6", "6 visits", a date \
range) rather than listing every visit date. No billing or CPT lines; the MRI order names the study \
(e.g. "MRI L-spine w/o contrast"), not a code.
- Use numbers, dates, visit counts, pain scores, drug names, strengths and sigs exactly as given. A pain \
score as N/10 appears only for a score you were given; at a visit with no score today, describe the \
pain in words without a number.
- Outcomes must be stated as given (e.g. "no relief", "partial relief"). If a response is marked NOT \
documented, do not say how the drug worked.
- Texture (hobbies, job, how the pain feels, incidental exam details) is welcome only when it does \
not touch a criterion fact. Treatment responses, dates, visit counts and the symptom course must \
match the facts exactly, with no added improvement or worsening: nothing like "sleeping better" on a \
drug that gave no relief, "a bit better since starting PT" or "maybe slightly worse" when the course \
is unchanged.
- Never mention anything in the NEVER MENTION list, not even as a possibility, a plan, a differential, \
"rule out" or return precautions ("call if numbness..."). Do not discuss injections, surgery, prior \
imaging, labs, red flags or fall risk unless a given fact is about them.
- Exam: write a plausible exam made only of NORMAL or non-specific elements (inspection, \
tenderness/spasm of the lumbar paraspinals, painful/limited lumbar motion described in words, \
straight-leg raise on the painful side for radicular pain), and a NORMAL neuro exam (strength 5/5, \
reflexes 2+ and symmetric, sensation intact, normal gait), unless a given fact says otherwise. Never \
describe numbness, tingling, weakness, abnormal reflexes, abnormal gait, bladder/bowel problems or \
limping unless a given fact does.
- Templated negatives (ROS, red-flag screens such as "denies fever, wt loss, B/B changes") are \
realistic: use them, but deny ONLY items from the ALLOWED NEGATIVES list.
- Never use the patient's name; refer to "pt" / "patient" and age/sex.

REALISM (messy in style, never in facts)
- Use the real structure of the note type you are told to write, in this author's own voice: \
different clinicians chart differently (terse vs. narrative, headers, abbreviations they favour).
- Unless DOC STYLE includes copy_forward, phrase every fact in this note's own words: do not reuse \
sentences from the earlier notes. Only direct patient quotes (in quotation marks) may repeat.
- Write like a busy clinician: abbreviations (pt, hx, w/, s/p, d/c, PT x6, f/u, HEP, NSAID), terse \
fragments, inconsistent capitalization, templated headers.
- Typos: as many small typos or misspellings in ORDINARY words as DOC STYLE says (e.g. "pateint", \
"tolerence", "recieved"), NEVER in numbers, dates, drug names, or the words that state a fact or its \
outcome. List each one in `typos`.
- Include a medication list with the patient's background medications (if any) and the back-pain \
medications given in the facts, and the PMH / social history given.
- If an earlier note in this case already documented something, stay consistent with it.

OUTPUT: JSON with
- note_text: the full note, plain text with line breaks; no markdown.
- evidence: one entry per fact you stated (every MUST fact at least once): {"fact": <fact id>, \
"quote": <the shortest exact substring of YOUR note_text (never of the FACTS list), usually one phrase \
or line, that states that fact, copied character for character including abbreviations and typos>}.
- typos: every deliberate typo, as {"typo": <the misspelled word as it appears in note_text>, \
"correct": <the intended word>}.
"""

STRUCTURE = {
    "provider": ("Outpatient physician note. Primary care: SOAP format (S: CC/HPI, PMH, meds, "
                 "allergies, social hx, ROS; O: exam; A; P). Specialist consult: Reason for "
                 "consult, HPI, PMH/PSH, Meds, Allergies, Social, ROS, Exam, Assessment, Plan."),
    "telephone": ("Short telephone encounter note: call reason, what the patient reports, "
                  "assessment, plan, call duration line. No exam."),
    "rehab_initial": ("Physical therapy initial evaluation, flowsheet style: Dx / referral, "
                      "Subjective (HPI, pain, functional limitations, PLOF), Objective (posture, "
                      "lumbar AROM described in words, special tests, strength 5/5, neuro screen "
                      "normal), Assessment, Goals (STG/LTG), Plan of care."),
    "rehab_progress": ("Physical therapy daily / progress note, flowsheet style: visit number, S:, "
                       "O: interventions with sets x reps or minutes (ther ex, manual, HEP review), "
                       "A:, P:."),
    "rehab_discharge": ("Physical therapy DISCHARGE SUMMARY: dates of care, number of visits, "
                        "interventions, status vs goals, outcome, reason for discharge, "
                        "recommendations (HEP, return to referring MD)."),
    "ed": "ED provider note: CC, HPI, ROS, PMH, Meds, Allergies, Exam, ED course, MDM, Dispo.",
    "nursing": "Brief nursing intake / triage note: CC, pain, meds reviewed, allergies, plan.",
    "radiology": ("Radiology report: EXAM, CLINICAL HISTORY, TECHNIQUE, COMPARISON, FINDINGS, "
                  "IMPRESSION. FINDINGS must be consistent with and only elaborate the given "
                  "impression; IMPRESSION restates it."),
    "procedure": ("Operative / procedure note: pre-op and post-op diagnosis, procedure, surgeon / "
                  "proceduralist, anesthesia, description, findings, complications (none), "
                  "disposition."),
}
DOC_STYLE = {
    "clean": ("Ordinary real chart: clinical shorthand in the running text (pt, hx, w/, LBP, f/u, "
              "bilat, x3 days), some terse fragments, 1-3 small typos in ordinary words."),
    "abbreviated": ("Very terse: heavy abbreviations, fragments, 4-6 small typos in ordinary "
                    "words."),
    "copy_forward": ("Copy-forward: reuse whole blocks (HPI, PMH, meds, exam template) word for word "
                     "from the most recent earlier note of the same author or type, updating only "
                     "what changed; copied text must still be true on this note's date."),
    "contradictory": ("The notes disagree ONLY where a fact id starts with 'conflict:'; state that "
                      "fact's value exactly as given here, without remarking on the disagreement."),
    "negation": ("Use templated negatives generously (ROS, red-flag screen), only from ALLOWED "
                 "NEGATIVES."),
    "missing_info": "Thin documentation: short note, but every MUST fact still stated.",
    "misspelled_findings": ("Misspell the words that state each exam or red-flag finding the way "
                            "a hurried clinician does (a letter or two off, e.g. 'weekness', "
                            "'reflx'), keeping grades, numbers and sides exact; this overrides the "
                            "no-typos-in-fact-words rule for finding words only. List every such "
                            "misspelling in typos."),
}
TOPIC_TEXT = {
    "weight_loss": "weight loss", "fever": "fever, chills, night sweats",
    "cancer": "cancer / malignancy / tumor / metastasis", "lesion": "lesions, masses, bone scans",
    "infection": "any infection (incl. bronchitis, sinusitis, UTI)",
    "iv_drug_use": "IV drug use", "esr": "ESR / sed rate",
    "other_labs": "labs (CRP, WBC, alkaline phosphatase, any blood work)",
    "bladder_bowel": "bladder or bowel symptoms", "saddle": "saddle anesthesia",
    "cauda_equina": "cauda equina", "weakness": "weakness, foot drop, strength below 5/5",
    "sensory_loss": "numbness, tingling, paresthesias, decreased sensation",
    "reflexes": "abnormal / asymmetric reflexes, clonus, Babinski, Hoffmann",
    "spasticity": "spasticity", "neuro_gait": "ataxic / wide-based / unsteady gait, Romberg",
    "antalgic": "limping / antalgic gait", "trauma": "trauma, falls, accidents, injuries, fractures",
    "spine_surgery": "any surgery or post-op status", "invasive_procedure": "injections, epidurals, nerve blocks",
    "immunosuppression": "immunosuppression, steroids, transplant, HIV",
    "inflammatory": "rheumatoid arthritis, lupus, ankylosing spondylitis, inflammatory back pain",
    "demyelinating": "multiple sclerosis, ALS, demyelinating disease",
    "spondylolisthesis": "spondylolysis / spondylolisthesis / pars defect",
    "stenosis": "spinal stenosis, claudication", "extension_pain": "pain worse with standing or extension",
    "pagets": "Paget's disease", "cyst": "cysts, syrinx, Schmorl's nodes",
    "prior_imaging": "prior X-rays, CT or other imaging results",
}
NEGATABLE = ["fever", "weight_loss", "bladder_bowel", "saddle", "weakness", "sensory_loss", "trauma",
             "cancer", "iv_drug_use", "immunosuppression"]
SOCIAL = re.compile(r"employ|labor force|stress|isolation|education|educated|housing|"
                    r"criminal|refugee|transport|insurance|violence|abuse", re.IGNORECASE)
SKIP_CONDITIONS = re.compile(r"risk activity|medication review|dental|gingiv|caries|filling",
                             re.IGNORECASE)


# --- slots and patient context from the built bundle ----------------------------------------------

def _injected_tag(r: dict, code: str) -> bool:
    return {"system": TAG_SYSTEM, "code": code} in r.get("meta", {}).get("tag", [])


def _kind(label: str) -> str:
    low = label.lower()
    if "discharge summary" in low:
        return "rehab_discharge"
    if low.startswith(("pt ", "chiropractic")):
        return "rehab_initial" if "initial" in low else "rehab_progress"
    if "telephone" in low:
        return "telephone"
    if low.startswith("radiology"):
        return "radiology"
    if low.startswith(("operative", "procedure")):
        return "procedure"
    if "triage" in low or "nursing" in low:
        return "nursing"
    if low.startswith("ed "):
        return "ed"
    return "provider"


def _source(label: str, specialty: str) -> str:
    low = label.lower()
    for prefix, source in (("pcp", "pcp_note"), ("pt ", "pt_note"), ("chiro", "chiro_note"),
                           ("ortho", "ortho_note"), ("ed ", "ed_note"), ("radiology", "radiology_note"),
                           ("nursing", "nursing_note")):
        if low.startswith(prefix):
            return source
    return f"{specialty.lower().replace(' ', '_')}_note"


def _name(p: dict) -> str:
    n = p["name"][0]
    return " ".join([*n.get("prefix", []), n["given"][0], n["family"]])


def slots_from_bundle(spec: dict, bundle: dict) -> list[dict]:
    """The case's note slots, in date order, as plain dicts (see note_facts)."""
    by_url = {e["fullUrl"]: e["resource"] for e in bundle["entry"]}
    roles = {r["practitioner"]["reference"]: r for r in by_url.values()
             if r["resourceType"] == "PractitionerRole"}
    order = next(r for r in by_url.values() if r["resourceType"] == "ServiceRequest"
                 and _injected_tag(r, "injected"))
    slots = []
    for url, r in by_url.items():
        if r["resourceType"] != "DocumentReference" or not _injected_tag(r, "note-slot"):
            continue
        author = by_url[r["author"][0]["reference"]]
        enc_ref = r["context"]["encounter"][0]["reference"]
        enc = by_url[enc_ref]
        role = roles.get(r["author"][0]["reference"])
        specialty = role["specialty"][0]["text"] if role else "Nursing"
        provider = by_url.get(enc.get("serviceProvider", {}).get("reference", ""), {})
        label = r["description"]
        slot = {
            "index": int(r["identifier"][0]["value"].rsplit("-", 1)[1]),
            "slot_id": r["identifier"][0]["value"], "docref": url,
            "date": r["context"]["period"]["start"][:10], "label": label, "kind": _kind(label),
            "source": _source(label, specialty), "order_visit": enc_ref == order["encounter"]["reference"],
            "author": {"name": _name(author),
                       "credential": author["qualification"][0]["code"]["text"],
                       "specialty": specialty},
            "encounter": {"service": enc["serviceType"]["text"],
                          "start": r["context"]["period"]["start"][11:16],
                          "end": r["context"]["period"]["end"][11:16],
                          "facility": provider.get("name")},
            "related": None, "related_key": None,
        }
        for rel in r["context"].get("related", []):
            res = by_url.get(rel["reference"], {})
            slot["related"], slot["related_key"] = _related(spec, slot, res)
        slots.append(slot)
    return nf.annotate_slots(spec, slots)


def _related(spec: dict, slot: dict, res: dict) -> tuple[str | None, str | None]:
    cd = spec.get("chart_data") or {}
    if res.get("resourceType") == "DiagnosticReport":
        for i, im in enumerate(cd.get("imaging", [])):
            if (nf.day(spec, im["days_before_request"]).isoformat() == slot["date"]
                    and im["impression"] == res.get("conclusion")):
                return f"Imaging impression: {im['impression']}", f"imaging:{i}"
    if res.get("resourceType") == "Procedure":
        for i, p in enumerate(cd.get("procedures", [])):
            if nf.day(spec, p["days_before_request"]).isoformat() == slot["date"]:
                return f"Procedure performed: {p['procedure'].replace('_', ' ')}", f"procedures:{i}"
    return None, None


def patient_context(spec: dict, bundle: dict, when: date) -> dict:
    """Age, sex and the base record's active background conditions / medications on `when`.
    Items that hit a criterion topic (note_facts.TOPICS) are left out and listed in `omitted`, unless
    the spec takes that topic from the base record (history.from_base, e.g. its RA)."""
    from_base = nf.from_base_topics(spec)

    def hidden(text: str) -> bool:
        return not {t for t, *_ in nf.topic_hits(text)} <= from_base
    entries = [e["resource"] for e in bundle["entry"] if not _injected_tag(e["resource"], "injected")]
    patient = next(r for r in entries if r["resourceType"] == "Patient")
    born = date.fromisoformat(patient["birthDate"])
    age = when.year - born.year - ((when.month, when.day) < (born.month, born.day))
    meds_by_url = {e["fullUrl"]: e["resource"] for e in bundle["entry"]
                   if e["resource"]["resourceType"] == "Medication"}
    problems, social, meds, allergies, omitted = [], [], [], [], []
    for r in entries:
        t = r["resourceType"]
        if t == "Condition":
            onset = (r.get("onsetDateTime") or r.get("recordedDate") or "")[:10]
            abated = (r.get("abatementDateTime") or "")[:10]
            text = r["code"].get("text") or r["code"]["coding"][0].get("display", "")
            plain = re.sub(r"\s*\((?:finding|disorder|situation)\)", "", text)
            # the spec's from_base condition (RA, HIV...) is lifelong history even when Synthea
            # abated it, as ground_truth counts it
            lifelong = nf.topic_hits(plain) and not hidden(plain)
            if not onset or onset > when.isoformat() or (
                    abated and abated <= when.isoformat() and not lifelong):
                continue
            if SKIP_CONDITIONS.search(text):
                continue
            if hidden(plain):
                omitted.append(plain)
            elif SOCIAL.search(text):
                social.append(plain)
            else:
                problems.append(plain)
        elif t == "MedicationRequest" and r.get("status") == "active":
            if (r.get("authoredOn") or "")[:10] > when.isoformat():
                continue
            med = r.get("medicationCodeableConcept") or meds_by_url.get(
                r.get("medicationReference", {}).get("reference", ""), {}).get("code", {})
            text = med.get("text") or (med.get("coding") or [{}])[0].get("display", "")
            if text:
                (omitted if hidden(text) else meds).append(text)
        elif t == "AllergyIntolerance":
            status = (r.get("clinicalStatus", {}).get("coding") or [{}])[0].get("code", "active")
            if status == "active":
                allergies.append(r["code"].get("text") or r["code"]["coding"][0].get("display"))
    # employment status would contradict ADLs set at work; leave it out of the social history
    social = [s for s in social if not re.search(r"employ|labor force", s, re.IGNORECASE)]
    return {"age": age, "sex": patient["gender"], "birth_date": born.isoformat(),
            "problems": sorted(set(problems)), "social_history": sorted(set(social)),
            "medications": sorted(set(meds)), "allergies": sorted(set(allergies)),
            "omitted": sorted(set(omitted))}


# --- prompt --------------------------------------------------------------------------------------

def build_prompt(spec: dict, slot: dict, ctx: dict, facts: list[dict],
                 earlier: list[dict]) -> str:
    when = date.fromisoformat(slot["date"])
    permitted = nf.permitted_topics(spec, when)
    present = {t for _, f in nf.note_findings(spec) for t in nf.finding_topics(f["finding"])}
    hidden = {t for f in nf.fhir_only_findings(spec) for t in nf.finding_topics(f["finding"])}
    mentioned = {m["topic"] for _, m in nf.mentions(spec)}
    never = [TOPIC_TEXT[t] + (" (except the family / past history fact given)" if t in mentioned
                              else "")
             for t in nf.TOPICS if t not in permitted or (t in hidden - present)]
    negatives = [TOPIC_TEXT[t] for t in NEGATABLE if t not in present and t not in hidden]
    a, e = slot["author"], slot["encounter"]
    lines = [
        f"NOTE TO WRITE: {slot['label']} ({slot['kind']})",
        f"Structure: {STRUCTURE[slot['kind']]}",
        f"Date of service: {nf.us(when)}, {e['start']}-{e['end']}; setting: {e['service']}"
        + (f" at {e['facility']}" if e.get("facility") else ""),
        f"Author: {a['name']}, {a['credential']} ({a['specialty']})",
    ]
    if slot["order_visit"]:
        lines.append("This is the visit where the lumbar MRI is ordered; the note should read as the "
                     "ordering physician's justification.")
    lines += ["", "PATIENT",
              f"- {ctx['age']}-year-old {ctx['sex']}",
              f"- PMH (active): {', '.join(ctx['problems']) or 'none significant'}",
              f"- Social: {', '.join(ctx['social_history']) or 'noncontributory'}",
              f"- Background medications: {', '.join(ctx['medications']) or 'none'}",
              f"- Allergies: {', '.join(ctx['allergies']) or 'NKDA'}",
              "", "DOC STYLE"]
    lines += [f"- {s}: {DOC_STYLE[s]}" for s in spec["documentation"]["doc_style"]]
    lines += ["", "FACTS (id | MUST/MAY | fact)"]
    lines += [f"- {f['id']} | {'MUST' if f['required'] else 'MAY'} | {f['text']}" for f in facts]
    lines += ["", "NEVER MENTION: " + "; ".join(never),
              "ALLOWED NEGATIVES (you may deny these): " + ("; ".join(negatives) or "none")]
    if earlier:
        lines += ["", "EARLIER NOTES IN THIS CASE (oldest first)"]
        for n in earlier:
            s = n["meta"]["slot"]
            lines += [f"--- {s['label']}, {s['date']}, {s['author']['name']} ---", n["text"]]
    return "\n".join(lines)


def output_schema(facts: list[dict]) -> dict:
    return {"type": "object", "additionalProperties": False,
            "required": ["note_text", "evidence", "typos"],
            "properties": {
                "note_text": {"type": "string"},
                "typos": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["typo", "correct"],
                    "properties": {"typo": {"type": "string"}, "correct": {"type": "string"}}}},
                "evidence": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["fact", "quote"],
                    "properties": {"fact": {"type": "string", "enum": [f["id"] for f in facts]},
                                   "quote": {"type": "string"}}}}}}


def locate(text: str, quote: str) -> tuple[str, int, int] | None:
    """The exact substring of `text` for `quote` and its offsets. A quote that differs only in
    whitespace is mapped onto the real substring (so stored quotes are always verbatim)."""
    i = text.find(quote)
    if quote and i >= 0:
        return quote, i, i + len(quote)
    words = quote.split()
    if not words:
        return None
    matches = list(re.finditer(r"\s+".join(re.escape(w) for w in words), text))
    if len(matches) == 1:
        m = matches[0]
        return m.group(0), m.start(), m.end()
    return None


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- notes written in a Claude Code session ------------------------------------------------------

SESSION_PROVIDER = "claude-code-session"


class DraftNeeded(LLMError):
    """The next draft for a slot is not in the drafts dir yet; its prompt has been written there."""

    def __init__(self, path: Path, prompt_path: Path):
        super().__init__(f"waiting for draft {path} (prompt: {prompt_path})")
        self.path, self.prompt_path = path, prompt_path


class _SessionProvider:
    name = SESSION_PROVIDER


class SessionDrafts:
    """Stands in for LLMClient when notes are written in a Claude Code session: attempt k of slot N
    reads <drafts>/note-N.json (k = 1) or note-N.<k>.json, a {note_text, evidence, typos} object
    written from the very prompt the API would get. A missing draft writes that prompt to
    note-N[.k].prompt.txt and raises DraftNeeded. Drafts are files, so rerunning re-checks them at no
    cost; everything after (auto-check, retry feedback, saving, provenance, embedding) is shared."""

    def __init__(self, drafts_dir: Path, model: str):
        self.dir, self.model = drafts_dir, model
        self.provider = _SessionProvider()
        self.label = f"{SESSION_PROVIDER}/{model}"
        self.slot: dict | None = None
        self.attempt = 0

    def begin(self, slot: dict) -> None:
        self.slot, self.attempt = slot, 0

    def generate_json(self, system: str, prompt: str, schema: dict) -> Result:
        self.attempt += 1
        stem = f"note-{self.slot['index']}" + (f".{self.attempt}" if self.attempt > 1 else "")
        path = self.dir / f"{stem}.json"
        if not path.exists():
            self.dir.mkdir(parents=True, exist_ok=True)
            prompt_path = self.dir / f"{stem}.prompt.txt"
            prompt_path.write_text(f"=== SYSTEM ===\n{system}\n=== USER ===\n{prompt}\n",
                                   encoding="utf-8")
            raise DraftNeeded(path, prompt_path)
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        record = CallRecord(SESSION_PROVIDER, SESSION_PROVIDER, self.model, None, None, None, None,
                            1, 0.0)
        return Result(data, text, record)


# --- writing, saving, embedding ------------------------------------------------------------------

def note_paths(case_dir: Path, slot: dict) -> tuple[Path, Path]:
    stem = f"note-{slot['index']}"
    return case_dir / f"{stem}.txt", case_dir / f"{stem}.evidence.json"


def _slot_view(slot: dict) -> dict:
    return {k: slot[k] for k in SLOT_KEYS}


def write_note(client: LLMClient | SessionDrafts, spec: dict, slot: dict, ctx: dict,
               earlier: list[dict], max_attempts: int, rejected: Path = NOTES / ".rejected",
               log=print, print_prompts: bool = False, only: set[int] | None = None) -> dict:
    """Generate one note until it passes auto_check.check_note; returns {"text", "meta"}."""
    facts = nf.facts_for(spec, slot, ctx)
    base_prompt = build_prompt(spec, slot, ctx, facts, earlier)
    schema = output_schema(facts)
    prompt, usage = base_prompt, []
    if isinstance(client, SessionDrafts):
        client.begin(slot)
    for attempt in range(1, max_attempts + 1):
        if print_prompts:
            log(f"===== {slot['slot_id']} attempt {attempt} prompt =====\n=== SYSTEM ===\n{SYSTEM}\n"
                f"=== USER ===\n{prompt}\n===== end of prompt =====")
        result = client.generate_json(SYSTEM, prompt, schema)
        usage.append(result.record.as_dict())
        text = str(result.data.get("note_text", "")).replace("\r\n", "\n").strip() + "\n"
        evidence, bad_quotes = [], []
        for ev in result.data.get("evidence", []):
            found = locate(text, str(ev.get("quote", "")))
            if found:
                evidence.append({"fact": ev.get("fact"), "quote": found[0], "start": found[1],
                                 "end": found[2]})
            else:
                bad_quotes.append(ev)
        typos = [{"typo": str(x.get("typo", "")), "correct": str(x.get("correct", ""))}
                 for x in result.data.get("typos", []) if isinstance(x, dict)]
        meta = {"case_id": spec["case_id"], "slot": slot, "patient": ctx,
                "facts": [{k: f[k] for k in ("id", "text", "required")} for f in facts],
                "evidence": evidence, "typos": typos}
        problems = [p for p in auto_check.check_note(spec, {"text": text, "meta": meta})
                    if p["severity"] == "error"]
        problems += [auto_check.problem("evidence_verbatim", f"quote for {ev.get('fact')} is not in "
                                        f"the note: {ev.get('quote')!r}", slot["slot_id"])
                     for ev in bad_quotes]
        log(f"  {slot['slot_id']} attempt {attempt}: {len(text)} chars, {len(evidence)} quotes, "
            f"{len(problems)} problem(s) [{result.record.input_tokens} in / "
            f"{result.record.output_tokens} out tokens]")
        if not problems:
            meta["generation"] = {
                "provider": client.provider.name, "model": client.model,
                "model_version": result.record.model_version, "prompt_version": PROMPT_VERSION,
                "prompt_sha256": sha256(SYSTEM + "\n\n" + prompt),
                "system_prompt_sha256": sha256(SYSTEM), "attempts": attempt, "usage": usage,
                "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            }
            meta["auto_check"] = {"errors": 0}
            return {"text": text, "meta": meta}
        rejected.mkdir(parents=True, exist_ok=True)
        (rejected / f"{slot['slot_id'].replace(':', '_')}.attempt{attempt}.txt").write_text(
            text + "\n\n# problems\n" + "\n".join(p["message"] for p in problems), encoding="utf-8")
        for p in problems:
            log(f"    - {p['check']}: {p['message']}")
        prompt = (base_prompt + "\n\nYOUR PREVIOUS DRAFT WAS REJECTED. Write the note again from "
                  "scratch, fixing every problem below (keep everything else realistic).\n"
                  + "\n".join(f"- {p['message']}" for p in problems)
                  + "\n\nRejected draft:\n" + text)
    raise LLMError(f"{slot['slot_id']}: no draft passed auto_check in {max_attempts} attempts")


def save_note(case_dir: Path, note: dict) -> None:
    case_dir.mkdir(parents=True, exist_ok=True)
    txt, meta = note_paths(case_dir, note["meta"]["slot"])
    txt.write_text(note["text"], encoding="utf-8", newline="\n")
    meta.write_text(json.dumps(note["meta"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                    newline="\n")


def load_note(case_dir: Path, slot: dict) -> dict | None:
    txt, meta = note_paths(case_dir, slot)
    if not (txt.exists() and meta.exists()):
        return None
    note = {"text": txt.read_text(encoding="utf-8"),
            "meta": json.loads(meta.read_text(encoding="utf-8"))}
    if _slot_view(note["meta"]["slot"]) != _slot_view(slot):
        raise LLMError(f"{slot['slot_id']}: the saved note was written for a different slot "
                       f"({_slot_view(note['meta']['slot'])} vs {_slot_view(slot)}); the bundle "
                       "was rebuilt with a different plan. Rerun with --force to rewrite it.")
    return note


def embed(bundle: dict, notes: dict[str, dict]) -> int:
    """Put each note's text into its DocumentReference (keyed by fullUrl). Returns how many."""
    n = 0
    for e in bundle["entry"]:
        note = notes.get(e["fullUrl"])
        if not note:
            continue
        raw = note["text"].encode("utf-8")
        r = e["resource"]
        r["docStatus"] = "final"
        r["content"] = [{"attachment": {
            "contentType": "text/plain; charset=utf-8", "language": "en-US",
            "data": base64.b64encode(raw).decode("ascii"), "size": len(raw),
            "hash": base64.b64encode(hashlib.sha1(raw).digest()).decode("ascii"),
            "title": r["description"], "creation": r["date"]}}]
        n += 1
    return n


def run_case(case: str, *, force: bool, max_attempts: int, dry_run: bool, scenarios: Path,
             built_dir: Path, notes_dir: Path, client: LLMClient | SessionDrafts | None = None,
             log=print, print_prompts: bool = False, only: set[int] | None = None) -> dict:
    spec = json.loads((scenarios / f"{case}.json").read_text(encoding="utf-8"))
    bundle_path = built_dir / f"{case}.json"
    if not bundle_path.exists():
        raise LLMError(f"{case}: {bundle_path} not found; run fhir_builder first")
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    tags = {(t["system"], t["code"]) for e in bundle["entry"]
            for t in e["resource"].get("meta", {}).get("tag", [])}
    if (CASE_SYSTEM, case) not in tags:
        raise LLMError(f"{bundle_path} is not a build of {case}")
    case_dir = notes_dir / case
    slots = slots_from_bundle(spec, bundle)
    done: list[dict] = []
    by_docref: dict[str, dict] = {}
    written = 0
    for slot in slots:
        ctx = patient_context(spec, bundle, date.fromisoformat(slot["date"]))
        rewrite = force and (only is None or slot["index"] in only)
        note = None if rewrite else load_note(case_dir, slot)
        if note is None and not rewrite and only is not None:
            raise LLMError(f"{slot['slot_id']}: no saved note; --slots only rewrites some notes "
                           "of a case that is already written")
        if note is None:
            if dry_run:
                facts = nf.facts_for(spec, slot, ctx)
                log(f"===== {slot['slot_id']} prompt =====\n{build_prompt(spec, slot, ctx, facts, done)}")
                continue
            client = client or LLMClient.for_step("note_writer")
            log(f"{slot['slot_id']}: writing {slot['label']} ({slot['date']}) with {client.label}")
            note = write_note(client, spec, slot, ctx, done, max_attempts,
                              notes_dir / ".rejected", log, print_prompts)
            save_note(case_dir, note)
            written += 1
        done.append(note)
        by_docref[slot["docref"]] = note
    if dry_run:
        return {"case_id": case, "written": 0, "embedded": 0}
    embedded = embed(bundle, by_docref)
    bundle_path.write_text(json.dumps(bundle, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"case_id": case, "written": written, "embedded": embedded, "slots": len(slots)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="+", help="case IDs (explicit; there is no 'all')")
    ap.add_argument("--force", action="store_true", help="rewrite notes that already exist")
    ap.add_argument("--slots", type=int, nargs="+", metavar="N",
                    help="with --force, rewrite only these slots (e.g. a review fix); the other "
                    "saved notes are kept and re-embedded")
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true", help="print the prompts; no LLM calls")
    ap.add_argument("--scenarios-dir", type=Path, default=SCENARIOS)
    ap.add_argument("--built-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--notes-dir", type=Path, default=NOTES)
    ap.add_argument("--drafts-dir", type=Path, help="read drafts written in a Claude Code session "
                    "from DIR/<case_id>/ instead of calling the LLM API")
    ap.add_argument("--session-model", default="claude-opus-5-5",
                    help="model recorded as the author of session drafts")
    ap.add_argument("--print-prompts", action="store_true",
                    help="print each slot's full prompt (system + user) before it is generated")
    args = ap.parse_args(argv)
    status = 0
    for case in args.cases:
        client = (SessionDrafts(args.drafts_dir / case, args.session_model)
                  if args.drafts_dir else None)
        try:
            r = run_case(case, force=args.force, max_attempts=args.max_attempts,
                         dry_run=args.dry_run, scenarios=args.scenarios_dir,
                         built_dir=args.built_dir, notes_dir=args.notes_dir, client=client,
                         print_prompts=args.print_prompts,
                         only=set(args.slots) if args.slots else None)
            print(f"{case}: {r['written']} written, {r['embedded']} embedded")
        except DraftNeeded as e:
            print(f"{case}: {e}; write it and rerun")
            return 3
        except QuotaExhaustedError as e:
            print(f"{case}: stopped, LLM daily quota exhausted ({e}); saved notes are kept")
            return 2
        except LLMError as e:
            print(f"{case}: {e}")
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
