"""Error injector: plants one realistic error at a time into a letter that passes verification.

Each injector takes a base case and returns mutants: the same case with exactly one error, the
error type, what changed, and which layer is meant to catch it:
- "code": the deterministic verifier (agent/verification/deterministic) must catch it;
- "llm": a change of meaning with nothing for code to compare (an overstatement, a flipped
  response with no number in it); the verifier LLM's job. Measured anyway, so the report shows what
  code alone already catches and what is left for the LLM.

A base case is a dict: {"case", "letter", "facts", "documents", "criteria", "decision",
"coverage"} (documents as {doc_id: text}); the letter must pass verification unchanged.
Mutants are deterministic: the same base case always gives the same mutants.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import date, timedelta

from agent.verification.deterministic import values
from agent.verification.deterministic.letter import TAG, split_sentences
from agent.verification.deterministic.verify import FAMILY, PLANNED, _negated_near, _support


@dataclass
class Mutant:
    error_type: str
    layer: str          # "code" or "llm": which verification layer is meant to catch it
    change: str         # what was changed, for the report
    case: dict          # the base case with the error in it


# --- helpers ---------------------------------------------------------------------------------------

def _claim_lines(letter: str) -> list[tuple[int, str]]:
    """(index, line) of narrative lines: tagged, not the request line or a code-written conclusion."""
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


_NUM = re.compile(r"(?<![\w./-])\d+(?:\.\d+)?(?![\w/-]|\.\d)")
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?\b|\b(\d{4})-(\d{2})-(\d{2})\b")
_DRUG_SWAP = {"naproxen": "ibuprofen", "ibuprofen": "naproxen", "meloxicam": "celecoxib",
              "gabapentin": "pregabalin", "cyclobenzaprine": "tizanidine"}
_FLIPS = [  # (pattern, replacement, layer)
    (r"\bdenies\b", "reports", "code"),
    (r"\bdenied\b", "reported", "code"),
    (r"\bno relief\b", "good relief", "llm"),
    (r"\bwithout relief\b", "with good relief", "llm"),
    (r"\bnot improving\b", "improving", "llm"),
    (r"\bunchanged\b", "improved", "llm"),
    (r"\bworse\b", "better", "llm"),
    (r"\bworsening\b", "improving", "llm"),
    (r"\bpartial relief\b", "complete relief", "llm"),
]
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


def _cited(line: str, facts: dict) -> list[dict]:
    return [facts[t] for t in re.findall(r"F\d+", "".join(TAG.findall(line))) if t in facts]


# --- injectors: one error each -----------------------------------------------------------------------

def number_change(case):
    for i, line in _claim_lines(case["letter"]):
        m = _first(_NUM, line, lambda m: len(m[0]) < 5)
        if m:
            n = float(m[0])
            new = f"{n + 1:g}" if n != int(n) or n < 1000 else str(int(n) + 1)
            yield Mutant("number_change", "code", f"{m[0]} -> {new}",
                         _replace_line(case, i, _sub(line, m, new)))


def date_shift(case):
    """A wrong date. Moved onto a date of a cited note it is a misattribution code cannot see (the
    note date supports the sentence), so that mutant is labelled for the verifier LLM."""
    facts = {f["fact_id"]: f for f in case["facts"]}
    for i, line in _claim_lines(case["letter"]):
        # a year-less "6/10" is a pain score, not a date: only real dates are shifted
        m = _first(_DATE, line, lambda m: bool(m.group(3) or m.group(4)
                                              or values.month_days(m[0])))
        if not m:
            continue
        new = _shift(m, 9)
        if new == m[0]:
            continue
        note_dates = {(f.get("value") or {}).get("date_of_note") for f in _cited(line, facts)}
        shifted = values.dates(new) or {date(2026, *md) for md in values.month_days(new)}
        on_note_date = any(d.isoformat() in note_dates or (d.month, d.day) in
                           {(int(n[5:7]), int(n[8:10])) for n in note_dates if n}
                           for d in shifted)
        yield Mutant("date_shift", "llm" if on_note_date else "code", f"{m[0]} -> {new}",
                     _replace_line(case, i, _sub(line, m, new)))


def drug_swap(case):
    rx = re.compile(r"\b(" + "|".join(_DRUG_SWAP) + r")\b", re.IGNORECASE)
    for i, line in _claim_lines(case["letter"]):
        m = _first(rx, line)
        if m:
            new = _DRUG_SWAP[m[1].lower()]
            new = new.capitalize() if m[1][0].isupper() else new
            yield Mutant("drug_swap", "code", f"{m[1]} -> {new}",
                         _replace_line(case, i, _sub(line, m, new)))


def response_flip(case):
    for i, line in _claim_lines(case["letter"]):
        for pat, rep, layer in _FLIPS:
            m = _first(re.compile(pat, re.IGNORECASE), line)
            if m:
                yield Mutant("meaning_flip", layer, f"{m[0]} -> {rep}",
                             _replace_line(case, i, _sub(line, m, rep)))
                break


def overstatement(case):
    for i, line in _claim_lines(case["letter"]):
        for pat, rep in _SEVERITY:
            m = _first(re.compile(pat, re.IGNORECASE), line)
            if m:
                yield Mutant("overstatement", "llm", f"{m[0]} -> {rep}",
                             _replace_line(case, i, _sub(line, m, rep)))
                break


def fabricated_finding(case):
    lines = _claim_lines(case["letter"])
    if lines:
        i, line = lines[0]
        tags = "".join(f"[{t}]" for t in re.findall(r"F\d+", "".join(TAG.findall(line))))
        for finding in ("a compression fracture", "saddle anesthesia", "a fever of 38.9 C"):
            new = f"The chart also documents {finding} {tags}."
            c = copy.deepcopy(case)
            ls = c["letter"].splitlines()
            ls.insert(i + 1, new)
            c["letter"] = "\n".join(ls) + "\n"
            yield Mutant("fabricated_finding", "code", f"added: {new}", c)


def uncited_claim(case):
    c = copy.deepcopy(case)
    ls = c["letter"].splitlines()
    ls.insert(1, "The patient also reports progressive weakness in both legs.")
    c["letter"] = "\n".join(ls) + "\n"
    yield Mutant("uncited_claim", "code", "added an uncited sentence", c)


def missing_tag(case):
    for i, line in _claim_lines(case["letter"]):
        yield Mutant("tag_removed", "code", "removed a sentence's tags",
                     _replace_line(case, i, re.sub(r"\s*" + TAG.pattern, "", line)))


def unknown_tag(case):
    lines = _claim_lines(case["letter"])
    if lines:
        i, line = lines[-1]
        m = TAG.search(line)
        yield Mutant("unknown_tag", "code", f"{m[0]} -> [F9999]",
                     _replace_line(case, i, _sub(line, m, "[F9999]")))


def wrong_citation(case):
    """A sentence's tags replaced by another sentence's tags (citing the wrong evidence)."""
    lines = _claim_lines(case["letter"])
    for (i, line), (_, other) in zip(lines, lines[1:] + lines[:1]):
        mine = set(re.findall(r"F\d+", "".join(TAG.findall(line))))
        theirs = re.findall(r"F\d+", "".join(TAG.findall(other)))
        if not theirs or mine & set(theirs):
            continue
        plain = TAG.sub("", line).rstrip(" .")
        # code can only tell a wrong citation by a value the new facts lack; when every number,
        # date, drug and key finding happens to be in them too (same note date, same CT), only
        # meaning differs, which is the verifier LLM's job
        new_facts = [f for f in case["facts"] if f["fact_id"] in theirs]
        text, ok_dates, ok_drugs = _support(new_facts)
        sentence = split_sentences(plain + ".")[0]
        polarity = any(
            ((f.get("value") or {}).get("present") is False and not _negated_near(sentence,
                                                                                 f["quote"]))
            or ((f.get("value") or {}).get("subject") == "family" and not FAMILY.search(plain))
            or ((f.get("value") or {}).get("temporality") == "planned"
                and not PLANNED.search(plain))
            for f in new_facts)
        detectable = polarity or bool(values.numbers(plain) - values.numbers(text)
                          or values.dates(plain) - ok_dates
                          or values.month_days(plain) - ({(d.month, d.day) for d in ok_dates}
                                                         | values.month_days(text))
                          or values.drugs(plain) - ok_drugs
                          or values.unsupported_terms(plain, text))
        yield Mutant("wrong_citation", "code" if detectable else "llm",
                     f"{sorted(mine)} -> {theirs}",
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
            yield Mutant("family_as_patient", "code", f"-> {new!r}", _replace_line(case, i, new))
        planned = [f for f in cited if (f.get("value") or {}).get("temporality") == "planned"]
        if planned:
            thing = ("physical therapy" if planned[0].get("type", "").startswith("rehab")
                     else "this treatment")
            new = f"The patient completed {thing} {tags}."
            yield Mutant("plan_as_done", "code", f"-> {new!r}", _replace_line(case, i, new))


def false_absence(case):
    found = {c["kind"] for c in case.get("coverage") or [] if c.get("status") == "found"}
    sentences = {"medication_response": "The response to a medication trial is not documented.",
                 "rehab_course": "Physical therapy is not documented.",
                 "evaluation": "An evaluation by a clinician is not documented."}
    for kind, s in sentences.items():
        if kind in found:
            c = copy.deepcopy(case)
            c["letter"] = c["letter"].rstrip("\n") + "\n" + s + "\n"
            yield Mutant("false_absence", "code", f"added: {s}", c)


def criterion_claim(case):
    met = [c for c, v in (case.get("criteria") or {}).items() if v.get("result") == "MET"]
    unmet = [c for c, v in (case.get("criteria") or {}).items() if v.get("result") != "MET"]
    lines = case["letter"].splitlines()
    if unmet and met:
        fid = (case["criteria"][met[0]].get("facts") or ["F1"])[0]
        c = copy.deepcopy(case)
        c["letter"] = c["letter"].rstrip("\n") + (f"\nThese findings also meet criterion "
                                                  f"{unmet[0].removeprefix('C')} [{fid}].\n")
        yield Mutant("criterion_not_met_argued", "code", f"argued {unmet[0]}", c)
    for i, line in enumerate(lines):
        if re.search(r"\bmeet criterion\b", line):
            c = copy.deepcopy(case)
            c["letter"] = "\n".join(lines[:i] + lines[i + 1:]) + "\n"
            yield Mutant("criterion_dropped", "code", "removed the met-criterion line", c)


def quote_tamper(case):
    """A cited note fact whose quote no longer matches its note (a tampered extractor output)."""
    cited = {t for _, line in _claim_lines(case["letter"])
             for t in re.findall(r"F\d+", "".join(TAG.findall(line)))}
    for f in case["facts"]:
        if f["fact_id"] in cited and (f.get("source") or {}).get("kind") != "resource":
            c = copy.deepcopy(case)
            g = next(x for x in c["facts"] if x["fact_id"] == f["fact_id"])
            g["quote"] = g["quote"][:-1] + ("X" if g["quote"][-1:] != "X" else "Y")
            yield Mutant("quote_tampered", "code", f"{f['fact_id']}'s quote changed", c)
            return


INJECTORS = (number_change, date_shift, drug_swap, response_flip, overstatement,
             fabricated_finding, uncited_claim, missing_tag, unknown_tag, wrong_citation, polarity,
             false_absence, criterion_claim, quote_tamper)


def mutants(case: dict) -> list[Mutant]:
    out = []
    for inject in INJECTORS:
        out += list(inject(case))
    return out

