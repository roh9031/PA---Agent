"""Sort the extractor's facts into a policy's evidence types: the policy engine's first step.

Implements a fact match (evidence_types[].match in schemas/policy.schema.json, rules 3-4 of
docs/design/policy-semantics.md): the fact's type and source, the present / subject / temporality
defaults and overrides, the term tests, classify, and where filters (an attribute the fact does not
state passes). Terms are case-insensitive whole words or phrases; terms_none vetoes only the clause
it appears in ("Severe stenosis at L4-L5. No significant stenosis elsewhere." is still stenosis), and
terms_any / terms_also_any are tested on the clauses left. Chart and derived evidence are computed
elsewhere. No LLM: the same fact always lands in the same evidence types.
"""

from __future__ import annotations

import re
from functools import cache


@cache
def _pattern(term: str) -> re.Pattern:
    # Whole words: not preceded or followed by a letter or digit, so "symmetric" misses
    # "asymmetric" and "1+" matches "1+ and".
    return re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])")


def has_term(text: str, terms) -> bool:
    return any(_pattern(term).search(text) for term in terms)


CLAUSE_BREAK = re.compile(r"[.;,\n|]+")


def clauses(text: str) -> list[str]:
    """Clauses of a fact's words: split at sentence and clause punctuation and between fields."""
    return [c.strip() for c in CLAUSE_BREAK.split(text) if c.strip()]


def passes_terms(text: str, test: dict) -> bool:
    """Drop every clause with a terms_none word; then one terms_any word (and one terms_also_any
    word, when given) must appear in what is left. With no terms_any, some clause must be left."""
    kept = " | ".join(c for c in clauses(text) if not has_term(c, test.get("terms_none", ())))
    if not kept:
        return False
    if "terms_any" in test and not has_term(kept, test["terms_any"]):
        return False
    return "terms_also_any" not in test or has_term(kept, test["terms_also_any"])


def fact_text(fact: dict, fields) -> str:
    """The fact's words in the given fields (quote is the fact's own, the rest its value's), one
    field per clause."""
    parts = [fact.get("quote") if f == "quote" else fact["value"].get(f) for f in fields]
    return " | ".join(str(p) for p in parts if p).lower().replace("’", "'")


def _norm(value):
    return value.strip().lower() if isinstance(value, str) else value


def compare(value, test: dict) -> bool:
    """A comparison object (gt, gte, lt, lte, eq, in, not_in); every key must hold. Strings compare
    case-insensitively."""
    checks = {
        "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b,
        "lt": lambda a, b: a < b, "lte": lambda a, b: a <= b,
        "eq": lambda a, b: a == _norm(b), "in": lambda a, b: a in [_norm(x) for x in b],
        "not_in": lambda a, b: a not in [_norm(x) for x in b],
    }
    return all(checks[op](_norm(value), expected) for op, expected in test.items())


def match_fact(fact: dict, evidence_type: dict, policy: dict) -> dict | None:
    """The fact's value (with present filled in and any classify attribute set) if the fact is
    evidence of this type, else None."""
    match = evidence_type["match"]
    if fact["type"] not in match.get("fact_types", ()):
        return None
    if fact.get("source", {}).get("kind", "note") not in match.get("sources", ("note", "resource")):
        return None
    defaults = policy["evaluation"]["fact_defaults"]
    value = dict(fact["value"])
    value["present"] = value.get("present") is not False
    if value["present"] not in match.get("present", defaults["present"]):
        return None
    if value.get("subject") not in defaults["subject"]:
        return None
    if value.get("temporality") not in match.get("temporality", defaults["temporality"]):
        return None
    text = fact_text(fact, match.get("fields", policy["evaluation"]["term_fields"]))
    if not passes_terms(text, match):
        return None
    if "classify" in match:
        kept = " | ".join(c for c in clauses(text) if not has_term(c, match.get("terms_none", ())))
        found = next((c["value"] for c in match["classify"]["classes"] if passes_terms(kept, c)),
                     None)
        if found is not None:
            value[match["classify"]["attribute"]] = found
    for name, test in match.get("where", {}).items():
        if value.get(name) is not None and not compare(value[name], test):
            return None
    return value
