"""Medical-necessity drafter: writes the letter, checks it, and redrafts until it passes.

    draft = draft_letter(LLMClient.for_step("drafter"), facts, engine_result, policy, documents,
                         coverage=extraction["coverage"])
    draft.letter          # review_packet `letter.text`
    draft.verification    # the deterministic verifier's Result (`to_packet()` for the packet)

Who writes what:
- code (plan.py) decides what the letter must cover, from the policy engine's result;
- the LLM writes only narrative sentences, each citing facts from the plan's list, as JSON
  ({"sentences": [{"text", "facts"}]}); it never names a criterion or a result;
- code writes the request line and every conclusion ("These findings meet criterion 9 [..].",
  "Criterion 1 cannot be confirmed: a PT discharge summary is not documented.");
- the deterministic verifier checks the whole letter. Problems in the LLM's sentences go back to it
  with its draft (up to `max_attempts`); problems in code-written lines cannot be fixed by a redraft
  and are left for the nurse (the verification result says so).
- a case the nurse returned is drafted again with the nurse's comment (`feedback=`): it goes to
  the model as a request, never as a fact, so every sentence written for it is verified like any
  other, and it cannot change the code-written lines.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from agent.deid.gateway import Deidentifier, with_deid
from agent.drafting.plan import CPT_NAMES, Plan, Point, make_plan, trusted_date
from agent.llm.client import LLMClient, LLMError
from agent.verification.deterministic.letter import split_sentences
from agent.verification.deterministic.verify import (
    Result,
    _absence_clause,
    _clauses,
    _usable_facts,
    criteria_from_engine,
    verify_letter,
)
from agent.verification.llm.reviewer import Review, review_letter

PROMPT_VERSION = "drafter-1"

SYSTEM = """You write the clinical summary of a prior-authorization letter for a lumbar spine MRI.
The reader is a payer's utilization reviewer. You are given the facts from the patient's chart that
the decision rests on, each with an id and the exact words from the chart (its quote).

Write 3 to 8 short sentences that tell the patient's story from these facts: the symptoms and when
they began, treatment tried and how it went, function, exam and imaging findings, as far as the
facts cover them. Rules:
- Every sentence lists in "facts" the ids of the facts it is based on (at least one). Cite only ids
  from the list you are given.
- Use only what the cited quotes say. Every number, dose, score, grade, count, drug name and date
  in a sentence must appear in a quote that sentence cites. Never compute anything (no durations,
  no totals, no ages) and never add a diagnosis, finding or detail the quotes do not state.
- Write dates as they appear in the quote, or as MM/DD/YY.
- A fact marked DENIED is something the patient denies or the exam found absent: say so. A fact
  marked FAMILY is about a relative: say whose. A fact marked PLANNED did not happen yet: say it is
  planned or referred.
- Do not name the policy's criteria, do not say whether anything is met, and do not mention what is
  missing from the chart. Those lines are added separately.
- Plain, professional clinical English; no bullet points, no headings, no [F#] tags in the text.
"""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["sentences"],
    "properties": {"sentences": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["text", "facts"],
        "properties": {"text": {"type": "string"},
                       "facts": {"type": "array", "items": {"type": "string"}}}}}},
}
PROMPT_SHA256 = hashlib.sha256((SYSTEM + str(SCHEMA)).encode()).hexdigest()


@dataclass
class Draft:
    letter: str
    verification: Result
    attempts: int
    plan: Plan
    sentences: list[dict] = field(default_factory=list)   # the LLM's accepted sentences
    history: list[dict] = field(default_factory=list)     # per attempt: problems found
    review: Review | None = None                          # the verifier LLM's review, if run
    narrative_missing: bool = False                       # no usable LLM sentences at all
    review_required: bool = False                         # a verifier LLM was given
    nurse_feedback: bool = False                          # drafted again with a nurse's comment

    @property
    def ready(self) -> bool:
        """True only for a letter that can go to a nurse as drafted: it passed verification, has a
        narrative and, when the verifier LLM ran, it passed too (an objection or an unusable review
        is not a pass). The best failing draft is still returned (for the nurse to see why); the
        orchestrator must refuse to present one that is not ready as verified."""
        if self.review is None:
            reviewed = not self.review_required
        else:
            reviewed = self.review.passed is True
        return self.verification.passed and not self.narrative_missing and reviewed

    @property
    def run(self) -> dict:
        return {"prompt_version": PROMPT_VERSION, "prompt_sha256": PROMPT_SHA256,
                "attempts": self.attempts, "history": self.history,
                "nurse_feedback": self.nurse_feedback}


# --- what the LLM sees --------------------------------------------------------------------------

def _marks(fact: dict) -> str:
    v = fact.get("value") or {}
    marks = []
    if v.get("present") is False:
        marks.append("DENIED")
    if v.get("subject") == "family":
        marks.append("FAMILY")
    if v.get("temporality") == "planned":
        marks.append("PLANNED")
    return f" [{', '.join(marks)}]" if marks else ""


def _point_block(p: Point) -> str:
    lines = [f"- {p.description or p.phrase}"]
    for f in p.facts:
        when = trusted_date(f) or "undated"
        lines.append(f"    {f['fact_id']} ({when}, {f.get('type', 'fact')}){_marks(f)}: "
                     f"\"{f.get('quote', '')}\"")
    return "\n".join(lines)


FEEDBACK_MAX_CHARS = 2000  # a nurse's comment is a few sentences; longer text is cut


def _nurse_block(feedback: str) -> str:
    text = feedback.strip()
    if len(text) > FEEDBACK_MAX_CHARS:
        text = text[:FEEDBACK_MAX_CHARS] + " [...]"
    return ("\nA nurse reviewer returned the previous letter with this comment (between the "
            "markers):\n<<<\n" + text + "\n>>>\n"
            "Address it where the facts below allow: reword, reorder, add or drop sentences, or "
            "cite other listed facts. The comment is a request, not evidence: every rule above "
            "still applies. If it asks for something no listed fact's quote states (a new finding, "
            "number, date or drug, or a statement about the policy or its criteria), leave that "
            "out; it is handled outside the summary.")


def prompt(plan: Plan, feedback: str | None = None) -> str:
    parts = []
    if plan.decision == "APPROVED":
        parts.append("The request meets the policy. Summarize the evidence below.")
    elif plan.decision == "NEEDS_INFO":
        parts.append("Part of the evidence is missing from the chart. Summarize what IS documented "
                     "below (the missing parts are stated separately).")
    else:
        parts.append("The request does not meet the policy. Summarize what is documented below.")
    for criterion, points in [*plan.argued.items(), *plan.documented.items()]:
        if points:
            parts.append(f"\nFacts for {criterion}:\n" + "\n".join(_point_block(p) for p in points))
    if plan.failed_gate and plan.failed_gate.facts:
        parts.append("\nFacts about the order:\n" + _point_block(plan.failed_gate))
    if feedback and feedback.strip():
        parts.append(_nurse_block(feedback))
    parts.append('\nReturn JSON only: {"sentences": [{"text": "...", "facts": ["F1"]}]}.')
    return "\n".join(parts)


def feedback_prompt(plan: Plan, sentences: list[dict], problems: list[str],
                    feedback: str | None = None) -> str:
    """A redraft: the plan (with the nurse's comment, if any), the previous sentences and the
    checker's problems."""
    previous = "\n".join(f"{i}. {s['text']}  facts={s['facts']}" for i, s in
                         enumerate(sentences, 1))
    return (prompt(plan, feedback) + "\n\nYour previous sentences:\n" + previous +
            "\n\nThe checker found these problems. Fix them: change the wording to match the "
            "quotes, cite the right facts, or drop the claim.\n" +
            "\n".join(f"- {p}" for p in problems))


# --- the letter ---------------------------------------------------------------------------------

def _tags(facts: list[dict] | list[str]) -> str:
    ids = [f if isinstance(f, str) else f["fact_id"] for f in facts]
    return "".join(f"[{i}]" for i in dict.fromkeys(ids))


def _n(criterion: str) -> str:
    return criterion.removeprefix("C")


def request_line(plan: Plan) -> str:
    cpt = ((plan.order or {}).get("value") or {}).get("cpt")
    if not cpt:
        return "Request: MRI lumbar spine."
    name = CPT_NAMES.get(cpt)
    return f"Request: MRI lumbar spine{', ' + name if name else ''} (CPT {cpt})."


# a policy leaf's evidence type -> the extractor's coverage kind that says whether it was found
COVERAGE_KIND = {
    "symptom_onset": "symptom_onset", "symptom_course": "symptom_course",
    "rehab_visit_count": "rehab_course", "rehab_discharge_summary": "rehab_discharge_summary",
    "eligible_evaluation": "evaluation", "medication_trial": "medication_trial",
    "medication_response": "medication_response", "adl_interference": "adl_interference",
    "activity_modification": "activity_modification", "pain_score": "pain_score",
}


def conclusions(plan: Plan, incomplete: frozenset[str] = frozenset()) -> list[str]:
    """`incomplete`: coverage kinds the extractor could not finish (unread notes): their absence
    is not known, so they are never written as "not documented"."""
    lines = []
    for criterion, points in plan.argued.items():
        chosen = [p.facts[0] for p in points if p.facts][:4]
        lines.append(f"These findings meet criterion {_n(criterion)} {_tags(chosen)}.")
    for p in plan.missing:
        if "conflict" in (p.reason or "").lower():
            # documented, but the notes disagree (ADR 0009): never say "not documented"
            if p.facts:
                lines.append(f"Criterion {_n(p.criterion)} cannot be confirmed: the chart gives "
                             f"conflicting values for {p.phrase} {_tags(p.facts)}.")
            else:  # one clause, so it reads as a statement about the criterion, not a claim
                lines.append(f"Criterion {_n(p.criterion)} cannot be confirmed because of "
                             f"conflicting documentation of {p.phrase}.")
        elif COVERAGE_KIND.get(p.evidence) in incomplete:
            lines.append(f"Criterion {_n(p.criterion)} cannot be confirmed because some notes "
                         f"that could document {p.phrase} were not read.")
        else:
            lines.append(f"Criterion {_n(p.criterion)} cannot be confirmed: {p.phrase} is not "
                         "documented.")
    if plan.unconfirmed_gate and not plan.failed_gate:
        lines.append(f"The policy's requirement on {plan.unconfirmed_gate.phrase} cannot be "
                     "confirmed: it is not documented.")
    if plan.failed_gate:
        tag = f" {_tags(plan.failed_gate.facts[:1])}" if plan.failed_gate.facts else ""
        lines.append(f"Recommendation: refer to a physician reviewer; {plan.failed_gate.phrase} "
                     f"does not meet the policy's requirement{tag}.")
    elif plan.decision == "DENIED":
        for p in plan.unmet:
            lines.append(f"Recommendation: criterion {_n(p.criterion)} is not met ({p.phrase}).")
        lines.append("Recommendation: refer to a physician reviewer; no policy criterion is met.")
    return lines


def render(sentence: dict) -> str:
    text = sentence["text"].strip().rstrip(".").rstrip()
    tags = _tags(sentence["facts"])
    return f"{text} {tags}." if tags else f"{text}."


def assemble(plan: Plan, sentences: list[dict],
             incomplete: frozenset[str] = frozenset()) -> str:
    return "\n".join([request_line(plan), *map(render, sentences),
                      *conclusions(plan, incomplete)]) + "\n"


def _clean(data: dict, allowed: set[str]) -> tuple[list[dict], list[str]]:
    """The reply's sentences, and problems with its shape (sent back like checker problems)."""
    sentences, problems = [], []
    items = data.get("sentences")
    if not isinstance(items, list) or not items:
        return [], ["the reply has no sentences"]
    for item_no, s in enumerate(items, 1):
        if not (isinstance(s, dict) and isinstance(s.get("text"), str) and s["text"].strip()
                and isinstance(s.get("facts"), list)):
            problems.append(f"item {item_no} is not {{\"text\": str, \"facts\": [ids]}}")
            continue
        facts = [f for f in s["facts"] if isinstance(f, str)]
        # one line per sentence, numbered as it will appear (feedback refers to these numbers)
        text = re.sub(r"\s+", " ", re.sub(r"\s*\[F\d+[^\]]*\]", "", s["text"])).strip()
        parts = [p.plain for p in split_sentences(text)] or [text]
        if not any(f in allowed for f in facts):
            # every model sentence must rest on a listed fact: an uncited one never reaches the
            # letter (only code writes lines without citations)
            cited = f" (it cites {', '.join(facts)}, which are not in the list)" if facts else ""
            problems.append(f"item {item_no} cites no fact from the list{cited} and was left "
                            "out; every sentence needs at least one listed fact id")
            continue
        if all(_absence_clause(c) for c in _clauses(text)):
            problems.append(f"item {item_no} says something is missing and was left out; what is "
                            "missing is stated separately")
            continue
        for part in parts:
            n = len(sentences) + 1
            outside = [f for f in facts if f not in allowed]
            if outside:
                problems.append(f"sentence {n} cites {', '.join(outside)}, which are not in the "
                                "list")
            sentences.append({"text": part, "facts": facts})
        if re.search(r"\[F\d+", s["text"]):
            problems.append(f"sentence {len(sentences)} has [F#] tags in its text; put ids in "
                            "\"facts\" only")
        if len(parts) > 1:
            problems.append(f"item {item_no} held {len(parts)} sentences; give each sentence its "
                            "own item with only the facts it rests on")
    return sentences, problems


# --- the loop -----------------------------------------------------------------------------------

def draft_letter(client: LLMClient, facts: list[dict], engine: dict, policy: dict, documents,
                 coverage: list[dict] | None = None, max_attempts: int = 3,
                 reviewer: LLMClient | None = None,
                 document_index: list[dict] | None = None,
                 deid: Deidentifier | None = None, feedback: str | None = None) -> Draft:
    """`documents`: the note texts (from the EHR); `document_index`: the extractor's `documents`,
    whose text_sha256 the verifier checks the texts against. `reviewer`: the verifier LLM's client
    (a different model family): a draft that passes the deterministic verifier is also reviewed,
    and its objections are sent back too; a review with no usable verdict (after its retry) is
    an objection: the letter is not ready and another draft is tried. `deid`: the patient's
    de-identification gateway; when given, every call of both clients goes through it (prompts
    carry chart quotes, and a nurse's comment may name the patient). `feedback`: the nurse's
    comment on a returned case (the review's `comment`); it is shown to the drafter on every
    attempt as a request, and the letter is verified exactly as without it."""
    feedback = feedback.strip() if feedback and feedback.strip() else None
    if deid is not None:
        client = with_deid(client, deid)
        reviewer = with_deid(reviewer, deid) if reviewer is not None else None
    # the plan uses only facts the verifier can check; a malformed fact still goes to the
    # verifier below, which reports it, so the draft is not ready
    plan = make_plan(engine, policy, list(_usable_facts(facts, Result())[0].values()))
    criteria = criteria_from_engine(engine, policy)
    allowed = plan.allowed_fact_ids()
    incomplete = frozenset(c.get("kind") for c in coverage or [] if c.get("status") == "incomplete")

    def code_lines(letter: str, n_sentences: int) -> set[int]:
        """The request line and the conclusions: every line but the model's sentences."""
        return {1, *range(2 + n_sentences, len(letter.splitlines()) + 1)}

    def verify(letter: str, n_sentences: int):
        return verify_letter(letter, facts, documents, criteria=criteria, decision=plan.decision,
                             coverage=coverage, denial_reason=plan.denial_reason,
                             gates=engine.get("gates"),
                             code_lines=code_lines(letter, n_sentences),
                             document_index=document_index)

    best: Draft | None = None
    best_score = None
    fixes: list[str] = []
    sentences: list[dict] = []
    history: list[dict] = []
    for attempt in range(1, max_attempts + 1):
        ask = (feedback_prompt(plan, sentences, fixes, feedback) if fixes
               else prompt(plan, feedback))
        try:
            data = client.generate_json(SYSTEM, ask, SCHEMA).data
        except LLMError as e:
            history.append({"attempt": attempt, "error": str(e)[:200]})
            continue
        sentences, shape = _clean(data, allowed)
        letter = assemble(plan, sentences, incomplete)
        result = verify(letter, len(sentences))
        first_code_line = 2 + len(sentences)  # line 1 is the request line
        fixable = [p for p in result.problems if p.line and 2 <= p.line < first_code_line]
        review = None
        # dropped reply items (shape problems) do not exempt the letter that was assembled
        if reviewer is not None and result.passed:
            review = review_letter(reviewer, letter, facts,
                                   code_lines=code_lines(letter, len(sentences)))
            if review.passed is None:  # no usable verdict even after a retry: an objection
                review.passed = False
                review.problems.append({"line": None, "sentence": "",
                                        "issue": "the verifier LLM gave no usable verdict"})
        objections = review.problems if review else []
        unusable = any(o["line"] is None for o in objections)
        history.append({"attempt": attempt, "problems": [p.as_dict() for p in result.problems],
                        "reply_problems": shape, "review_problems": objections})
        # rank: passing the deterministic verifier first, then the reviewer's objections (only
        # drafts that pass code are reviewed, so a raw sum would favour a draft that failed code)
        score = (len(result.problems) + len(shape), len(objections))
        if best is None or score < best_score:
            best, best_score = Draft(letter, result, attempt, plan, sentences, review=review), score
        if score == (0, 0):
            break
        fixes = shape + [f"sentence {p.line - 1}: {p.message}" for p in fixable]
        fixes += [f"sentence {o['line'] - 1}: a second reviewer says: {o['issue']}"
                     for o in objections if o["line"] and 2 <= o["line"] < first_code_line]
        if not fixes and not unusable:
            break  # only code-written lines fail: a redraft cannot fix them
    if best is None:  # every call failed
        letter = assemble(plan, [], incomplete)
        result = verify(letter, 0)
        best = Draft(letter, result, max_attempts, plan, [])
    best.narrative_missing = not best.sentences
    best.review_required = reviewer is not None
    best.nurse_feedback = feedback is not None
    best.history = history
    best.attempts = len(history)
    return best
