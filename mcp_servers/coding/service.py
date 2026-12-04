"""Coding service: the code dictionary behind the Coding MCP tools (server.py). The contract is
mcp_servers/coding/README.md.

Retrieval proposes, the code table validates: a code is reported as found only if it is in the
ICD-10-CM table or a policy's CPT services, and suggest_icd10 returns only billable table codes.
**It never decides medical necessity**: a bad code is a flag on the request ("fix this code before
sending"), never an approve / deny. The retired M54.5 (a non-billable header since 2021-10-01) is
the case that matters: it is found, with status "header", billable false, and billable replacements.

Pure logic: the lookups (mcp_servers/coding/lookups.py) come in as arguments, so tests need no
database. A refusal is a normal result, never an exception, and every result names its source.
"""

from __future__ import annotations

import re

from mcp_servers.coding.lookups import (
    CPT_SYSTEM,
    ICD10_SYSTEM,
    CptSubset,
    Icd10Lookup,
    PairLists,
    dotted,
    undotted,
    words,
)

ICD10_SHAPE = re.compile(r"^[A-Z][0-9][0-9A-Z]([0-9A-Z]{1,4})?$")  # undotted
CPT_SHAPE = re.compile(r"^[0-9]{4}[0-9A-Z]$")
CPT_MODIFIED = re.compile(r"^([0-9]{4}[0-9A-Z])-([0-9A-Z]{2})$")  # e.g. 72148-26
DEFAULT_LIMIT, MAX_LIMIT = 10, 50

# Contrast phrasing. "with and without" is read first; a request that states with and without
# separately (an MRI with contrast and a prior non-contrast study) is ambiguous, not either one.
WITH, WITHOUT = r"(?:with|w/|w)", r"(?:without|w/o|wo)"
AGENT = r"(?:iv\s+)?(?:contrast|gad\w*)"  # contrast, IV contrast, gad, gadolinium
JOIN = r"\s*(?:and|&|/|\+|then|followed by)\s*"
NOT_ALLERGY = r"(?!\s*(?:allerg|reaction|sensitiv))"  # "no contrast allergy" says nothing of the study
CONTRAST = [
    ("with and without contrast", re.compile(
        rf"\b(?:{WITH}{JOIN}{WITHOUT}|{WITHOUT}{JOIN}{WITH})\b|\b{WITH}\s*or\s*{WITHOUT}\s+{AGENT}"
        r"|followed by (?:iv\s+)?contrast|\bpre\s*(?:and|&|/)\s*post\b")),
    ("without contrast", re.compile(
        rf"\b{WITHOUT}\s*{AGENT}|\bnon-?contrast|\bno\s+{AGENT}\b{NOT_ALLERGY}"
        r"|\bplain\s+(?:mri|mr|scan|study)\b")),
    ("with contrast", re.compile(
        rf"\b(?:with|w/)\s*{AGENT}\b{NOT_ALLERGY}|\b(?:contrast|gad\w*)[- ]enhanced|\bpost-?contrast")),
]
BOTH = CONTRAST[0][0]
MRI_WORDS = {"mri", "magnetic", "resonance", "imaging"}

# A service is proposed only for a request that names its region and modality (a knee MRI never
# gets a lumbar code). Keyed by a word in the service's display; each term is a regular expression
# matched as whole words, after - and / become spaces. "Low back" counts only right after the
# modality ("MRI low back", "MRI for low back pain"), never as history elsewhere in the text.
REQUIRED_WORDING = {  # display word -> (what the request must name, the terms that name it)
    "lumbar": ("the lumbar spine", (
        r"lumbar", r"lumbosacral", r"l ?s? ?spine", r"l ?s",
        r"(?:mri|mr) (?:(?:of|for) )?(?:the )?low(?:er)? back")),
    "magnetic resonance": ("an MRI", (r"mri", r"magnetic resonance", r"mr(?!\.)")),  # not "Mr."
}


def contrast_kinds(text: str) -> list[str]:
    t = text.lower()
    return [kind for kind, rx in CONTRAST if rx.search(t)]


def contrast_kind(text: str) -> str | None:
    """The contrast a text states, or None when it states none or states it two ways."""
    kinds = contrast_kinds(text)
    if BOTH in kinds:
        return BOTH
    return kinds[0] if len(kinds) == 1 else None


def _states(text: str, key: str) -> bool:
    t = " ".join(re.sub(r"[-/]", " ", text.lower()).split())
    return any(re.search(rf"\b(?:{term})\b", t) for term in REQUIRED_WORDING[key][1])


def _limit(value, default: int = DEFAULT_LIMIT) -> int:
    try:
        return max(1, min(int(value), MAX_LIMIT))
    except (TypeError, ValueError):
        return default


class CodingService:
    def __init__(self, icd10: Icd10Lookup, cpt: CptSubset, pairs: PairLists):
        self.icd10 = icd10
        self.cpt = cpt
        self.pairs = pairs

    # --- provenance -----------------------------------------------------------------------------

    def _icd10_source(self) -> dict:
        return {"source_system": f"icd10cm_codes {self.icd10.release}",
                "last_updated": self.icd10.release}

    def _cpt_source(self) -> dict:
        return {"source_system": self.cpt.source_system, "last_updated": self.cpt.last_updated}

    # --- lookups --------------------------------------------------------------------------------

    def icd10_details(self, raw) -> dict:
        if not isinstance(raw, str):
            return {"found": False, "input": raw, "system": ICD10_SYSTEM,
                    "message": "the code must be a string", **self._icd10_source()}
        code = undotted(raw)
        if not ICD10_SHAPE.match(code):  # never dot a CPT or SNOMED code into a fake ICD-10 shape
            text = raw.strip().upper()
            return {"found": False, "input": raw, "system": ICD10_SYSTEM, "code": text,
                    "message": f"{text} is not an ICD-10-CM code (a letter, a digit and a character, "
                               "then up to four more, e.g. M54.50)", **self._icd10_source()}
        base = {"input": raw, "system": ICD10_SYSTEM, "code": dotted(code), **self._icd10_source()}
        row = self.icd10.get(code)
        if row is None:
            return {"found": False, **base,
                    "message": f"{dotted(code)} is not in icd10cm_codes ({self.icd10.release})"}
        out = {"found": True, **base, "display": row["long_desc"], "billable": row["billable"],
               "status": "billable" if row["billable"] else "header"}
        if not row["billable"]:
            out["suggestions"] = [{"code": r["code_dotted"], "display": r["long_desc"]}
                                  for r in self.icd10.children(code)]
        return out

    def cpt_details(self, raw) -> dict:
        if not isinstance(raw, str):
            return {"found": False, "input": raw, "system": CPT_SYSTEM,
                    "message": "the code must be a string", **self._cpt_source()}
        code = raw.strip().upper()
        base = {"input": raw, "system": CPT_SYSTEM, "code": code, **self._cpt_source()}
        if not CPT_SHAPE.match(code):
            modified = CPT_MODIFIED.match(code)
            message = (f"{code} carries the modifier -{modified[2]}; look up the code alone "
                       f"({modified[1]})" if modified else
                       f"{code} is not a CPT code (five characters, e.g. 72148)")
            return {"found": False, **base, "message": message}
        entry = self.cpt.services.get(code)
        if entry is None:
            return {"found": False, **base,
                    "message": f"{code} is not a service of any policy (only codes a policy names "
                               "are listed; CPT is AMA-licensed)"}
        return {"found": True, **base, "display": entry["display"], "billable": True,
                "policies": entry["policies"]}

    # --- tools ----------------------------------------------------------------------------------

    def get_code_details(self, code) -> dict:
        """ICD-10-CM or CPT by shape: five characters starting with four digits is CPT (with or
        without a modifier, which is reported, not looked up)."""
        text = code.strip().upper() if isinstance(code, str) else ""
        if CPT_SHAPE.match(text) or CPT_MODIFIED.match(text):
            return self.cpt_details(code)
        return self.icd10_details(code)

    def validate_code_pair(self, icd10, cpt) -> dict:
        dx, px = self.icd10_details(icd10), self.cpt_details(cpt)
        problems = []
        if not dx["found"]:
            problems.append({"code": dx.get("code", icd10), "kind": "unknown_code", "message": dx["message"]})
        elif not dx["billable"]:
            hint = f" Use a billable code, e.g. {dx['suggestions'][0]['code']}." if dx["suggestions"] else ""
            problems.append({"code": dx["code"], "kind": "not_billable",
                             "message": f"{dx['code']} is a header, not a billable code; a payer rejects "
                                        f"it.{hint}"})
        if not px["found"]:
            kind = "cpt_not_covered" if isinstance(cpt, str) and CPT_SHAPE.match(cpt.strip().upper()) \
                else "unknown_code"
            problems.append({"code": px.get("code", cpt), "kind": kind, "message": px["message"]})
        if not problems and dx["code"] not in self.pairs.supported.get(px["code"], set()):
            problems.append({"code": dx["code"], "kind": "pair_not_supported",
                             "message": f"{dx['code']} is not on the reviewed diagnosis list for "
                                        f"{px['code']}"})
        return {"valid": not problems, "problems": problems, "diagnosis": dx, "procedure": px,
                "pair_lists": self.pairs.lists,
                "source_system": f"{dx['source_system']}; {px['source_system']}",
                "last_updated": f"{dx['last_updated']}; {px['last_updated']}"}

    def suggest_cpt_hcpcs(self, text, limit: int = DEFAULT_LIMIT) -> dict:
        """Rank the policy CPT subset for a procedure description: only services whose region and
        modality the text names, the stated contrast first, then how many of the service's words
        the text uses. HCPCS has no table yet."""
        notes = ["candidates come from the policies' CPT services only; HCPCS is not covered yet"]
        if not isinstance(text, str) or not text.strip():
            return {"query": text, "candidates": [], "notes": notes,
                    "problems": ["text must be a non-empty phrase"], **self._cpt_source()}
        fitting, unstated = {}, set()
        for code, s in self.cpt.services.items():
            missing = {k for k in REQUIRED_WORDING if k in s["display"].lower() and not _states(text, k)}
            unstated |= missing
            if not missing:
                fitting[code] = s
        if not fitting:
            named = " or ".join(sorted(REQUIRED_WORDING[k][0] for k in unstated))
            problem = f"no policy service fits: the request does not name {named}"
            return {"query": text, "candidates": [], "notes": notes, "problems": [problem],
                    **self._cpt_source()}
        query = set(words(text))
        if "mri" in query:
            query |= MRI_WORDS
        wanted = contrast_kind(text)
        if wanted is None:
            notes.append("contrast stated more than one way: ranked by wording only"
                         if contrast_kinds(text) else "no contrast stated: ranked by wording only")
        scored = []
        for code, s in fitting.items():
            kind = contrast_kind(s["display"])
            overlap = len(query & set(words(s["display"]))) / max(len(query), 1)
            match = wanted is not None and kind == wanted
            why = (f"{kind} matches the request" if match else
                   f"the request asks for {wanted}; this is {kind}" if wanted else f"{kind or 'service'}")
            scored.append((round((0.6 if match else 0.0) + 0.4 * overlap, 4), code, s, why))
        scored.sort(key=lambda x: (-x[0], x[1]))
        candidates = [{"code": code, "system": s["system"], "display": s["display"], "score": score,
                       "why": why} for score, code, s, why in scored[:_limit(limit)]]
        return {"query": text, "candidates": candidates, "notes": notes, **self._cpt_source()}

    def suggest_icd10(self, text, limit: int = DEFAULT_LIMIT) -> dict:
        """Billable ICD-10-CM codes for a phrase (keyword search; any word may match). Each candidate
        is re-read from the table, so a code that is not there is never returned."""
        if not isinstance(text, str) or not text.strip():
            return {"query": text, "candidates": [], "problems": ["text must be a non-empty phrase"],
                    **self._icd10_source()}
        n = _limit(limit)
        candidates = []
        for row, score in self.icd10.search(text, limit=n * 2):
            checked = self.icd10.get(row["code"])
            if checked and checked["billable"]:
                candidates.append({"code": checked["code_dotted"], "system": ICD10_SYSTEM,
                                   "display": checked["long_desc"], "score": score})
            if len(candidates) == n:
                break
        return {"query": text, "candidates": candidates, "method": "keyword", **self._icd10_source()}
