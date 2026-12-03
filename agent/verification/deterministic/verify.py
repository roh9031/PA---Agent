"""Deterministic verifier: checks a drafted letter against the facts it cites. No LLM.

    result = verify_letter(letter_text, facts, documents, criteria=..., decision=...)
    result.passed            # True only if every check passed
    result.problems          # what failed, sentence by sentence (feedback for a redraft)
    result.to_packet()       # review_packet.schema.json `verification.deterministic`

Inputs
- `facts`: the extractor's facts (schemas/fact.schema.json). A note fact has
  `source = {doc_id, char_start, char_end}` (optionally `kind: "note"`); a resource fact has
  `source = {kind: "resource", resource_id, path}` and a quote rendered by code.
- `documents`: the note texts the offsets index into, as {doc_id: text} or the packet's
  `documents` list ([{doc_id, text, ...}]).
- `criteria` (optional): {"C9": {"result": "MET", "facts": ["F3", ...]}, ...}; build it from the
  policy engine's output with `criteria_from_engine`.
- `decision` (optional): the engine's decision (APPROVED / DENIED / NEEDS_INFO).
- `coverage` (optional): the extractor's coverage records; a sentence saying something is not
  documented must not contradict a `found` record, and cannot be confirmed when the record is
  `incomplete` (some notes were not read).
- `gates` (optional): the engine's gate results ({"G2_orderer": "MET", ...}). A gate that is not
  MET (failed or missing evidence) outranks the criteria, as does a DENIED `denial_reason` other
  than criteria_not_met.
- `code_lines` (optional): the line numbers the drafter wrote in code (request, conclusions). Only
  those may go uncited as fixed lines; without it, prefixed lines and headings are exempt from
  citation but their numbers, dates, drugs and key findings are still checked.
- `document_index` (optional): the extractor's `documents` ([{doc_id, text_sha256, ...}]); a note
  text whose SHA-256 differs from it is not the text the offsets index, so its facts fail `spans`.
Malformed facts (no fact_id, a quote that is not text, a note fact without offsets) are reported
under `facts` and treated as unknown; nothing here raises on bad input.

What counts as support: only text the chart really contains. A number, date or drug in a sentence
must appear in the quote of a fact that sentence cites, and so must any finding that decides a
criterion (values.KEY_TERMS: a discharge summary, a fracture, fever, stenosis, cancer, ...).
A note fact's `value` fields come from the
model and are not trusted; the exceptions are values written by code: a note's own date
(`value.date_of_note`) and every field of a resource fact.

Letter conventions the drafter follows (so the checks can read it):
- every sentence that states something about the patient carries at least one [F#] tag;
- untagged lines are only the fixed ones in NON_CLAIM_PREFIXES, short headings ending in ":", and
  statements that the chart lacks something ("a PT discharge summary is not documented"), which
  come from the extractor's not_found coverage (checking them against it is the drafter's job);
- a criterion is named as "criterion N" ("criteria 1 and 2"); a sentence about a criterion that
  is not met says so in words ("is not met", "cannot be confirmed", "is not documented").
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date

from agent.verification.deterministic import values
from agent.verification.deterministic.letter import Sentence, split_sentences
from agent.verification.deterministic.spans import verify_span

CHECKS = ("facts", "tags", "cited", "spans", "numbers", "dates", "drugs", "terms", "polarity",
          "absences", "criteria")

NON_CLAIM_PREFIXES = ("request:", "recommendation:", "to:", "re:", "from:", "date:", "patient:",
                      "member id:", "dear ", "sincerely", "thank you", "regards", "prepared by",
                      "this letter was drafted")
NEGATION = re.compile(r"\b(?:not|no|cannot|can't|unable|without|insufficient|missing|"
                      r"undocumented|lacks?|absent|denies|denied|neither|nor|negative)\b",
                      re.IGNORECASE)
FAMILY = re.compile(r"\b(?:family|mother|father|sister|brother|sibling|parent|grandmother|"
                    r"grandfather|aunt|uncle|daughter|son)\b", re.IGNORECASE)
PLANNED = re.compile(r"\b(?:plan(?:ned|s)?|refer(?:red|ral)?|recommend(?:ed|s)?|consider(?:ed)?|"
                     r"will|schedul(?:ed|e)|order(?:ed|s)?|to start|pending)\b", re.IGNORECASE)
# a statement that the chart lacks something ("a PT discharge summary is not documented")
ABSENCE = re.compile(r"\b(?:(?:is|are|was|were)\s+not\s+(?:documented|recorded|found)|"
                     r"no\s+(?:\w+\s+){0,4}(?:is|are|was|were)\s+documented|"
                     r"not\s+(?:yet\s+)?documented|undocumented)\b", re.IGNORECASE)
# what an absence sentence says is missing -> the extractor's coverage kind (first match wins)
ABSENCE_KINDS = tuple((re.compile(rx, re.IGNORECASE), kind) for rx, kind in (
    (r"discharge\w*\s+summar", "rehab_discharge_summary"),
    (r"\bresponse\b|\brelief\b", "medication_response"),
    (r"medication|analgesic|\bdrug\b", "medication_trial"),
    (r"physical therapy|\bPT\b|chiropract|rehab", "rehab_course"),
    (r"evaluat|\bseen by\b", "evaluation"),
    (r"daily activit|\bADLs?\b", "adl_interference"),
    (r"activity modification|modif\w+ (?:his|her|their)? ?activit", "activity_modification"),
    (r"\bonset\b|\bduration\b|began", "symptom_onset"),
    (r"pain score", "pain_score"),
))
_CRITERION_REF = re.compile(r"\bcriteri(?:on|a)\s+(\d+(?:\s*(?:,\s*(?:and|or)?|and|or)\s*\d+)*)",
                            re.IGNORECASE)
# clause boundaries inside a sentence: "...stenosis; a summary is not documented", "...changes and
# got no relief", "Criterion 1 cannot be confirmed: ..."
_CLAUSE = re.compile(r"\s*[;:]\s*|,?\s+(?:and|but|while|whereas)\s+", re.IGNORECASE)
# for criterion references: only real clause breaks ("criteria 1 and 2 are not met" stays whole)
_CRIT_CLAUSE = re.compile(r"\s*[;:]\s*|,\s*(?:and|but)\s+|\s+(?:but|while|whereas)\s+",
                          re.IGNORECASE)
_STOP = {"denies", "denied", "patient", "with", "that", "this", "there", "have", "from", "reports",
         "report", "noted", "none", "without", "absent", "negative", "states", "today"}
# a negation that scopes over a list joined by "and" / "or": "denies numbness and bladder changes"
_LIST_NEGATION = re.compile(r"\b(?:denies|denied|no|without|negative\s+for|free\s+of|absent)\b",
                            re.IGNORECASE)
# a clause with its own verb states something on its own ("...and has bladder changes")
_OWN_VERB = re.compile(r"\b(?:has|have|had|reports?|reported|shows?|showed|got|gets|is|are|was|"
                       r"were|presents?|complains?|notes?|describes?|endorses?)\b", re.IGNORECASE)
# a sentence that says a criterion is NOT met (narrower than NEGATION: "pain not improving" is a
# reason a criterion is met, not a denial of it)
CRITERION_UNMET = re.compile(
    r"\b(?:(?:is|are|was|were)\s+not\s+(?:yet\s+)?(?:met|satisfied|established|confirmed)|"
    r"(?:does|do|did)\s+not\s+(?:meet|satisfy)|cannot\s+be\s+(?:met|confirmed|established|"
    r"verified|evaluated)|not\s+met|unmet|insufficient\s+evidence|not\s+(?:yet\s+)?documented)\b",
    re.IGNORECASE)


@dataclass
class Problem:
    check: str
    message: str
    sentence: str | None = None
    line: int | None = None

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class Result:
    problems: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # information that is not a failure

    @property
    def passed(self) -> bool:
        return not self.problems

    def failed(self, check: str) -> list[Problem]:
        return [p for p in self.problems if p.check == check]

    def to_packet(self) -> dict:
        """review_packet.schema.json `verification.deterministic`."""
        checks = []
        for name in CHECKS:
            bad = self.failed(name)
            item = {"name": name, "passed": not bad}
            if bad:
                item["detail"] = "; ".join(
                    (f"line {p.line}: " if p.line else "") + p.message for p in bad)
            checks.append(item)
        return {"passed": self.passed, "checks": checks}


# --- inputs -------------------------------------------------------------------------------------

def _documents(documents) -> tuple[dict[str, str], set[str]]:
    """(note texts by doc_id, doc_ids given without text). The texts come from the EHR; the
    extractor's `documents` index carries only text_sha256, so passing it here gives no text (the
    second set), which is reported as such rather than as an unknown document."""
    if isinstance(documents, dict):
        items = [{"doc_id": k, "text": v} for k, v in documents.items()]
    elif isinstance(documents, list):
        items = [d for d in documents if isinstance(d, dict) and d.get("doc_id")]
    else:
        items = []
    texts = {d["doc_id"]: d["text"] for d in items if isinstance(d.get("text"), str)}
    return texts, {d["doc_id"] for d in items} - set(texts)


def is_resource_fact(fact: dict) -> bool:
    return fact.get("source", {}).get("kind") == "resource"


def criteria_from_engine(engine_result: dict, policy: dict) -> dict:
    """{criterion id: {"result", "facts"}} from agent/criteria's evaluate() output: the result per
    criterion and the facts that decided it (the node of the criterion's top rule)."""
    out = {}
    for c in policy["criteria"]:
        node = engine_result.get("nodes", {}).get(c["rule"].get("id"), {})
        out[c["id"]] = {"result": engine_result["criteria"][c["id"]],
                        "facts": list(node.get("deciding_facts") or node.get("facts") or [])}
    return out


# --- the checks ---------------------------------------------------------------------------------

def _clauses(text: str) -> list[str]:
    return [c for c in _CLAUSE.split(text) if c.strip(" .")]


# a verb that states something about the patient: a clause with one is a claim even if it also says
# something is missing ("the patient reports saddle anesthesia which is not documented on exam")
_CLAIM_VERB = re.compile(r"\b(?:reports?|reported|has|have|had|shows?|showed|presents?|presented|"
                         r"complains?|complained|describes?|described|endorses?|endorsed|notes?|"
                         r"noted|underwent|completed|tried|started|takes?|took|experienced?|"
                         r"developed|suffers?|suffered|present|positive|diagnosed|"
                         r"demonstrat\w*|reveal\w*|identified|there\s+(?:is|are|was|were))\b",
                         re.IGNORECASE)


def _absence_clause(clause: str) -> bool:
    """A clause that only says something is missing or a criterion is not met."""
    return bool((ABSENCE.search(clause) or CRITERION_UNMET.search(clause))
                and not _CLAIM_VERB.search(clause))


# a denied finding ("denies numbness", "no fever", "negative for clonus") up to the next clause
# or contrast word: it names a finding without stating it
_DENIED = re.compile(
    r"\b(?:denies|denied|deny|no|without|negative\s+for|free\s+of|absence\s+of)\b.*?"
    r"(?=\b(?:but|however|although|though|yet|while)\b|[;:.]|$|,\s*(?:and\s+)?(?:he|she|they|"
    r"the\s+patient|has|had|have|is|are|was|were|shows?|showed|reports?|reported|documents?|"
    r"with)\b)", re.IGNORECASE)


def _stated(s: Sentence) -> str:
    """What the sentence says the patient has: no absence clauses and no denied findings. A
    denial carries over "and" / "or" into a clause with no verb of its own ("denies numbness,
    fever and weight loss"), not into one that states something ("...and she reports clonus")."""
    out, denying = [], False
    for c in _clauses(s.plain):
        if _absence_clause(c):
            denying = False
        elif _DENIED.search(c):
            rest = _DENIED.sub(" ", c)
            out.append(rest)
            denying = not _CLAIM_VERB.search(rest)
        elif not (denying and not _CLAIM_VERB.search(c)):
            out.append(c)
            denying = False
    return " ; ".join(out)


def _claim_text(s: Sentence) -> str:
    """The sentence without its absence clauses: what it states about the patient."""
    return " ".join(c for c in _clauses(s.plain) if not _absence_clause(c))


def _has_values(text: str) -> bool:
    """A number, date or drug: things only a cited quote can support."""
    return bool(values.numbers(text) or values.dates(text) or values.month_days(text)
                or values.drugs(text) or values.levels(text))


def _is_claim(s: Sentence, prefixes: bool = True) -> bool:
    """A sentence that must cite a fact. Not: fixed lines, headings, and sentences whose every
    clause says something is absent or a criterion is not met (an absence has no quote; it comes
    from the extractor's not_found coverage records). A sentence that also states something
    ("...has cauda equina; a summary is not documented") is a claim."""
    plain = s.plain.lower()
    if prefixes and plain.startswith(NON_CLAIM_PREFIXES):
        return False
    # an absence never carries values: "no relief was documented on 01/02/26 with gabapentin
    # 300 mg" states a date, a drug and a dose, which need a citation
    if not _has_values(s.plain) and all(_absence_clause(c) for c in _clauses(s.plain)):
        return False
    return not (prefixes and plain.endswith(":") and len(plain.split()) <= 6)  # a heading


def _negated_near(s: Sentence, quote: str) -> bool:
    """A denied finding is said as denied: a negation in a clause that names the finding (any of
    its quote's content words), not just anywhere ("has bladder changes and got no relief"). A
    list negation carries over "and" / "or" into a clause with no verb of its own ("denies
    numbness and bladder changes"), not into one that states something ("...and has bladder
    changes")."""
    words = {w for w in re.findall(r"[a-z]{4,}", quote.lower())} - _STOP
    clauses = _clauses(s.plain)
    naming = [i for i, c in enumerate(clauses) if words & set(re.findall(r"[a-z]{4,}", c.lower()))]
    if not naming:
        return bool(NEGATION.search(s.plain))
    for i in naming:
        if NEGATION.search(clauses[i]):
            return True
        j = i
        while j > 0 and not _OWN_VERB.search(clauses[j]):
            j -= 1
            if _LIST_NEGATION.search(clauses[j]):
                return True
            if _OWN_VERB.search(clauses[j]):
                break
    return False


def _support(cited: list[dict]) -> tuple[str, set[date], set[str]]:
    """The text, dates and drugs the cited facts really contain. A note fact's own date
    (`date_of_note`) counts: "reviewed on 04/01" citing "CT 03/21/26 reviewed" in a note of 04/01 is
    right. Code cannot tell that from "finished PT on 01/21" citing "Finished all 6 PT visits on
    01/12" in a note of 01/21 (wrong): attributing an event to its note's date is left to the
    verifier LLM (eval/redteam measures it as an llm-layer error)."""
    text = " ".join(f["quote"] for f in cited if isinstance(f.get("quote"), str))
    trusted_dates: set[date] = set()
    trusted_drugs: set[str] = set()
    for f in cited:
        v = f.get("value") or {}
        keys = (("date", "end", "abated", "date_of_note") if is_resource_fact(f)
                else ("date_of_note",))
        for k in keys:
            if isinstance(v.get(k), str):
                trusted_dates |= values.dates(v[k])
        if is_resource_fact(f) and isinstance(v.get("drug"), str):
            trusted_drugs |= values.drugs(v["drug"])
    return text, values.dates(text) | trusted_dates, values.drugs(text) | trusted_drugs


def _fmt(n: float) -> str:
    return f"{n:g}"


# a dose: the word before it names the drug ("hydromorphone 15 mg"), whether or not it is a known
# drug name; that word must be in a cited quote
_DOSE = re.compile(r"\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|mL|units?|iu)\b")
# words around a dose that are not the drug: verbs, fillers and formulation suffixes ("ER")
_NOT_A_DRUG = {
    "taking", "takes", "took", "dose", "doses", "dosed", "dosing", "total", "daily", "with", "from",
    "increased", "decreased", "reduced", "raised", "started", "stopped", "about", "approximately",
    "than", "each", "every", "plus", "only", "then", "also", "prescribed", "given", "received",
    "equivalent", "titrated", "initiated", "continued", "restarted", "resumed", "switched", "was",
    "were", "is", "are", "been", "being", "be", "she", "he", "they", "the", "patient", "pt",
    "her", "his", "their", "and", "or", "of", "at", "to", "on", "in", "for", "by", "per", "an",
    "a", "as", "up", "new", "now", "once", "twice", "nightly", "bid", "tid", "qid", "qhs", "prn",
    "po", "oral", "tablet", "tablets", "tab", "tabs", "capsule", "capsules", "cap", "er", "sr",
    "xr", "xl", "cr", "la", "ir", "dr", "ec", "hcl", "mg", "mcg", "ml"}


def _dose_drug_words(sentence: str, m: re.Match) -> list[str]:
    """The words that can name a dose's drug: up to four before it (skipping verbs, fillers,
    formulation suffixes and parentheses: "Oxymorphone (Opana) ER 15 mg") and the first after it
    ("15 mg meloxicam")."""
    before = re.findall(r"[A-Za-z][A-Za-z-]+", sentence[:m.start()])[-4:]
    after = re.findall(r"[A-Za-z][A-Za-z-]+", sentence[m.end():])[:2]
    words = [w for w in reversed(before) if w.lower() not in _NOT_A_DRUG]
    words += [w for w in after if w.lower() not in _NOT_A_DRUG][:1]
    return [w.lower() for w in words if len(w) >= 4]


def _check_sentence(s: Sentence, facts: dict[str, dict], out: Result, malformed: dict[str, str],
                    code_lines: set[int] | None) -> None:
    def add(check: str, message: str) -> None:
        out.problems.append(Problem(check, message, s.plain, s.line))

    for t in [t for t in s.tags if t not in facts]:
        add("tags", f"[{t}] is malformed: {malformed[t]}" if t in malformed
            else f"[{t}] names no fact")
    cited = [facts[t] for t in dict.fromkeys(s.tags) if t in facts]
    if not s.tags:
        if code_lines is not None and s.line in code_lines:
            return  # a line the drafter wrote in code: checked as a conclusion, not a claim
        if _is_claim(s, prefixes=code_lines is None):
            add("cited", "a claim with no [F#] citation")
        elif (_has_values(_claim_text(s))
              or values.unsupported_terms(_stated(s), "")):
            add("cited", "states a value or finding with no [F#] citation")
        return
    if not cited:
        return

    text, ok_dates, ok_drugs = _support(cited)
    missing = sorted(values.numbers(s.plain) - values.numbers(text))
    if missing:
        add("numbers", f"{', '.join(_fmt(n) for n in missing)} not in the cited "
                       f"{'quote' if len(cited) == 1 else 'quotes'}")
    bad_levels = sorted(values.levels(s.plain) - values.levels(text))
    if bad_levels:
        add("numbers", f"spine level {', '.join(bad_levels)} not in the cited "
                       f"{'quote' if len(cited) == 1 else 'quotes'}")
    bad_dates = sorted(values.dates(s.plain) - ok_dates)
    if bad_dates:
        add("dates", f"{', '.join(d.isoformat() for d in bad_dates)} not in the cited facts")
    # a date written without a year ("01/05") must match a cited date's month and day
    ok_month_days = {(d.month, d.day) for d in ok_dates} | values.month_days(text)
    bad_md = sorted(values.month_days(s.plain) - ok_month_days)
    if bad_md:
        add("dates", f"{', '.join(f'{m:02d}/{d:02d}' for m, d in bad_md)} not in the cited facts")
    bad_drugs = sorted(values.drugs(s.plain) - ok_drugs)
    quoted = text.lower()
    for m in _DOSE.finditer(s.plain):
        words = _dose_drug_words(s.plain, m)
        if not words or any(w in quoted or values.DRUGS.get(w) in ok_drugs for w in words):
            continue  # nothing names a drug here, or the cited quote names it
        if words[0] not in bad_drugs:
            bad_drugs.append(words[0])
    if bad_drugs:
        add("drugs", f"{', '.join(sorted(bad_drugs))} not in the cited facts")
    # "no fracture is documented" and "denies numbness" name a finding without stating it: only
    # what the sentence states is checked
    for term in values.unsupported_terms(_stated(s), text):
        add("terms", f"names {term}, which no cited quote mentions")

    for f in cited:
        v = f.get("value") or {}
        fid = f["fact_id"]
        if code_lines is not None and s.line in code_lines:
            break  # a code-written line (e.g. a conflict conclusion) cites both sides on purpose
        if v.get("present") is False and not _negated_near(s, f["quote"]):
            add("polarity", f"[{fid}] is a denied or absent finding, but the sentence states it")
        if v.get("subject") == "family" and not FAMILY.search(s.plain):
            add("polarity", f"[{fid}] is about a family member, but the sentence does not say so")
        if v.get("temporality") == "planned" and not PLANNED.search(s.plain):
            add("polarity", f"[{fid}] is a plan or referral, but the sentence states it as done")


def _check_spans(cited_ids: set[str], facts: dict[str, dict], docs: dict[str, str],
                 out: Result, hashes: dict[str, str], textless: frozenset = frozenset()) -> None:
    for fid in sorted(cited_ids, key=lambda x: int(x[1:])):
        f = facts.get(fid)
        if f is None:
            continue  # reported by the tags check
        src = f.get("source") or {}
        if is_resource_fact(f):
            if not src.get("resource_id"):
                out.problems.append(Problem("spans", f"[{fid}] is a resource fact with no "
                                                     "resource_id"))
            else:
                out.notes.append(f"[{fid}] is a resource fact: its quote was rendered by code and "
                                 "is not span-checked here")
            continue
        doc = docs.get(src.get("doc_id"))
        expected = hashes.get(src.get("doc_id"))
        if doc is None and src.get("doc_id") in textless:
            out.problems.append(Problem("spans", f"[{fid}]: no text was given for "
                                                 f"{src.get('doc_id')} (the extractor's index has "
                                                 "only text_sha256; pass the note texts from the "
                                                 "EHR as documents)"))
        elif doc is None:
            out.problems.append(Problem("spans", f"[{fid}] cites {src.get('doc_id')}, which is not "
                                                 "among the documents"))
        elif expected and hashlib.sha256(doc.encode("utf-8")).hexdigest() != expected:
            out.problems.append(Problem("spans", f"[{fid}]: the text of {src.get('doc_id')} is not "
                                                 "the text the extractor read (text_sha256 "
                                                 "differs)"))
        elif not verify_span(doc, f):
            out.problems.append(Problem("spans", f"[{fid}]'s quote is not the text at its span in "
                                                 f"{src.get('doc_id')}"))


def _check_absences(sentences: list[Sentence], coverage: list[dict], out: Result,
                    code_lines: set[int] | None = None) -> None:
    """A sentence that says something is not documented must agree with the extractor's coverage:
    it passes only when coverage says not_found for that kind (every note was read and nothing
    backs it). found contradicts it; incomplete (unread notes) or no record cannot confirm it."""
    records = [c for c in (coverage if isinstance(coverage, list) else [])
               if isinstance(c, dict) and isinstance(c.get("kind"), str)]
    found = {c["kind"]: [str(i) for i in c.get("fact_ids") or []] for c in records
             if c.get("status") == "found"}
    incomplete = {c["kind"] for c in records if c.get("status") == "incomplete"}
    not_found = {c["kind"] for c in records if c.get("status") == "not_found"}
    for s in sentences:
        for clause in _clauses(s.plain):
            if not ABSENCE.search(clause):
                continue
            kind = next((k for rx, k in ABSENCE_KINDS if rx.search(clause)), None)
            if kind in incomplete:
                out.problems.append(Problem("absences", f"says {kind.replace('_', ' ')} is not "
                                                        "documented, but not every note was read "
                                                        "(coverage incomplete), so that cannot be "
                                                        "known", s.plain, s.line))
                continue
            if kind is None:
                # nothing to compare with: only a line the drafter wrote from the engine's result
                # may say so; anything else saying something is missing is unverifiable
                if code_lines is not None and s.line not in code_lines:
                    out.problems.append(Problem("absences", "says something is not documented "
                                                            "that no coverage record can confirm",
                                                s.plain, s.line))
                continue
            if kind in not_found:
                continue  # the extractor read every note and found nothing: the absence holds
            if kind not in found:
                out.problems.append(Problem("absences", f"says {kind.replace('_', ' ')} is not "
                                                        "documented, but the extractor has no "
                                                        "not_found record for it", s.plain, s.line))
                continue
            ids = ", ".join(found[kind][:5])
            out.problems.append(Problem("absences", f"says {kind.replace('_', ' ')} is not "
                                                    f"documented, but the extractor found it "
                                                    f"({ids})", s.plain, s.line))


# a cervical (or thoracic) level, never a criterion: "C5-C6", "C5/6", "T12-L1", "at C6",
# "C6 radiculopathy"
_SPINE_C = re.compile(
    r"\b(?:(?:at|levels?)\s+)?[CTL]\d{1,2}\s*[-\u2013/]\s*[CTLS]?\d{1,2}\b|"
    r"\b(?:at|levels?)\s+C\d{1,2}\b|"
    r"\bC\d{1,2}(?=\s+(?:levels?|vertebra\w*|root|nerve|dis[ck]s?|radiculopathy|segment|"
    r"body|dermatome|spinous|facet)\b)", re.IGNORECASE)
# words that make a bare "C1" a criterion: "meets C1", "under policy item C1", "requirement C1"
_CRIT_LEAD = (r"(?:meets?|met|satisf(?:y|ies|ied)|fulfil(?:l|ls|led|s)?|under|per|"
              r"qualif(?:y|ies|ied)\s+(?:for|under)|(?:policy\s+)?(?:item|requirement|rule|"
              r"section|number|no\.|#))")
_CRIT_LIST = re.compile(r"(\bcriteri(?:on|a)\s+\d{1,2}(?:\s*(?:,\s*(?:and|or)?|and|or|&)\s*"
                        r"\d{1,2})*\s*(?:,\s*(?:and|or)?|and|or|&)\s*)C(\d{1,2})\b",
                        re.IGNORECASE)


def _criterion_words(text: str) -> str:
    """A bare "C1" names a criterion where a criterion is meant ("meets C1", "C9 is met",
    "criterion C9", "meet C9 and C1", "C1 (conservative care) is met", "under policy item C1");
    a spine level ("C5-C6", "at C6", "C6 radiculopathy") is taken out first and never read as
    one."""
    text = _SPINE_C.sub(" spinal level ", text)
    text = re.sub(r"\b(criteri(?:on|a))\s+C(\d{1,2})\b", r"\1 \2", text, flags=re.IGNORECASE)
    text = re.sub(rf"\b({_CRIT_LEAD})\s+(?:(?:policy\s+)?(?:item|requirement|criterion)\s+)?"
                  r"C(\d{1,2})\b", r"\1 criterion \2", text, flags=re.IGNORECASE)
    while True:  # a list after a criterion: "meet criterion 9 and C1" -> "criterion 9 and 1"
        new = _CRIT_LIST.sub(r"\1\2", text)
        if new == text:
            break
        text = new
    return re.sub(r"\bC(\d{1,2})\s*(?:\([^)]*\)\s*)?:?\s+(?=(?:is|are|was|were|has been|"
                  r"cannot|can't|met|satisfied|not met|unmet)\b)", r"criterion \1 ", text)


def _criteria_mentioned(s: Sentence) -> dict[str, bool]:
    """{criterion: said to be not met}. Each reference is judged within its own clause ("Criterion
    1 is not met, but these findings meet criterion 9": C1 denied, C9 argued). Several references
    in one clause are judged by the words after each ("criterion 9 is met and criterion 1 is not
    met"), or before it when nothing follows ("...meet criterion 9")."""
    text = _criterion_words(s.plain)
    bounds = [0, *[x for m in _CRIT_CLAUSE.finditer(text) for x in (m.start(), m.end())],
              len(text)]
    spans = list(zip(bounds[::2], bounds[1::2]))
    refs = list(_CRITERION_REF.finditer(text))
    found: dict[str, bool] = {}
    for m in refs:
        cs, ce = next(((a, b) for a, b in spans if a <= m.start() < b), (0, len(text)))
        in_clause = [r for r in refs if cs <= r.start() < ce]
        if len(in_clause) == 1:
            seg = text[cs:ce]
        else:
            k = in_clause.index(m)
            after_end = in_clause[k + 1].start() if k + 1 < len(in_clause) else ce
            seg = text[m.end():after_end]
            if not re.search(r"[A-Za-z]{3,}", seg):
                seg = text[in_clause[k - 1].end() if k else cs:m.start()]
        negated = bool(CRITERION_UNMET.search(seg))
        for n in re.findall(r"\d+", m.group(1)):
            found[f"C{int(n)}"] = negated
    return found


def _check_criteria(sentences: list[Sentence], criteria: dict, decision: str | None,
                    out: Result, gate_failed: bool = False) -> None:
    claimed: dict[str, list[Sentence]] = {}
    for s in sentences:
        mentioned = _criteria_mentioned(s)
        for cid, negated in mentioned.items():
            result = (criteria.get(cid) or {}).get("result")
            if result is None:
                out.problems.append(Problem("criteria", f"names {cid}, which the policy result "
                                                        "does not have", s.plain, s.line))
            elif not negated:
                claimed.setdefault(cid, []).append(s)
                if result != "MET":
                    out.problems.append(Problem("criteria", f"argues {cid}, but the policy engine "
                                                            f"found it {result}", s.plain, s.line))
            elif result == "MET":
                out.problems.append(Problem("criteria", f"says {cid} is not met, but the policy "
                                                        "engine found it MET", s.plain, s.line))
    met = [cid for cid, c in criteria.items() if c.get("result") == "MET"]
    if gate_failed:
        # a failed gate decides the case whatever the criteria say (ADR 0005): the letter need not
        # argue a met criterion, and DENIED with a met criterion is consistent
        return
    for cid in met:
        if cid not in claimed:
            out.problems.append(Problem("criteria", f"{cid} is met but the letter does not argue "
                                                    "it"))
            continue
        deciding = set(criteria[cid].get("facts") or [])
        cited = {t for s in claimed[cid] for t in s.tags}
        if deciding and not deciding & cited:
            out.problems.append(Problem("criteria", f"{cid} is argued without citing any fact that "
                                                    f"decided it ({', '.join(sorted(deciding))})"))
    if decision == "APPROVED" and not met:
        out.problems.append(Problem("criteria", "the decision is APPROVED but no criterion is MET"))
    if decision in ("DENIED", "NEEDS_INFO") and met:
        out.problems.append(Problem("criteria", f"the decision is {decision} but "
                                                f"{', '.join(met)} is MET"))


# --- entry point --------------------------------------------------------------------------------

def _usable_facts(facts, out: Result) -> tuple[dict[str, dict], dict[str, str]]:
    """Facts that can be checked, and why the others cannot ({fact_id: reason})."""
    by_id: dict[str, dict] = {}
    malformed: dict[str, str] = {}
    for i, f in enumerate(facts or []):
        fid = f.get("fact_id") if isinstance(f, dict) else None
        if not isinstance(fid, str) or not re.fullmatch(r"F\d+", fid):
            out.problems.append(Problem("facts", f"facts[{i}] has no valid fact_id"))
            continue
        src = f.get("source") if isinstance(f.get("source"), dict) else None
        why = None
        if not isinstance(f.get("quote"), str) or not f["quote"]:
            why = "its quote is not text"
        elif src is None:
            why = "it has no source"
        elif src.get("kind") == "resource":
            why = None if src.get("resource_id") else "its resource fact has no resource_id"
        elif not (isinstance(src.get("doc_id"), str) and isinstance(src.get("char_start"), int)
                  and isinstance(src.get("char_end"), int)):
            why = "its note source needs doc_id, char_start and char_end"
        if not isinstance(f.get("value", {}), dict):
            why = why or "its value is not an object"
        if fid in by_id or fid in malformed:
            why = why or "its fact_id appears twice"
        if why:
            malformed[fid] = why
            out.problems.append(Problem("facts", f"[{fid}] {why}"))
            by_id.pop(fid, None)
        else:
            by_id[fid] = f
    return by_id, malformed


def verify_letter(letter: str, facts: list[dict], documents, criteria: dict | None = None,
                  decision: str | None = None, coverage: list[dict] | None = None,
                  denial_reason: str | None = None, gates: dict | None = None,
                  code_lines: set[int] | None = None,
                  document_index: list[dict] | None = None) -> Result:
    """`denial_reason` / `gates`: a DENIED decision with a reason other than criteria_not_met, or a
    gate that is not MET (failed, or INSUFFICIENT_EVIDENCE -> NEEDS_INFO), outranks the criteria."""
    out = Result()
    if not isinstance(letter, str):
        out.problems.append(Problem("cited", "the letter is not text"))
        return out
    if gates is not None and not isinstance(gates, dict):
        out.problems.append(Problem("criteria", "the gate results are not a mapping, so the gates "
                                                "cannot be checked"))
        gates = {}
    if criteria is not None:
        bad = [k for k, v in (criteria.items() if isinstance(criteria, dict) else [])
               if not isinstance(v, dict)]
        if not isinstance(criteria, dict) or bad:
            detail = ", ".join(map(str, bad)) or type(criteria).__name__
            out.problems.append(Problem("criteria", f"malformed criteria results: {detail}"))
        criteria = {k: v for k, v in criteria.items() if isinstance(v, dict)} \
            if isinstance(criteria, dict) else {}
    if not isinstance(facts, list):
        facts = []
    by_id, malformed = _usable_facts(facts, out)
    docs, textless = _documents(documents)
    hashes = {d.get("doc_id"): d.get("text_sha256") for d in
              (document_index if isinstance(document_index, list) else []) if isinstance(d, dict)}
    sentences = split_sentences(letter)
    if not sentences:
        out.problems.append(Problem("cited", "the letter is empty"))
        return out
    for s in sentences:
        _check_sentence(s, by_id, out, malformed, code_lines)
    _check_spans({t for s in sentences for t in s.tags}, by_id, docs, out, hashes, textless)
    if coverage is not None:
        _check_absences(sentences, coverage, out, code_lines)
    if criteria is not None:
        gate_failed = ((decision == "DENIED" and denial_reason not in (None, "criteria_not_met"))
                       or any(v != "MET" for v in (gates or {}).values()))
        _check_criteria(sentences, criteria, decision, out, gate_failed)
    return out
