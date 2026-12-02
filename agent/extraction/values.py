"""Code checks on the values the model attaches to a note fact (docs/design/extractor.md, s6).

The span check proves the quote is in the note; this module proves each value field is backed by
that quote, so a reply of {kind: rehab_course, quote: "PT x2 visits", count: 6} cannot flip a
criterion. A field the quote does not support is dropped from the fact and recorded (the fact and
its verified quote stay). Also validates the shape of each model item, so a malformed reply is
rejected item by item instead of crashing the run.
"""

from __future__ import annotations

import re
from datetime import date

ENUMS = {"subject": {"patient", "family"}, "temporality": {"current", "historical", "planned"},
         "response": {"relief", "partial", "no_relief", "intolerant"},
         "side": {"left", "right", "bilateral"}}
STRINGS = ("text", "unit", "date", "drug", "specialty")

WORDS = {w: i for i, w in enumerate([
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen", "twenty"])}
# full words ignore case; the one-letter abbreviations (L, R, B/L) must be capitals
SIDE = {"left": re.compile(r"(?i:\bleft\b|\blt\b)|\bL\b|\(L\)|\bLLE\b"),
        "right": re.compile(r"(?i:\bright\b|\brt\b)|\bR\b|\(R\)|\bRLE\b"),
        "bilateral": re.compile(r"(?i:\bbilat|\bboth\b|\bsymm)|\bB/L\b|\bBLE\b")}
# a response quote ("no relief") rarely repeats the drug: the drug may instead be named in the note
# just before the quote (same line or sentence run), and the fact then says so (drug_in: context)
DRUG_CONTEXT_CHARS = 250
# words a note uses for each kind of response; "no relief" is checked before "relief"
RESPONSE = {
    "no_relief": r"\bno (relief|help|benefit|improvement|change|effect)|n['o]t help|not effective|"
                 r"ineffective|without (relief|benefit|improvement)|did nothing|didn't do|failed|"
                 r"unchanged|no better|not better|nothing helped|n't doing anything|not doing anything",
    "partial": r"partial|partly|some relief|somewhat|a little|a bit|mild(ly)? (relief|help|improv)|"
               r"edge off|"
               r"minimal|modest|slight|limited (relief|benefit)|only helps|temporar",
    "relief": r"relie|help|improv|better|resolved|effective|benefit",
    "intolerant": r"stop|side effect|intoleran|nause|upset|GI |dizz|drows|rash|allerg|discontinu|"
                  r"tolerat|sedat|constipat",
}
SPECIALTY_ALIASES = {"primary care": ("pcp", "primary", "family", "internal medicine", "fm", "im"),
                     "orthopedic": ("ortho",), "neurology": ("neuro",),
                     "neurosurgery": ("neurosurg", "nsgy"), "rheumatology": ("rheum",),
                     "pain management": ("pain",), "physical therapy": ("pt", "physio", "therap"),
                     "chiropractic": ("chiro", "dc")}

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def shape_problem(item) -> str | None:
    """Why a model item cannot become a fact at all, or None."""
    if not isinstance(item, dict):
        return f"malformed item (a {type(item).__name__}, not an object)"
    if not isinstance(item.get("quote"), str) or not item["quote"]:
        return "malformed item (no quote string)"
    return None


def clean_types(item: dict) -> tuple[dict, list[tuple[str, object, str]]]:
    """The value fields with the right JSON types; wrong ones dropped as (field, value, reason)."""
    out, dropped = {}, []
    for k, v in item.items():
        if k in ("kind", "quote") or v is None:
            continue
        ok = ((k == "present" and isinstance(v, bool))
              or (k == "number" and isinstance(v, (int, float)) and not isinstance(v, bool))
              or (k == "count" and isinstance(v, int) and not isinstance(v, bool))
              or (k in ENUMS and v in ENUMS[k])
              or (k in STRINGS and isinstance(v, str)))
        if ok:
            out[k] = v
        else:
            dropped.append((k, v, "wrong type or value"))
    return out, dropped


def numbers_in(quote: str) -> set[float]:
    found = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", quote)}
    found |= {float(WORDS[w]) for w in re.findall(r"[a-z]+", quote.lower()) if w in WORDS}
    return found


def _year(y: str, anchor: date | None) -> int:
    if len(y) == 4:
        return int(y)
    century = (anchor.year // 100 * 100) if anchor else 2000
    return century + int(y)


def dates_in(quote: str, anchor: date | None) -> list[date]:
    """Dates written in the quote (ISO, m/d/yy[yy], m/d, 'Mar 22[, 2026]'); a date without a year
    takes the note's year, or the year before if that would put it after the note."""
    out = []
    for y, m, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", quote):
        out.append((int(y), int(m), int(d)))
    for m, d, y in re.findall(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?(?![\d/])", quote):
        if y:
            out.append((_year(y, anchor), int(m), int(d)))
        elif anchor:
            out.append((None, int(m), int(d)))
    for mon, d, y in re.findall(r"\b([A-Z][a-z]{2})[a-z]*\.? (\d{1,2})(?:,? (\d{4}))?\b", quote):
        if mon.lower() in MONTHS:
            out.append((int(y) if y else None, MONTHS[mon.lower()], int(d)))
    days = []
    for y, m, d in out:
        try:
            if y is None:
                if anchor is None:
                    continue
                x = date(anchor.year, m, d)
                days.append(x if x <= anchor else date(anchor.year - 1, m, d))
            else:
                days.append(date(y, m, d))
        except ValueError:  # 13/45 is not a date
            continue
    return sorted(set(days))


def parse_date(value: str, anchor: date | None) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        found = dates_in(value, anchor)
        return found[0] if len(found) == 1 else None


def check(kind: str, value: dict, quote: str, note,
          start: int | None = None) -> tuple[dict, list[tuple[str, object, str]]]:
    """(value with only supported fields, dropped fields). `note` gives the date, author and text;
    `start` is where the quote begins in the note text (for the drug's context)."""
    v, dropped = dict(value), []

    def drop(field, why):
        dropped.append((field, v.pop(field), why))

    nums = numbers_in(quote)
    for field in ("number", "count"):
        if field in v and float(v[field]) not in nums:
            drop(field, f"{v[field]:g} is not in the quote")
    if "date" in v:
        d = parse_date(v["date"], note.date)
        if d is None:
            drop("date", "not a date")
        elif d not in dates_in(quote, note.date) and d != note.date:
            drop("date", f"{d} is neither in the quote nor the note's date")
        else:
            v["date"] = d.isoformat()
    if "drug" in v:
        words = re.findall(r"[a-z]{3,}", v["drug"].lower())
        before = (note.text[max(0, start - DRUG_CONTEXT_CHARS):start].lower()
                  if start is not None and note.text else "")
        if words and words[0] in quote.lower():
            v["drug_in"] = "quote"
        elif words and words[0] in before:
            v["drug_in"] = "context"
        else:
            drop("drug", "the drug name is in neither the quote nor the text just before it")
    if "side" in v and not SIDE[v["side"]].search(quote):
        drop("side", "the quote names no such side")
    if "response" in v:
        q = quote.lower()
        negated = re.search(RESPONSE["no_relief"], q, re.IGNORECASE)
        if not re.search(RESPONSE[v["response"]], q, re.IGNORECASE):
            drop("response", "the quote has no wording for this response")
        elif v["response"] in ("relief", "partial") and negated and not re.search(
                RESPONSE["partial"], q, re.IGNORECASE):
            # "no relief" contains "relief": a positive response needs a quote that is not negative
            drop("response", "the quote says the treatment did not help")
    if "specialty" in v:
        s = v["specialty"].lower()
        context = f"{quote} {note.specialty} {note.title} {note.service} {note.credential}".lower()
        aliases = next((a for k, a in SPECIALTY_ALIASES.items() if k in s or s in k), ())
        if not (s in context or any(re.search(rf"\b{re.escape(a)}", context) for a in aliases)):
            drop("specialty", "neither the quote nor the note's author names this specialty")
    in_quote = dates_in(quote, note.date)
    if in_quote:  # code-read, so the policy engine can place a dated fact in its window
        v["quote_dates"] = [d.isoformat() for d in in_quote]
    return v, dropped
