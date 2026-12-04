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

import itertools
import re
from functools import cache

CLAUSE_BREAK = re.compile(r"[.;,\n|]+")
# Abbreviations written with periods ("M.D.", "D.O.") are joined first, so the clause split does not
# cut them apart.
DOTTED = re.compile(r"\b([a-z])\.([a-z])\.?(?![a-z])")
# A word preceded by one of these within NEGATION_WINDOW words of its clause is negated. Words that
# limit rather than deny ("cannot", "unable", "little") are not negations: "can't walk" is a limit.
NEGATIONS = {"no", "not", "without", "denies", "denied", "deny", "denying", "negative", "neg",
             "never", "none", "nor", "neither", "absence", "hasn't", "hasnt", "haven't", "isn't",
             "wasn't", "doesn't", "didn't", "wouldn't"}
NEGATION_WINDOW = 4
# A shorter reach for negations that name only what follows them closely: "negative Babinski" and
# "negative for clonus" are negated, but in "SLR negative bilaterally with ataxic gait" the
# "negative" belongs to the SLR, not to the gait.
NEGATION_REACH = {"negative": 2, "neg": 2, "absence": 2}
# A negation never reaches past one of these: "no fever but sustained clonus" has clonus, "no
# symptoms other than retention" has retention.
SCOPE_ENDS = {"but", "however", "although", "though", "yet", "except", "whereas", "aside", "apart",
              "than", "besides"}
# A negated list: in "no stenosis or spondylolisthesis" the "no" reaches past "or" to every item.
LIST_JOINS = {"or", "nor"}
# Words right after a term that deny it: "Spondylolisthesis: none", "Romberg test normal",
# "clonus not elicited" (within AFTER_REACH words; "absent" is left out: "reflex absent" is a finding).
AFTER_NEGATIONS = {"none", "negative", "neg", "normal", "unremarkable", "intact"}
AFTER_NOT = {"seen", "identified", "present", "elicited", "detected", "appreciated", "found",
             "noted", "demonstrated"}
AFTER_REACH = 2
# A clause that starts a new list item, or affirms something, ends a negated list ("No acute
# distress, ataxic gait" keeps the gait).
LIST_ITEM_WORDS = 5
AFFIRMATIONS = {"present", "positive", "noted", "seen", "shows", "showed", "reveals", "revealed",
                "demonstrates", "reports", "reported", "endorses", "complains", "has", "with", "is",
                "are", "was", "were"}
# Shorthand written out before the term tests: "w/o" is "without", "(-)" negative, "(+)" positive,
# "L>R" left greater than right.
SHORTHAND = (("w/o", " without "), ("(-)", " neg "), ("(+)", " positive "),
             ("l>r", " left greater than right "), ("r>l", " right greater than left "))
# A denial that is only partial ("reflexes otherwise symmetric") denies nothing on its own.
PARTIAL_DENIAL = ("otherwise", "elsewhere", "except", "remainder")


# Words a bare comma item may hold besides its term (see together()).
BARE_FILLER = {"a", "an", "the", "and", "or", "of", "with", "for", "from", "in", "on", "at", "to",
               "by", "is", "are", "was", "were", "be", "as", "also", "very", "left", "right", "l",
               "r", "lt", "rt", "bilateral", "bilaterally", "both"}


class Clause(str):
    """A clause of a fact's words; in_negated_list: the clause continues a list a negation opened
    in an earlier clause of the same sentence ("No fracture, spondylolysis, or listhesis");
    sentence / position: where it sits (sentence number, comma item number)."""

    in_negated_list = False
    sentence = None
    position = -1


@cache
def _pattern(term: str) -> re.Pattern:
    # Whole words: not preceded or followed by a letter or digit, so "symmetric" misses
    # "asymmetric" and "1+" matches "1+ and".
    return re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])")


WORD = re.compile(r"[a-z']+")


def _negated_before(clause: str, start: int) -> bool:
    """A negation word among the NEGATION_WINDOW words before position start (fewer for a word in
    NEGATION_REACH), with no SCOPE_ENDS word between it and the term; a list join ("or", "nor")
    passes the negation of the item before it on ("no stenosis or spondylolisthesis")."""
    words = list(WORD.finditer(clause[:start]))
    for distance, m in enumerate(reversed(words[-NEGATION_WINDOW:]), 1):
        word = m.group()
        if word in SCOPE_ENDS:
            return False
        if word in NEGATIONS and distance <= NEGATION_REACH.get(word, NEGATION_WINDOW):
            return True
        if word in LIST_JOINS:
            return _negated_before(clause, m.start()) or getattr(clause, "in_negated_list", False)
    return getattr(clause, "in_negated_list", False) and not any(
        m.group() in SCOPE_ENDS for m in words)


def _negated_after(clause: str, end: int) -> bool:
    """A denying word within AFTER_REACH words after the term: "Romberg (-)", "clonus not elicited"."""
    after = [m.group() for m in WORD.finditer(clause[end:])][:AFTER_REACH + 1]
    for i, word in enumerate(after[:AFTER_REACH]):
        if word in SCOPE_ENDS:
            return False
        if word in AFTER_NEGATIONS or (word == "not" and i + 1 < len(after)
                                       and after[i + 1] in AFTER_NOT):
            return True
        if word == "ruled" and i + 1 < len(after) and after[i + 1] == "out":
            return True
    return False


def negated(clause: str, start: int, end: int | None = None) -> bool:
    """Section 3.4: the term at clause[start:end] is negated, before it or (given end) after it."""
    return _negated_before(clause, start) or (end is not None and _negated_after(clause, end))


def hits(clause: str, terms, negation: bool = True, want_negated: bool = False) -> bool:
    """A term occurs in the clause: not negated (or, with want_negated, only negated). With
    negation off every occurrence counts."""
    for term in terms:
        for m in _pattern(term).finditer(clause):
            if not negation or negated(clause, m.start(), m.end()) == want_negated:
                return True
    return False


def _opens_negated_list(clause: str) -> bool:
    """The clause ends inside a negation's reach ("No acute fracture"), or continues such a list."""
    return _negated_before(clause, len(clause))


def _list_item(clause: str) -> bool:
    words = [w for w in WORD.findall(clause) if w not in LIST_JOINS | {"and"}]
    return (0 < len(words) <= LIST_ITEM_WORDS
            and not any(w in SCOPE_ENDS or w in AFFIRMATIONS for w in words))


def clauses(text: str) -> list[str]:
    """Clauses of a fact's words: split at sentence and clause punctuation and between fields. In a
    sentence "No A, B, or C" (a negation in the first part, short items after it, the last one
    joined by or / nor / and), B and C are marked in_negated_list."""
    out: list[str] = []
    for n, sentence in enumerate(re.split(r"[.;\n|]+", text)):
        parts = [Clause(p.strip()) for p in sentence.split(",") if p.strip()]
        for i, p in enumerate(parts):
            p.sentence, p.position = n, i
        last = WORD.findall(parts[-1]) if parts else []
        joined = bool(last) and (last[0] in LIST_JOINS | {"and"}
                                 or any(w in LIST_JOINS for w in last))
        if len(parts) > 1 and joined and _opens_negated_list(parts[0]) \
                and all(_list_item(p) for p in parts[1:]):
            for p in parts[1:]:
                p.in_negated_list = True
        out += parts
    return out


def kept_clauses(text: str, test: dict, negation: bool = True) -> tuple[list[str], bool]:
    """The clauses left after the terms_none veto, and whether there were any clauses at all."""
    every = clauses(text)
    return [c for c in every if not hits(c, test.get("terms_none", ()), negation)], bool(every)


def _bare(clause: str, terms) -> bool:
    """The clause holds nothing but a term of the list (and filler or side words): "suspected" in
    "malignancy, suspected", "perineum" in "decreased sensation, perineum"."""
    words = WORD.findall(clause)
    for term in terms:
        if _pattern(term).search(clause):
            for word in WORD.findall(term):
                while word in words:
                    words.remove(word)
    return bool(WORD.findall(clause)) and all(w in BARE_FILLER for w in words)


def together(kept: list[str], terms_any, terms_also, negation: bool) -> bool:
    """Section 3.4 terms_together: a terms_any and a terms_also_any word in one clause, or one of them
    alone in the comma item next to the other in the same sentence ("malignancy, suspected").
    A neighbour that says more ("numbness of L foot" after "pain into buttocks") does not pair."""
    if any(hits(c, terms_any, negation) and hits(c, terms_also, negation) for c in kept):
        return True
    for c, d in itertools.pairwise(kept):
        if (getattr(c, "sentence", None), getattr(c, "position", -2) + 1) != \
                (getattr(d, "sentence", None), getattr(d, "position", -1)):
            continue  # not neighbours in one sentence (a vetoed clause or a full stop between)
        for x, y in ((c, d), (d, c)):
            if hits(x, terms_any, negation) and hits(y, terms_also, negation) \
                    and (_bare(x, terms_any) or _bare(y, terms_also)):
                return True
    return False


def passes_terms(text: str, test: dict, negation: bool = True) -> bool:
    """Drop every clause with a terms_none word; then a terms_any word (and a terms_also_any word,
    when given) must appear in what is left, not negated. A fact whose every clause is vetoed fails;
    a fact with no words passes a test that names none (a structured order has no text)."""
    kept, had_any = kept_clauses(text, test, negation)
    if had_any and not kept:
        return False
    if test.get("terms_together") and "terms_any" in test and "terms_also_any" in test:
        return together(kept, test["terms_any"], test["terms_also_any"], negation)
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
    for short, written in SHORTHAND:
        text = text.replace(short, written)
    return DOTTED.sub(r"\1\2", text)


def _present(value) -> bool:
    """present: false (or a string saying so) is a denial; anything else, unstated included, is not."""
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "no", "n", "0", "absent", "denied")
    return value is not False


def _denial_passes(text: str, match: dict) -> bool:
    """Section 3.4: a denial (present: false) also lands in the type when one of its
    denial_terms_any occurs ("sensation intact" for sensory loss), read without negation and
    without the terms_none words the denial list itself names ("DTRs symmetric")."""
    words = match.get("denial_terms_any")
    if not words:
        return False
    also = match.get("denial_terms_also_any", [])
    veto = [t for t in match.get("terms_none", ()) if t not in words and t not in also]
    test = {"terms_any": words, "terms_none": veto, "terms_together": True,
            **({"terms_also_any": also} if also else {})}
    return passes_terms(text, test, False)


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
    source = fact.get("source") if isinstance(fact.get("source"), dict) else {}
    if (source.get("kind") or "note") not in match.get("sources", ("note", "resource")):
        return None
    defaults = policy["evaluation"]["fact_defaults"]
    value = {k: (None if isinstance(v, str) and not v.strip() else v)
             for k, v in fact["value"].items()}
    value["present"] = _present(value.get("present"))
    if value["present"] not in match.get("present", defaults["present"]):
        return None
    if value.get("subject") not in defaults["subject"]:
        return None
    if value.get("temporality") not in match.get("temporality", defaults["temporality"]):
        return None
    # A denial was read by the extractor; negation scope applies to everything else.
    negation = value["present"]
    text = fact_text(fact, match.get("fields", policy["evaluation"]["term_fields"]))
    terms = {k: match[k] for k in ("terms_any", "terms_also_any", "terms_none", "terms_together")
             if k in match}
    applies = fact["type"] in match.get("terms_apply_to", match["fact_types"])
    if not negation and any(w in text for w in PARTIAL_DENIAL):
        return None  # "reflexes otherwise symmetric" sits beside a finding; it does not deny it
    if applies and not passes_terms(text, terms, negation) and not (
            not negation and _denial_passes(text, match)):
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
