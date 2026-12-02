"""De-identification gateway: no patient identifier reaches an LLM.

    from agent.deid.gateway import Deidentifier, with_deid

    deid = Deidentifier.from_chart(patient_resource, coverage=coverage_resources)
    client = with_deid(LLMClient.for_step("extractor"), deid)   # every call now goes through it

What it removes, before a prompt leaves (docs/compliance.md: "de-ID before LLM"):
- the patient's own identifiers, read from the chart: every name and name part, the birth date
  (in the date formats notes use), identifier values (MRN, SSN, driver's license, passport...),
  phone numbers, email addresses, street address, city and ZIP, the coverage member id;
- anything shaped like an SSN, phone number or email address, and "MRN <value>";
- ages over 89, which become a placeholder (HIPAA groups them as 90+).

Each distinct value becomes a placeholder such as `[PATIENT_NAME_1]` or `[DOB_1]`, the same one
every time it appears. The LLM's reply comes back through `reidentify`, which puts the original
text back, so a quote the model copies ("[PATIENT_NAME_1] reports...") is restored exactly and the
extractor's span check still passes against the real note.

Kept on purpose (decided per docs/decisions if the team agrees otherwise): clinical dates (visit,
onset, imaging dates; the policy's windows and the verifier's date checks need them, so this is
closer to a limited data set than to HIPAA Safe Harbor), clinicians' names and credentials (not
the patient's identifiers; the orderer gate needs them), and ages up to 89.

Nothing here logs or returns an original value except `reidentify`; `summary()` gives counts per
kind only.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from agent.llm.client import LLMClient, Provider, Response

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]

# shapes that are identifiers in any chart
PATTERNS = (
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?!\d)")),
    ("MRN", re.compile(r"\b(?:MRN|medical record (?:number|no\.?)|Med\.? Rec\.? #?)\s*[:#]?\s*"
                       r"(?=[A-Za-z-]*\d)[A-Za-z0-9-]{4,}\b", re.IGNORECASE)),
    ("AGE_90_PLUS", re.compile(r"\b(?:9\d|1[01]\d)\s*(?:-?\s*(?:yo|y/o|y\.o\.?)|[- ]?years?[- ]old|"
                               r"[- ]?yrs?[- ]old|\s*years?\s+of\s+age|\s*yrs?\s+of\s+age)(?!\w)|"
                               r"\bage[d:]?\s+(?:9\d|1[01]\d)\b", re.IGNORECASE)),
    # "92F with ...", "92 M presents ...": the sex letter alone could be Fahrenheit ("T 98 F,"),
    # so it counts only when a word about the patient follows
    ("AGE_90_PLUS", re.compile(r"(?<![\d.])\b(?:9\d|1[01]\d)\s?[MF]\b(?=\s+(?:with|w/|"
                               r"presents?|presenting|pt|patient|who|here|c/o|complains?|"
                               r"reports?|s/p|h/o|hx)\b)", re.IGNORECASE)),
)
_PLACEHOLDER = re.compile(r"\[[A-Z0-9_+]+_\d+\]")
# names that are also ordinary words, months or days: never matched without their digits
COMMON_WORDS = {m.lower() for m in MONTHS} | {m[:3].lower() for m in MONTHS} | {
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "white", "black", "brown", "green", "gray", "grey", "young", "long", "little", "short", "rich",
    "rose", "joy", "hope", "faith", "grace", "will", "mark", "bill", "sue", "pat", "art", "dawn",
    "iris", "ivy", "sky", "star", "love", "king", "hill", "wood", "field", "cook", "baker",
    "hunter", "mason", "carter", "page", "case", "chase", "lane", "ray", "dale", "glen", "frank",
    "earnest", "clay", "drew", "lee", "may", "summer", "winter", "autumn", "spring", "reading",
    "bath", "march", "back", "walker", "street", "park", "rest", "early", "west", "north", "south",
    "east", "sharp", "strong", "small", "power", "good", "best", "bell", "price", "cash", "hart"}


@dataclass
class Identifiers:
    """The patient's own identifier values, from the chart (never logged)."""
    names: set[str] = field(default_factory=set)
    birth_date: date | None = None
    ids: set[str] = field(default_factory=set)
    phones: set[str] = field(default_factory=set)
    emails: set[str] = field(default_factory=set)
    address: set[str] = field(default_factory=set)
    families: set[str] = field(default_factory=set)   # family names, for "Mr./Mrs. <family>"


def _date_forms(d: date) -> set[str]:
    """How a date is written in notes: 1980-10-12, 10/12/1980, 10/12/80, 10-12-1980, 10-12-80,
    10.12.80, October 12, 1980, October 12th, 1980, Oct 12, 1980, 12 Oct 1980, 12th October 1980."""
    m, day, y = d.month, d.day, d.year
    out = {d.isoformat(), f"{m}/{day}/{y}", f"{m:02d}/{day:02d}/{y}", f"{m}/{day}/{y % 100:02d}",
           f"{m:02d}/{day:02d}/{y % 100:02d}", f"{m:02d}-{day:02d}-{y}", f"{m}-{day}-{y}",
           f"{m:02d}.{day:02d}.{y}", f"{m}.{day}.{y}", f"{y}/{m:02d}/{day:02d}",
           f"{y}{m:02d}{day:02d}", f"{m}-{day}-{y % 100:02d}", f"{m:02d}-{day:02d}-{y % 100:02d}",
           f"{m}.{day}.{y % 100:02d}", f"{m:02d}.{day:02d}.{y % 100:02d}"}
    th = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    for name in (MONTHS[m - 1], MONTHS[m - 1][:3]):
        out |= {f"{name} {day}, {y}", f"{name} {day} {y}", f"{day} {name} {y}",
                f"{name}. {day}, {y}", f"{day}-{name}-{y}", f"{day:02d}-{name}-{y}",
                f"{day}-{name}-{y % 100:02d}", f"{day:02d}-{name}-{y % 100:02d}",
                f"{name} {day}{th}, {y}", f"{name} {day}{th} {y}", f"{name}. {day}{th}, {y}",
                f"{day}{th} {name} {y}", f"{day}{th} of {name} {y}", f"{day}{th} of {name}, {y}"}
    return out


def identifiers_from_chart(patient: dict, coverage: list[dict] | None = None) -> Identifiers:
    ids = Identifiers()
    for n in patient.get("name") or []:
        parts = [*n.get("given", []), n.get("family", "")]
        parts = [p for p in parts if p]
        ids.names |= set(parts)
        if n.get("text"):
            ids.names.add(n["text"])
        if len(parts) > 1:
            ids.names.add(" ".join(parts))
        # Synthea writes names with digits ("Alan10"); a note may drop them ("Alan")
        bare = [re.sub(r"(?<=[A-Za-z]{3})\d+$", "", p) for p in parts]
        ids.names |= set(bare) - set(parts)
        given, family = n.get("given") or [], n.get("family") or ""
        for g, f in ((given, family), ([re.sub(r"(?<=[A-Za-z]{3})\d+$", "", x) for x in given],
                                       re.sub(r"(?<=[A-Za-z]{3})\d+$", "", family))):
            if g and f:
                ids.names |= {" ".join([*g, f]), f"{g[0]} {f}", f"{f}, {' '.join(g)}",
                              f"{f}, {g[0]}"}
            if f:
                ids.families.add(f)
    try:
        ids.birth_date = date.fromisoformat((patient.get("birthDate") or "")[:10])
    except ValueError:
        pass
    for i in patient.get("identifier") or []:
        if i.get("value") and len(str(i["value"])) >= 4:
            ids.ids.add(str(i["value"]))
    for t in patient.get("telecom") or []:
        v = t.get("value")
        if v:
            (ids.emails if t.get("system") == "email" or "@" in v else ids.phones).add(v)
    for a in patient.get("address") or []:
        ids.address |= {x for x in [*a.get("line", []), a.get("city"), a.get("postalCode")] if x}
    for c in coverage or []:
        for key in ("subscriberId",):
            if c.get(key):
                ids.ids.add(str(c[key]))
        for i in c.get("identifier") or []:
            if i.get("value") and len(str(i["value"])) >= 4:
                ids.ids.add(str(i["value"]))
    return ids


class Deidentifier:
    """Replaces identifiers with placeholders and puts them back. One per patient (per case)."""

    def __init__(self, identifiers: Identifiers | None = None):
        self.identifiers = identifiers or Identifiers()
        self._to_placeholder: dict[str, str] = {}   # original text -> placeholder
        self._to_original: dict[str, str] = {}      # placeholder -> original text
        self._counts: Counter = Counter()
        self._rules = self._build()

    @classmethod
    def from_chart(cls, patient: dict, coverage: list[dict] | None = None) -> Deidentifier:
        return cls(identifiers_from_chart(patient, coverage))

    def _build(self) -> list[tuple[str, re.Pattern]]:
        ids, rules = self.identifiers, []

        def literal(label: str, values, words: bool = True, case: bool = False):
            vals = sorted({v for v in values if v and len(v) >= 2}, key=len, reverse=True)
            if not vals:
                return
            body = "|".join(re.escape(v) for v in vals)
            rx = rf"(?<![\w]){body}(?![\w])" if words else body
            rules.append((label, re.compile(rx, 0 if case else re.IGNORECASE)))

        if ids.birth_date:
            literal("DOB", _date_forms(ids.birth_date), words=False)
        literal("ID", ids.ids, words=False, case=True)
        literal("EMAIL", ids.emails, words=False)
        literal("PHONE", ids.phones, words=False)
        # street lines and ZIP carry digits and match in any case; so does a city, unless it is
        # an ordinary word ("Reading"), which matches only capitalized, so "BP reading" survives
        literal("ADDRESS", {a for a in ids.address if re.search(r"\d", a)})
        literal("ADDRESS", {a for a in ids.address if not re.search(r"\d", a)
                            and a.lower() not in COMMON_WORDS})
        literal("ADDRESS", {a for a in ids.address if not re.search(r"\d", a)
                            and a.lower() in COMMON_WORDS}, case=True)
        # a name with its Synthea digits ("ALAN10", "alan10") or a full name is unambiguous and
        # matches in any case; a digitless form ("Alan") matches only as written, and never when
        # it is an ordinary word or a month, so "May 12" and "white blood cell" stay clinical text
        literal("PATIENT_NAME", {n for n in ids.names if re.search(r"\d|\s", n)})
        # ... as written or in capitals ("ALAN"), not in lower case ("max", "gene" are words)
        single = {n for n in ids.names if not re.search(r"\d|\s", n)
                  and n.lower() not in COMMON_WORDS}
        literal("PATIENT_NAME", single | {n.upper() for n in single}, case=True)
        # a title makes even an ordinary-word family name a name ("Mr. Walker"); not "Dr.", which
        # names a clinician
        if ids.families:
            body = "|".join(re.escape(f) for f in sorted(ids.families, key=len, reverse=True))
            rules.insert(0, ("PATIENT_NAME", re.compile(
                rf"\b(?:Mr|Mrs|Ms|Miss|Mx)\.?\s+(?:{body})(?![\w])", re.IGNORECASE)))
        rules += list(PATTERNS)
        return rules

    def _placeholder(self, label: str, original: str) -> str:
        if original not in self._to_placeholder:
            n = sum(1 for p in self._to_original if p.startswith(f"[{label}_")) + 1
            ph = f"[{label}_{n}]"
            self._to_placeholder[original] = ph
            self._to_original[ph] = original
        self._counts[label] += 1
        return self._to_placeholder[original]

    def deidentify(self, text: str) -> str:
        for label, rx in self._rules:
            text = rx.sub(lambda m, lb=label: self._placeholder(lb, m.group(0)), text)
        return text

    def reidentify(self, text: str) -> str:
        return _PLACEHOLDER.sub(lambda m: self._to_original.get(m.group(0), m.group(0)), text)

    def reidentify_json(self, value):
        """Every string in a parsed JSON value, with its placeholders put back."""
        if isinstance(value, str):
            return self.reidentify(value)
        if isinstance(value, list):
            return [self.reidentify_json(v) for v in value]
        if isinstance(value, dict):
            return {k: self.reidentify_json(v) for k, v in value.items()}
        return value

    def summary(self) -> dict[str, int]:
        """How many replacements of each kind were made (counts only, never values)."""
        return dict(sorted(self._counts.items()))


class DeidProvider(Provider):
    """Wraps a provider: prompts are de-identified on the way out, replies re-identified on the
    way back. The inner provider (and the API behind it) only ever sees placeholders."""

    def __init__(self, inner: Provider, deid: Deidentifier):
        self.inner, self.deid = inner, deid
        self.name = inner.name

    def __repr__(self) -> str:
        return f"DeidProvider({self.inner!r})"

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        resp = self.inner.complete(model, self.deid.deidentify(system),
                                   self.deid.deidentify(prompt), schema,
                                   temperature=temperature, max_tokens=max_tokens)
        try:
            text = json.dumps(self.deid.reidentify_json(json.loads(resp.text)))
        except json.JSONDecodeError:
            text = self.deid.reidentify(resp.text)
        return Response(text, resp.input_tokens, resp.output_tokens, resp.thinking_tokens,
                        resp.model_version)


def with_deid(client: LLMClient, deid: Deidentifier) -> LLMClient:
    """The same client, with every call going through the gateway for this patient. Called again
    with another patient's Deidentifier (a client reused across cases), it switches to that one:
    the earlier patient's identifiers must never be the only ones removed."""
    if isinstance(client.provider, DeidProvider):
        client.provider.deid = deid
    else:
        client.provider = DeidProvider(client.provider, deid)
    return client
