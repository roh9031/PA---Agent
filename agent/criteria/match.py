"""Sort the extractor's facts into a policy's evidence types: the policy engine's first step.

Implements a fact match (evidence_types[].match in schemas/policy.schema.json, section 3 of
docs/design/policy-semantics.md): the fact's type and source, the present / subject / temporality
defaults and overrides, the term tests, classify, and where filters (an attribute the fact does not
state passes). Terms are case-insensitive whole words or phrases, tested clause by clause: a
terms_none word vetoes only its own clause ("Severe stenosis at L4-L5. No significant stenosis
elsewhere." is still stenosis), and a word preceded by a negation in its clause ("no significant
improvement", "denies saddle anesthesia") does not count, unless the fact itself is a denial
(present: false), which the extractor has already read. No LLM: the same fact always lands in the
same evidence types.
"""

from __future__ import annotations

import re
from functools import cache

CLAUSE_BREAK = re.compile(r"[.;,\n|]+")
# Abbreviations written with periods ("M.D.", "D.O.") are joined first, so the clause split does not
# cut them apart.
DOTTED = re.compile(r"\b([a-z])\.([a-z])\.?(?![a-z])")
# A word preceded by one of these within NEGATION_WINDOW words of its clause is negated. Words that
# limit rather than deny ("cannot", "unable", "little") are not negations: "can't walk" is a limit.
NEGATIONS = {"no", "not", "without", "denies", "denied", "deny", "denying", "negative", "never",
             "none", "nor", "neither", "hasn't", "hasnt", "haven't", "isn't", "wasn't", "doesn't",
             "didn't", "wouldn't"}
NEGATION_WINDOW = 4
# A shorter reach for negations that name only what follows them closely: "negative Babinski" and
# "negative for clonus" are negated, but in "SLR negative bilaterally with ataxic gait" the
# "negative" belongs to the SLR, not to the gait.
NEGATION_REACH = {"negative": 2}
# A negation never reaches past one of these: "no fever but sustained clonus" has clonus.
SCOPE_ENDS = {"but", "however", "although", "though", "yet", "except", "whereas", "aside", "apart"}


@cache
def _pattern(term: str) -> re.Pattern:
    # Whole words: not preceded or followed by a letter or digit, so "symmetric" misses
    # "asymmetric" and "1+" matches "1+ and".
    return re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])")


def negated(clause: str, start: int) -> bool:
    """A negation word among the NEGATION_WINDOW words before position start (fewer for a word in
    NEGATION_REACH), with no SCOPE_ENDS word between it and the term."""
    before = re.findall(r"[a-z']+", clause[:start])[-NEGATION_WINDOW:]
    for distance, word in enumerate(reversed(before), 1):
        if word in SCOPE_ENDS:
            return False
        if word in NEGATIONS and distance <= NEGATION_REACH.get(word, NEGATION_WINDOW):
            return True
    return False


def hits(clause: str, terms, negation: bool = True, want_negated: bool = False) -> bool:
    """A term occurs in the clause: not negated (or, with want_negated, only negated). With
    negation off every occurrence counts."""
    for term in terms:
        for m in _pattern(term).finditer(clause):
            if not negation or negated(clause, m.start()) == want_negated:
                return True
    return False


def clauses(text: str) -> list[str]:
    """Clauses of a fact's words: split at sentence and clause punctuation and between fields."""
    return [c.strip() for c in CLAUSE_BREAK.split(text) if c.strip()]


def kept_clauses(text: str, test: dict, negation: bool = True) -> tuple[list[str], bool]:
    """The clauses left after the terms_none veto, and whether there were any clauses at all."""
    every = clauses(text)
    return [c for c in every if not hits(c, test.get("terms_none", ()), negation)], bool(every)


def passes_terms(text: str, test: dict, negation: bool = True) -> bool:
    """Drop every clause with a terms_none word; then a terms_any word (and a terms_also_any word,
    when given) must appear in what is left, not negated. A fact whose every clause is vetoed fails;
    a fact with no words passes a test that names none (a structured order has no text)."""
    kept, had_any = kept_clauses(text, test, negation)
    if had_any and not kept:
        return False
    if "terms_any" in test and not any(hits(c, test["terms_any"], negation) for c in kept):
        return False
    return "terms_also_any" not in test or any(
        hits(c, test["terms_also_any"], negation) for c in kept)


def class_passes(kept: list[str], test: dict, negation: bool) -> bool:
    """A classify class: its own terms_none, then a terms_any word not negated, or a
    terms_negated_any word that is negated ("not improving" is unchanged)."""
    own = [c for c in kept if not hits(c, test.get("terms_none", ()), negation)]
    if "terms_also_any" in test and not any(hits(c, test["terms_also_any"], negation) for c in own):
        return False
    return (any(hits(c, test.get("terms_any", ()), negation) for c in own)
            or (negation and any(hits(c, test.get("terms_negated_any", ()), negation, True)
                                 for c in own)))


def fact_text(fact: dict, fields) -> str:
    """The fact's words in the given fields (quote is the fact's own, the rest its value's), one
    field per clause, lower-cased, with dotted abbreviations joined."""
    value = fact.get("value") or {}
    parts = [fact.get("quote") if f == "quote" else value.get(f) for f in fields]
    text = " | ".join(str(p) for p in parts if p).lower().replace("’", "'")
    return DOTTED.sub(r"\1\2", text)


def normalize(value):
    """Strings compare trimmed and lower-cased; anything else as it is."""
    return value.strip().lower() if isinstance(value, str) else value


def _number(value):
    """A number, or a string holding one ("7"); anything else is not ordered."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def compare(value, test: dict) -> bool:
    """A comparison object (gt, gte, lt, lte, eq, in, not_in); every key must hold. Strings compare
    case-insensitively; ordering needs a number."""
    for op, expected in test.items():
        if op in ("gt", "gte", "lt", "lte"):
            n = _number(value)
            ok = n is not None and {"gt": n > expected, "gte": n >= expected, "lt": n < expected,
                                    "lte": n <= expected}[op]
        else:
            listed = [normalize(x) for x in (expected if op != "eq" else [expected])]
            ok = (normalize(value) in listed) != (op == "not_in")
        if not ok:
            return False
    return True


def match_fact(fact: dict, evidence_type: dict, policy: dict) -> dict | None:
    """The fact's value (present filled in, empty strings unstated, any classify attribute set) if
    the fact is evidence of this type, else None."""
    match = evidence_type["match"]
    if not isinstance(fact.get("value"), dict) or fact.get("type") not in match.get("fact_types", ()):
        return None
    if ((fact.get("source") or {}).get("kind") or "note") not in match.get("sources",
                                                                            ("note", "resource")):
        return None
    defaults = policy["evaluation"]["fact_defaults"]
    value = {k: (None if isinstance(v, str) and not v.strip() else v)
             for k, v in fact["value"].items()}
    value["present"] = value.get("present") is not False
    if value["present"] not in match.get("present", defaults["present"]):
        return None
    if value.get("subject") not in defaults["subject"]:
        return None
    if value.get("temporality") not in match.get("temporality", defaults["temporality"]):
        return None
    # A denial was read by the extractor; negation scope applies to everything else.
    negation = value["present"]
    text = fact_text(fact, match.get("fields", policy["evaluation"]["term_fields"]))
    terms = {k: match[k] for k in ("terms_any", "terms_also_any", "terms_none") if k in match}
    applies = fact["type"] in match.get("terms_apply_to", match["fact_types"])
    if applies and not passes_terms(text, terms, negation):
        return None
    if "classify" in match:
        kept, _ = kept_clauses(text, terms, negation)
        found = next((c["value"] for c in match["classify"]["classes"]
                      if class_passes(kept, c, negation)), None)
        if found is not None:
            value[match["classify"]["attribute"]] = found
    for name, test in match.get("where", {}).items():
        if value.get(name) is not None and not compare(value[name], test):
            return None
    return value
