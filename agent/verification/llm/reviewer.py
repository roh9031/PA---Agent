"""Verifier LLM: a second model, from a different family than the drafter, reads each narrative
sentence next to the exact quotes it cites and flags what code cannot see: a change of meaning.

    review = review_letter(LLMClient.for_step("verifier", temperature=0), letter, facts,
                           code_lines={1, 6, 7})   # the lines the drafter wrote in code
    review.passed       # True / False, or None if no usable reply came back (after a retry)
    review.problems     # [{"line", "sentence", "issue"}]: feedback for a redraft
    review.to_packet()  # review_packet.schema.json `verification.llm`

It runs after the deterministic verifier (agent/verification/deterministic), which checks values,
tags, spans, polarity marks, criteria and coverage. This one is for overstatement ("moderate" ->
"severe"), reversed meaning ("not improving" -> "improving"), a finding or event moved to another
time or person, and a sentence citing evidence that is about something else. Its errors are
measured by eval/redteam (`--llm`). ADR 0003: a different model family than the drafter.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from agent.llm.client import LLMClient, LLMError
from agent.verification.deterministic.letter import split_sentences
from agent.verification.deterministic.verify import Result, _usable_facts

PROMPT_VERSION = "verifier-llm-1"

SYSTEM = """You are the second reviewer of a prior-authorization letter for a lumbar spine MRI.
Each numbered sentence below is followed by the exact quotes from the patient's chart that it cites.
Decide, for every sentence, whether the cited quotes support what the sentence says.

A sentence is NOT supported when it:
- is stronger or weaker than the quotes (severe vs moderate, constant vs occasional, complete vs
  partial relief, significant vs some);
- reverses their meaning (improving vs worsening or not improving, relief vs no relief, present vs
  denied or absent);
- moves something to another time (says an event happened on a date when the quote gives a
  different date for it; a note's date is when it was written, not when everything in it happened);
- moves something to another person (a relative's condition stated as the patient's);
- states as done what the quotes only plan, refer or recommend;
- states a fact, finding or detail that none of its quotes contain, or cites quotes about
  something else.

A sentence IS supported when it says the same thing in other words, summarizes, or leaves details
out. Do not judge style, grammar, medical correctness or whether more detail would help.

Answer for every sentence number. For a supported sentence, "issue" is "". For an unsupported one,
"issue" names the problem in one short sentence, e.g. "says severe; the quote says moderate".
"""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["sentences"],
    "properties": {"sentences": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["n", "supported", "issue"],
        "properties": {"n": {"type": "integer"}, "supported": {"type": "boolean"},
                       "issue": {"type": "string"}}}}},
}
PROMPT_SHA256 = hashlib.sha256((SYSTEM + str(SCHEMA)).encode()).hexdigest()

# Only for a caller that cannot say which lines code wrote (eval/redteam's frozen letters): a
# guess from the wording. The drafter always passes `code_lines`, so a model sentence that happens
# to mention a criterion, or has no tag, is still reviewed.
_CODE_LINE = re.compile(r"^(?:request:|recommendation:)|\bcriterion\s+\d", re.IGNORECASE)


@dataclass
class Review:
    model: str
    passed: bool | None
    problems: list[dict] = field(default_factory=list)   # {"line", "sentence", "issue"}
    notes: list[str] = field(default_factory=list)

    def to_packet(self) -> dict:
        """review_packet.schema.json `verification.llm`."""
        notes = [f"line {p['line']}: {p['issue']}" if p.get("line") else p["issue"]
                 for p in self.problems] + self.notes
        return {"passed": self.passed, "model": self.model, "notes": notes}


def _marks(fact: dict) -> str:
    v = fact.get("value") or {}
    marks = [m for m, on in (("DENIED", v.get("present") is False),
                             ("FAMILY", v.get("subject") == "family"),
                             ("PLANNED", v.get("temporality") == "planned")) if on]
    return f" [{', '.join(marks)}]" if marks else ""


def _date(fact: dict) -> str:
    v = fact.get("value") or {}
    if (fact.get("source") or {}).get("kind") == "resource":
        return f"recorded {v['date']}" if v.get("date") else "undated record"
    return f"in a note written {v['date_of_note']}" if v.get("date_of_note") else "undated note"


def reviewable(letter: str, code_lines: set[int] | None = None) -> list[tuple[int, object]]:
    """(n, sentence) for the sentences a model wrote: every sentence not on a line in
    `code_lines` (tagged or not). Without `code_lines`, a guess: tagged sentences that do not look
    code-written."""
    out = []
    for s in split_sentences(letter):
        model_written = (s.line not in code_lines if code_lines is not None
                         else s.tags and not _CODE_LINE.search(s.plain))
        if model_written:
            out.append((len(out) + 1, s))
    return out


def prompt(sentences: list[tuple[int, object]], facts: dict[str, dict]) -> str:
    parts = []
    for n, s in sentences:
        lines = [f"Sentence {n}: {s.plain}"]
        if not s.tags:
            lines.append("  (cites no quote)")
        for fid in dict.fromkeys(s.tags):
            f = facts.get(fid)
            if f:
                lines.append(f"  quote {fid} ({_date(f)}){_marks(f)}: \"{f.get('quote', '')}\"")
        parts.append("\n".join(lines))
    return ("\n\n".join(parts) + '\n\nReturn JSON only: {"sentences": [{"n": 1, "supported": true, '
            '"issue": ""}, ...]}, one entry per sentence.')


def review_letter(client: LLMClient, letter: str, facts: list[dict],
                  code_lines: set[int] | None = None, tries: int = 2) -> Review:
    """`code_lines`: the letter's lines the drafter wrote in code (not reviewed). An unusable
    reply (an error, or a sentence with no verdict) is asked again, up to `tries` calls; only then
    is `passed` None."""
    by_id, _ = _usable_facts(facts, Result())  # malformed facts: the code verifier reports them
    sentences = reviewable(letter, code_lines)
    if not sentences:
        return Review(client.model, True, notes=["no narrative sentences to review"])
    review = Review(client.model, None)
    for attempt in range(1, tries + 1):
        review = _review_once(client, sentences, by_id)
        if review.passed is not None:
            break
    if attempt > 1:
        review.notes.append(f"verifier LLM asked {attempt} times")
    return review


def _review_once(client: LLMClient, sentences, by_id: dict[str, dict]) -> Review:
    try:
        data = client.generate_json(SYSTEM, prompt(sentences, by_id), SCHEMA).data
    except LLMError as e:
        return Review(client.model, None, notes=[f"verifier LLM failed: {str(e)[:200]}"])
    answers = {}
    for item in data.get("sentences") or []:
        if (isinstance(item, dict) and isinstance(item.get("n"), int)
                and isinstance(item.get("supported"), bool)):
            answers[item["n"]] = item
    review = Review(client.model, True)
    missing = [n for n, _ in sentences if n not in answers]
    if missing:
        review.passed = None
        review.notes.append(f"verifier LLM gave no verdict for sentence(s) {missing}")
    for n, s in sentences:
        a = answers.get(n)
        if a and not a["supported"]:
            review.problems.append({"line": s.line, "sentence": s.plain,
                                    "issue": str(a.get("issue") or "not supported by its quotes")})
    if review.problems:
        review.passed = False
    return review
