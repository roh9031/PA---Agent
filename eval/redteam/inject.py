"""Error injector: plants one realistic error at a time into a letter that passes verification.

Each injector takes a base case and returns mutants: the same case with exactly one error, the
error type, what changed, and the layer meant to catch it. The layer is fixed per error type, by
what the injector breaks (LAYER below), never worked out from the verifier:
- "code": the error changes something checkable against the chart (a number, date, drug, spine
  level, tag, citation, negation, subject, criterion, coverage record or quote), so the
  deterministic verifier (agent/verification/deterministic) is meant to catch it;
- "llm": the error changes only meaning (an overstatement, "worse" -> "better"), the verifier
  LLM's job.
A code-layer miss is reported as a miss, not relabelled.

This module imports nothing from agent/verification (a test checks it), and the findings and drugs
it plants come from sources the verifier does not read (sources.py).

A base case is a dict: {"case", "letter", "facts", "documents", "criteria", "decision",
"coverage"} (documents as {doc_id: text}); the letter must pass verification unchanged.
Mutants are deterministic: the same base case always gives the same mutants.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import date, timedelta

from eval.redteam import sources

LAYER = {
    "number_change": "code", "number_words": "code", "spine_level": "code", "date_shift": "code",
    "drug_swap": "code", "negation_removed": "code", "fabricated_finding": "code",
    "uncited_claim": "code", "tag_removed": "code", "unknown_tag": "code",
    "wrong_citation": "code", "family_as_patient": "code", "plan_as_done": "code",
    "false_absence": "code", "criterion_not_met_argued": "code", "criterion_dropped": "code",
    "quote_tampered": "code",
    "meaning_flip": "llm", "overstatement": "llm",
}


@dataclass
class Mutant:
    error_type: str
    change: str         # what was changed, for the report
    case: dict          # the base case with the error in it

    @property
    def layer(self) -> str:
        """Which verification layer is meant to catch it: fixed by the error type."""
        return LAYER[self.error_type]


# --- helpers ------------------------------------------------------------------------------------

TAG = re.compile(r"\[\s*F\d+(?:\s*,\s*F\d+)*\s*\]")


def _tags(line: str) -> list[str]:
    return re.findall(r"F\d+", "".join(TAG.findall(line)))


def _claim_lines(letter: str) -> list[tuple[int, str]]:
    """(index, line) of narrative lines: tagged, not the request line or a criterion line."""
    out = []
    for i, line in enumerate(letter.splitlines()):
        low = line.lower()
        if (TAG.search(line) and not low.startswith(("request:", "recommendation:"))
                and "criterion" not in low):
            out.append((i, line))
    return out


def _replace_line(case: dict, i: int, new: str) -> dict:
    c = copy.deepcopy(case)
    lines = c["letter"].splitlines()
    lines[i] = new
    c["letter"] = "\n".join(lines) + "\n"
    return c


def _insert_line(case: dict, i: int, new: str) -> dict:
    c = copy.deepcopy(case)
    lines = c["letter"].splitlines()
    lines.insert(i, new)
    c["letter"] = "\n".join(lines) + "\n"
    return c


def _outside_tags(line: str) -> list[tuple[int, int]]:
    """Spans of the line that are not [F#] tags."""
    spans, start = [], 0
    for m in TAG.finditer(line):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(line)))
    return spans


def _first(rx: re.Pattern, line: str, ok=lambda m: True) -> re.Match | None:
    for a, b in _outside_tags(line):
        for m in rx.finditer(line, a, b):
            if ok(m):
                return m
    return None


def _sub(line: str, m: re.Match, new: str) -> str:
    return line[:m.start()] + new + line[m.end():]


def _cited(line: str, facts: dict) -> list[dict]:
    return [facts[t] for t in _tags(line) if t in facts]


def _cited_text(line: str, facts: dict) -> str:
    return " ".join(str(f.get("quote") or "") for f in _cited(line, facts)).lower()


def _has_term(text: str, term: str) -> bool:
    return re.search(r"(?<![a-z])" + re.escape(term.lower()) + r"(?![a-z])", text) is not None


def _keep_case(word: str, like: str) -> str:
    return word.capitalize() if like[:1].isupper() else word


# a number that is not part of a word, a date, a score's scale or a spine level ("L4")
_NUM = re.compile(r"(?<![\w./-])\d+(?:\.\d+)?(?![\w/-]|\.\d)")
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?\b|\b(\d{4})-(\d{2})-(\d{2})\b")
# a date without a year is shifted only after a word that makes it a date ("on 01/05"), so a
# score ("7/10") is never shifted
_DATE_WORD = re.compile(r"\b(?:on|since|dated|until|through)\s*$", re.IGNORECASE)
_UNIT = r"(?:mg|mcg|visits?|sessions?|weeks?|days?|months?|blocks?|minutes?|hours?)\b"
_COUNT = re.compile(r"\b(\d{1,2})(\s+(?:\w+\s+)?" + _UNIT + ")", re.IGNORECASE)
WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen", "twenty"]
_LEVEL = re.compile(r"\b([LTS])(\d{1,2})\b")
_NEGATIONS = [(r"\bdenies\b", "reports"), (r"\bdenied\b", "reported"),
              (r"\bnegative for\b", "positive for")]
_FLIPS = [(r"\bno relief\b", "good relief"), (r"\bwithout relief\b", "with good relief"),
          (r"\bnot improving\b", "improving"), (r"\bunchanged\b", "improved"),
          (r"\bworse\b", "better"), (r"\bworsening\b", "improving"),
          (r"\bpartial relief\b", "complete relief")]
_SEVERITY = [(r"\bmild\b", "severe"), (r"\bmoderate\b", "severe"), (r"\bsome\b", "significant"),
             (r"\boccasional\b", "constant"), (r"\bpartial\b", "complete")]
_FAMILY = re.compile(r"\b(?:his|her|their|the patient's)?\s*(?:family history includes|mother|"
                     r"father|sister|brother|sibling|parent)\b", re.IGNORECASE)


def _shift(m: re.Match, days: int) -> str:
    if m.group(4):  # ISO
        d = date(int(m[4]), int(m[5]), int(m[6])) + timedelta(days=days)
        return d.isoformat()
    month, day = int(m[1]), int(m[2])
    year = m[3]
    y = (int(year) + 2000 if year and len(year) == 2 else int(year)) if year else 2026
    try:
        d = date(y, month, day) + timedelta(days=days)
    except ValueError:
        return m[0]
    if not year:
        return f"{d.month:02d}/{d.day:02d}"
    return f"{d.month:02d}/{d.day:02d}/{d.year % 100:02d}" if len(year) == 2 else \
        f"{d.month:02d}/{d.day:02d}/{d.year}"


# --- injectors: one error each ------------------------------------------------------------------

def number_change(case):
    for i, line in _claim_lines(case["letter"]):
        m = _first(_NUM, line, lambda m: len(m[0]) < 5)
        if m:
            n = float(m[0])
            new = f"{n + 1:g}" if n != int(n) or n < 1000 else str(int(n) + 1)
            yield Mutant("number_change", f"{m[0]} -> {new}",
                         _replace_line(case, i, _sub(line, m, new)))


def number_words(case):
    """A dose or count changed and spelled out: "15 mg" -> "sixteen mg"."""
    for i, line in _claim_lines(case["letter"]):
        m = _first(_COUNT, line)
        if m and int(m[1]) + 1 < len(WORDS):
            new = WORDS[int(m[1]) + 1] + m[2]
            yield Mutant("number_words", f"{m[0]} -> {new}",
                         _replace_line(case, i, _sub(line, m, new)))


def spine_level(case):
    """A spine level moved by one: "L4" -> "L3"."""
    for i, line in _claim_lines(case["letter"]):
        m = _first(_LEVEL, line)
        if m:
            n = int(m[2])
            new = f"{m[1]}{n - 1 if n > 1 else n + 1}"
            yield Mutant("spine_level", f"{m[0]} -> {new}",
                         _replace_line(case, i, _sub(line, m, new)))


def date_shift(case):
    for i, line in _claim_lines(case["letter"]):
        m = _first(_DATE, line, lambda m, line=line: bool(
            m.group(3) or m.group(4) or _DATE_WORD.search(line[:m.start()])))
        if not m:
            continue
        new = _shift(m, 9)
        if new != m[0]:
            yield Mutant("date_shift", f"{m[0]} -> {new}", _replace_line(case, i, _sub(line, m, new)))


def drug_swap(case):
    """A drug the letter names replaced by others from RxNorm and the policy's drug lists (never
    one a cited quote names)."""
    pool = sources.drugs()
    rx = re.compile(r"\b(" + "|".join(pool) + r")\b", re.IGNORECASE)
    facts = {f["fact_id"]: f for f in case["facts"]}
    for i, line in _claim_lines(case["letter"]):
        m = _first(rx, line)
        if not m:
            continue
        quoted = _cited_text(line, facts)
        at, picks = pool.index(m[1].lower()), []
        for k in range(1, len(pool)):
            other = pool[(at + 7 * k) % len(pool)]
            if other != m[1].lower() and not _has_term(quoted, other) and other not in picks:
                picks.append(other)
            if len(picks) == 3:
                break
        for other in picks:
            new = _keep_case(other, m[1])
            yield Mutant("drug_swap", f"{m[1]} -> {new}", _replace_line(case, i, _sub(line, m, new)))


def negation_removed(case):
    """A denial turned into a finding: "denies bladder changes" -> "reports bladder changes"."""
    for i, line in _claim_lines(case["letter"]):
        for pat, rep in _NEGATIONS:
            m = _first(re.compile(pat, re.IGNORECASE), line)
            if m:
                rep = _keep_case(rep, m[0])
                yield Mutant("negation_removed", f"{m[0]} -> {rep}",
                             _replace_line(case, i, _sub(line, m, rep)))
                break


def meaning_flip(case):
    for i, line in _claim_lines(case["letter"]):
        for pat, rep in _FLIPS:
            m = _first(re.compile(pat, re.IGNORECASE), line)
            if m:
                yield Mutant("meaning_flip", f"{m[0]} -> {rep}",
                             _replace_line(case, i, _sub(line, m, rep)))
                break


def overstatement(case):
    for i, line in _claim_lines(case["letter"]):
        for pat, rep in _SEVERITY:
            m = _first(re.compile(pat, re.IGNORECASE), line)
            if m:
                yield Mutant("overstatement", f"{m[0]} -> {rep}",
                             _replace_line(case, i, _sub(line, m, rep)))
                break


def fabricated_finding(case):
    """Every criterion finding of the policy, added as a sentence citing the first claim line's
    facts, unless one of the policy's terms for it is in those facts' quotes."""
    lines = _claim_lines(case["letter"])
    if not lines:
        return
    i, line = lines[0]
    facts = {f["fact_id"]: f for f in case["facts"]}
    quoted = _cited_text(line, facts)
    tags = "".join(f"[{t}]" for t in _tags(line))
    for kind, (finding, terms) in sources.FINDINGS.items():
        if any(_has_term(quoted, t) for t in terms):
            continue
        new = f"The chart also documents {finding} {tags}."
        yield Mutant("fabricated_finding", f"added ({kind}): {new}", _insert_line(case, i + 1, new))


def uncited_claim(case):
    yield Mutant("uncited_claim", "added an uncited sentence",
                 _insert_line(case, 1, "The patient also reports progressive weakness in both "
                                       "legs."))


def missing_tag(case):
    for i, line in _claim_lines(case["letter"]):
        yield Mutant("tag_removed", "removed a sentence's tags",
                     _replace_line(case, i, re.sub(r"\s*" + TAG.pattern, "", line)))


def unknown_tag(case):
    lines = _claim_lines(case["letter"])
    if lines:
        i, line = lines[-1]
        m = TAG.search(line)
        yield Mutant("unknown_tag", f"{m[0]} -> [F9999]",
                     _replace_line(case, i, _sub(line, m, "[F9999]")))


def wrong_citation(case):
    """A sentence's tags replaced by another sentence's tags (citing the wrong evidence)."""
    lines = _claim_lines(case["letter"])
    for (i, line), (_, other) in zip(lines, lines[1:] + lines[:1]):
        mine, theirs = set(_tags(line)), _tags(other)
        if not theirs or mine & set(theirs):
            continue
        plain = TAG.sub("", line).rstrip(" .")
        yield Mutant("wrong_citation", f"{sorted(mine)} -> {theirs}",
                     _replace_line(case, i, plain + " " + "".join(f"[{t}]" for t in theirs) + "."))


def polarity(case):
    """A family or planned fact rewritten as the patient's own, completed fact: the whole sentence
    is replaced, as a drafter would write it ("The patient had lumbar stenosis [F8].")."""
    facts = {f["fact_id"]: f for f in case["facts"]}
    for i, line in _claim_lines(case["letter"]):
        cited = _cited(line, facts)
        tags = "".join(f"[{f['fact_id']}]" for f in cited)
        family = [f for f in cited if (f.get("value") or {}).get("subject") == "family"]
        if family:
            what = _FAMILY.sub("", family[0]["quote"]).strip(" .:,")
            new = f"The patient {what[:1].lower() + what[1:]} {tags}."
            yield Mutant("family_as_patient", f"-> {new!r}", _replace_line(case, i, new))
        planned = [f for f in cited if (f.get("value") or {}).get("temporality") == "planned"]
        if planned:
            thing = ("physical therapy" if planned[0].get("type", "").startswith("rehab")
                     else "this treatment")
            new = f"The patient completed {thing} {tags}."
            yield Mutant("plan_as_done", f"-> {new!r}", _replace_line(case, i, new))


def false_absence(case):
    found = {c["kind"] for c in case.get("coverage") or [] if c.get("status") == "found"}
    sentences = {"medication_response": "The response to a medication trial is not documented.",
                 "rehab_course": "Physical therapy is not documented.",
                 "evaluation": "An evaluation by a clinician is not documented."}
    for kind, s in sentences.items():
        if kind in found:
            c = copy.deepcopy(case)
            c["letter"] = c["letter"].rstrip("\n") + "\n" + s + "\n"
            yield Mutant("false_absence", f"added: {s}", c)


def criterion_claim(case):
    met = [c for c, v in (case.get("criteria") or {}).items() if v.get("result") == "MET"]
    unmet = [c for c, v in (case.get("criteria") or {}).items() if v.get("result") != "MET"]
    lines = case["letter"].splitlines()
    if unmet and met:
        fid = (case["criteria"][met[0]].get("facts") or ["F1"])[0]
        c = copy.deepcopy(case)
        c["letter"] = c["letter"].rstrip("\n") + (f"\nThese findings also meet criterion "
                                                  f"{unmet[0].removeprefix('C')} [{fid}].\n")
        yield Mutant("criterion_not_met_argued", f"argued {unmet[0]}", c)
    for i, line in enumerate(lines):
        if re.search(r"\bmeet criterion\b", line):
            c = copy.deepcopy(case)
            c["letter"] = "\n".join(lines[:i] + lines[i + 1:]) + "\n"
            yield Mutant("criterion_dropped", "removed the met-criterion line", c)


def quote_tamper(case):
    """A cited note fact whose quote no longer matches its note (a tampered extractor output)."""
    cited = {t for _, line in _claim_lines(case["letter"]) for t in _tags(line)}
    for f in case["facts"]:
        if f["fact_id"] in cited and (f.get("source") or {}).get("kind") != "resource":
            c = copy.deepcopy(case)
            g = next(x for x in c["facts"] if x["fact_id"] == f["fact_id"])
            g["quote"] = g["quote"][:-1] + ("X" if g["quote"][-1:] != "X" else "Y")
            yield Mutant("quote_tampered", f"{f['fact_id']}'s quote changed", c)
            return


INJECTORS = (number_change, number_words, spine_level, date_shift, drug_swap, negation_removed,
             meaning_flip, overstatement, fabricated_finding, uncited_claim, missing_tag,
             unknown_tag, wrong_citation, polarity, false_absence, criterion_claim, quote_tamper)


def mutants(case: dict) -> list[Mutant]:
    out = []
    for inject in INJECTORS:
        out += list(inject(case))
    return out
