"""Pure rules of the nurse review step: packet shape, citation integrity and the case life cycle.

The nurse is the last check before a payer sees anything, so this module repeats the project's core
rule at that point instead of trusting upstream: **a quote counts only if it is exactly what its
source says.** `integrity()` re-checks every fact and resolves every `[F#]` tag in the letter:

- a note fact's quote must be exactly `document.text[char_start:char_end]`
  (agent/verification/deterministic/spans.verify_span);
- a resource fact (structured FHIR evidence: a lab, a vital, an order) has no character span. Its
  quote is written by code from its value, so it must be exactly what the extractor's own renderer
  gives for that value (agent/extraction/structured.render). The record itself is not in the
  packet: that check is the extractor's (docs/design/api-ui-submission.md, open point).

A letter that cites a missing or unverified fact cannot be approved, whatever the pipeline's own
verifiers reported.

**Citation tags are one fact per tag: `[F2]`, and `[F2][F3]` for two.** The drafter writes them
that way. Anything else in square brackets that names a fact (`[F2, F3]`, `[F2; F3]`, `[ F2 ]`,
`[f2]`, an unclosed `[F2`) is a malformed citation and blocks the letter: read loosely, part of
`[F1, F999]` would go unchecked.

Case status:

    received -> in_review | blocked          (packet delivered; blocked = failed integrity)
    in_review -> approved | returned | needs_info | escalated
    needs_info, escalated -> approved | returned (and each other)
    returned, blocked, needs_info -> in_review | blocked  (the agent delivers a revised packet;
                                     for needs_info, once the chart has new documents)
    approved -> payer_pended | payer_approved | payer_denied | payer_error   (submission)
    payer_pended -> payer_approved | payer_denied | payer_error              (polling)

Every delivered packet raises the case's `revision`. A review names the revision it is about, so a
decision made on a packet that has since been replaced is refused (`stale_problems`): a nurse can
never approve a letter she did not see.

DENIED from the agent is a recommendation ("criteria not met, route to a physician reviewer"), not
a determination: a nurse may still approve such a packet, but only with a written reason.
"""

from __future__ import annotations

import hashlib
import re

from agent.extraction.structured import render as render_resource_fact
from agent.verification.deterministic.spans import verify_span
from mcp_servers.submission import pas_bundle as pb

_BRACKETS = re.compile(r"\[[^\[\]]*\]")
_NAMES_A_FACT = re.compile(r"(?<![A-Za-z0-9])[Ff]\s*\d+")
_UNCLOSED = re.compile(r"\[\s*[Ff]\s*\d+")
DECISIONS = ("APPROVED", "DENIED", "NEEDS_INFO")
ACTIONS = ("approve", "return", "request_info", "escalate")
STATUS_AFTER = {"approve": "approved", "return": "returned", "request_info": "needs_info",
                "escalate": "escalated"}
REVIEWABLE = {"in_review", "needs_info", "escalated"}
ACCEPTS_PACKET = {"received", "returned", "blocked", "in_review", "needs_info"}
PAYER_STATUS = {"approved": "payer_approved", "approved_in_part": "payer_approved",
                "modified": "payer_approved", "denied": "payer_denied", "pended": "payer_pended",
                "error": "payer_error", "unknown": "payer_pended"}
SECTIONS = pb.PARTY_FIELDS | {
    "recommendation": {"decision": (str, True), "gates": (dict, True),
                       "criteria_results": (dict, True), "denial_reason": (str, False),
                       "flags": (list, False), "rationale": (list, False)},
}
PRODUCERS = ("agent", "demo_fixture")
COVERAGE_STATUS = ("found", "not_found", "incomplete")
WHY_NOT_VERIFIED = {
    "quote_mismatch": "but its quote is not the text at the cited place in the source note",
    "unknown_document": "but its source document is not in the packet",
    "record_mismatch": "but its quote is not what its structured record renders to",
}


def letter_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value) -> bool:
    return isinstance(value, str) and value != ""


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _texts(value) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def is_resource_fact(fact: dict) -> bool:
    return fact["source"].get("kind") == "resource"


def _fact_problem(i: int, f, docs: dict[str, str]) -> str | None:
    """Why facts[i] is not a fact (schemas/fact.schema.json); None = it is."""
    if (not isinstance(f, dict) or not isinstance(f.get("fact_id"), str)
            or not pb.FACT_ID.fullmatch(f["fact_id"]) or not _text(f.get("quote"))
            or not _text(f.get("type")) or not isinstance(f.get("value"), dict)
            or not isinstance(f.get("source"), dict)):
        return (f"facts[{i}] needs fact_id (F<n>), type, value (an object), quote and source "
                "({doc_id, char_start, char_end} for a note, {kind: resource, resource_id, path} "
                "for a structured record)")
    src = f["source"]
    if src.get("kind") not in (None, "note", "resource"):
        return f"facts[{i}]: source.kind must be 'note' or 'resource'"
    if src.get("kind") == "resource":
        if not _text(src.get("resource_id")) or not _text(src.get("path")):
            return f"facts[{i}]: a resource source needs resource_id and path"
        return None
    start, end = src.get("char_start"), src.get("char_end")
    if not _text(src.get("doc_id")) or not _whole(start) or not _whole(end):
        return (f"facts[{i}]: a note source needs doc_id, char_start and char_end (whole "
                "numbers)")
    if not 0 <= start < end:
        return f"facts[{i}]: offsets must satisfy 0 <= char_start < char_end (got {start}, {end})"
    doc = docs.get(src["doc_id"])
    if doc is not None and end > len(doc):
        return (f"facts[{i}]: char_end {end} is past the end of {src['doc_id']} "
                f"({len(doc)} characters)")
    return None


def _document_problem(i: int, d) -> str | None:
    if (not isinstance(d, dict) or not _text(d.get("doc_id")) or not isinstance(d.get("text"), str)
            or not _text(d.get("title"))
            or not all(isinstance(d.get(k, ""), str) for k in ("date", "author"))):
        return f"documents[{i}] needs doc_id, title and text (date and author are text)"
    if d.get("text_sha256") != letter_sha256(d["text"]):
        return (f"documents[{i}]: text_sha256 must be the SHA-256 of text, as in the extractor's "
                "document index (this text is not the text the offsets were taken from)")
    return None


def _coverage_problem(i: int, c, fact_ids: set[str]) -> str | None:
    if (not isinstance(c, dict) or not _text(c.get("kind")) or c.get("status") not in COVERAGE_STATUS
            or not _texts(c.get("fact_ids")) or not _texts(c.get("searched"))
            or not _texts(c.get("unread", []))):
        return (f"evidence_coverage[{i}] needs kind, status ({' | '.join(COVERAGE_STATUS)}), "
                "fact_ids and searched (lists of text; unread too when present)")
    unknown = [fid for fid in c["fact_ids"] if fid not in fact_ids]
    if unknown:
        return (f"evidence_coverage[{i}] ({c['kind']}) names {', '.join(unknown)}, not among the "
                "packet's facts")
    return None


def _extras_problems(packet: dict) -> list[str]:
    """The optional blocks: wrong types here must be refused, not crash a later reader."""
    problems = []
    rec = packet.get("recommendation") if isinstance(packet.get("recommendation"), dict) else {}
    if isinstance(rec.get("decision"), str) and rec["decision"] not in DECISIONS:
        problems.append(f"recommendation.decision must be one of {', '.join(DECISIONS)}")
    problems += [f"recommendation.{k} must be a list of text" for k in ("flags", "rationale")
                 if isinstance(rec.get(k), list) and not _texts(rec[k])]
    by = packet.get("produced_by")
    if by is not None and (not isinstance(by, dict) or by.get("kind") not in PRODUCERS
                           or not isinstance(by.get("detail", ""), str)):
        problems.append(f"produced_by needs kind ({' | '.join(PRODUCERS)}); detail is text")
    ver = packet.get("verification")
    if ver is not None:
        det = ver.get("deterministic") if isinstance(ver, dict) else None
        llm = ver.get("llm") if isinstance(ver, dict) else None
        checks = det.get("checks", []) if isinstance(det, dict) else []
        if (not isinstance(ver, dict) or not isinstance(det, dict | None)
                or not isinstance(llm, dict | None)
                or (det is not None and not isinstance(det.get("passed"), bool))
                or not isinstance(checks, list)
                or not all(isinstance(c, dict) and _text(c.get("name"))
                           and isinstance(c.get("passed"), bool)
                           and isinstance(c.get("detail", ""), str) for c in checks)
                or (llm is not None and (not isinstance(llm.get("passed"), bool | None)
                                         or not isinstance(llm.get("model", ""), str)
                                         or not _texts(llm.get("notes", []))))):
            problems.append("verification must follow schemas/review_packet.schema.json "
                            "(deterministic {passed, checks[{name, passed, detail}]}, "
                            "llm {passed, model, notes[]})")
    return problems


def packet_problems(packet: dict) -> list[str]:
    """Why `packet` is not a review packet (schemas/review_packet.schema.json); empty = it is.
    Every field a later step reads is type-checked here, so a malformed packet is a 422 with the
    reason, never a crash."""
    if not isinstance(packet, dict):
        return ["the packet must be an object"]
    problems = pb.case_id_problems(packet.get("case_id"))
    if packet.get("use_case") != "mri_lumbar":
        problems.append("use_case must be 'mri_lumbar'")
    problems += pb.section_problems(packet, SECTIONS) + pb.order_problems(packet.get("order"))
    problems += _extras_problems(packet)
    for name in ("facts", "documents", "evidence_coverage"):
        if not isinstance(packet.get(name), list):
            problems.append(f"{name} must be a list")

    def rows(name: str) -> list:
        return packet[name] if isinstance(packet.get(name), list) else []

    docs: dict[str, str] = {}
    for i, d in enumerate(rows("documents")):
        problem = _document_problem(i, d)
        if problem is None and d["doc_id"] in docs:
            problem = f"documents[{i}]: {d['doc_id']} appears more than once"
        if problem:
            problems.append(problem)
        else:
            docs[d["doc_id"]] = d["text"]
    seen: set[str] = set()
    for i, f in enumerate(rows("facts")):
        problem = _fact_problem(i, f, docs)
        if problem is None and f["fact_id"] in seen:
            problem = f"facts[{i}]: {f['fact_id']} appears more than once"
        if problem:
            problems.append(problem)
        else:
            seen.add(f["fact_id"])
    problems += [p for i, c in enumerate(rows("evidence_coverage"))
                 if (p := _coverage_problem(i, c, seen))]
    return problems


def read_tags(letter: str) -> tuple[list[str], list[str]]:
    """(fact ids cited, in first-mention order without repeats; malformed citations as written).

    A citation is exactly `[F<digits>]`. Any other bracket group that names a fact, and any
    unclosed `[F<digits>`, is malformed. tests/fixtures/citation_tags.json holds the cases; the
    UI's parser (ui/lib/letter.ts) is tested against the same file."""
    ids: list[str] = []
    malformed: list[str] = []
    for m in _BRACKETS.finditer(letter):
        inner = m.group()[1:-1]
        if pb.FACT_ID.fullmatch(inner):
            if inner not in ids:
                ids.append(inner)
        elif _NAMES_A_FACT.search(inner):
            malformed.append(m.group())
    rest = _BRACKETS.sub(lambda m: " " * len(m.group()), letter)
    malformed += [m.group() for m in _UNCLOSED.finditer(rest)]
    return ids, malformed


def cited(letter: str) -> list[str]:
    """Fact ids the letter cites, in first-mention order, without repeats."""
    return read_tags(letter)[0]


def fact_state(fact: dict, docs: dict[str, str]) -> str:
    """`verified`, or why not: `quote_mismatch`, `unknown_document` (note facts), `record_mismatch`
    (a resource fact whose quote is not the rendering of its value)."""
    if is_resource_fact(fact):
        try:
            same = render_resource_fact(fact["type"], fact["value"]) == fact["quote"]
        except (KeyError, TypeError, ValueError, AttributeError):  # a value the renderer cannot read
            same = False
        return "verified" if same else "record_mismatch"
    doc = docs.get(fact["source"]["doc_id"])
    if doc is None:
        return "unknown_document"
    return "verified" if verify_span(doc, fact) else "quote_mismatch"


def integrity(packet: dict, letter: str | None = None) -> dict:
    """Check every fact and every citation of `letter` (default: the packet's letter).

    `facts` maps each fact id to its `fact_state`. `ok` is true only if the letter has no malformed
    citation, cites at least one fact, and every fact it cites exists and is verified. Unverified
    facts the letter does not cite, and kinds of evidence the extractor could not finish looking
    for (`evidence_coverage` records with status `incomplete`), are `warnings`, not blocking."""
    text = packet["letter"]["text"] if letter is None else letter
    docs = {d["doc_id"]: d["text"] for d in packet["documents"]}
    facts = {f["fact_id"]: fact_state(f, docs) for f in packet["facts"]}
    tags, malformed = read_tags(text)
    unknown = [t for t in tags if t not in facts]
    failed = [t for t in tags if facts.get(t, "verified") != "verified"]
    blocking = [f"The letter has a citation written as {m}. Write one fact per tag, like "
                "[F1][F2]." for m in malformed]
    blocking += [f"The letter cites {t}, which is not among the packet's facts." for t in unknown]
    blocking += [f"The letter cites {t}, {WHY_NOT_VERIFIED[facts[t]]}." for t in failed]
    if not tags and not malformed:
        blocking.append("The letter cites no facts.")
    warnings = [f"{fid} is not verified ({state}) and is not cited"
                for fid, state in facts.items() if state != "verified" and fid not in tags]
    for c in packet.get("evidence_coverage") or []:
        if c["status"] == "incomplete":
            n = len(c.get("unread") or [])
            notes = f"{n} note{'' if n == 1 else 's'}" if n else "some notes"
            warnings.append(f"{c['kind'].replace('_', ' ')}: {notes} in the evidence window "
                            f"{'was' if n == 1 else 'were'} not read, so its absence is not "
                            "established.")
    return {
        "ok": not blocking,
        "facts": facts,
        "cited": tags,
        "malformed": malformed,
        "blocking": blocking,
        "warnings": warnings,
        "letter_sha256": letter_sha256(text),
    }


def stale_problems(case: dict, revision: int | None) -> list[str]:
    """Why a decision said to be about packet `revision` cannot be applied to `case` now."""
    if revision is None:
        return ["revision is required: send the revision of the packet this decision is about"]
    if revision != case["revision"]:
        return [(f"The agent delivered a new packet (revision {case['revision']}) after the one "
                f"you reviewed (revision {revision}). Reload the case and review the new letter.")]
    return []


def uncited_edits(original: str, edited: str) -> list[str]:
    """Lines of a nurse-edited letter that carry no citation and are not lines of the drafted
    letter: a claim with no fact behind it, which no verifier has checked. The drafted letter's own
    uncited lines (the request line) are not counted. Blank lines are ignored."""
    drafted = {line.strip() for line in original.splitlines()}
    return [line.strip() for line in edited.splitlines()
            if line.strip() and not read_tags(line)[0] and line.strip() not in drafted]


def review_problems(case: dict, action: str, reviewer: str, comment: str,
                    letter: str | None) -> list[str]:
    """Why this review action is not allowed on this case now (empty = allowed)."""
    if action not in ACTIONS:
        return [f"unknown action {action!r} ({', '.join(ACTIONS)})"]
    problems = []
    if not reviewer.strip():
        problems.append("reviewer is required: every decision names the person who made it")
    if case["status"] not in REVIEWABLE:
        problems.append(f"a case in status {case['status']!r} cannot be reviewed")
        return problems
    if action != "approve":
        if not comment.strip():
            problems.append(f"{action} needs a comment saying what is wrong or what is needed")
        if letter is not None:
            problems.append("the letter can only be edited when approving")
        return problems
    check = integrity(case["packet"], letter)
    problems += check["blocking"]
    uncited = uncited_edits(case["packet"]["letter"]["text"], letter) if letter is not None else []
    if uncited and not comment.strip():
        problems.append(f"{len(uncited)} edited line{'s' if len(uncited) > 1 else ''} of the letter "
                        "cite no fact: approving needs a comment saying why (an uncited claim "
                        "reaches the payer unchecked)")
    if case["packet"]["recommendation"]["decision"] != "APPROVED" and not comment.strip():
        problems.append("the agent did not recommend approval "
                        f"({case['packet']['recommendation']['decision']}): approving needs a "
                        "comment with the reason")
    return problems


def approval_record(case: dict | None) -> dict | None:
    """What the Submission service checks a request against: the nurse's approval of this case's
    current packet, or None. A returned, revised or never-approved case has no record."""
    review = (case or {}).get("review") or {}
    if review.get("action") != "approve" or not (
            case["status"] == "approved" or case["status"].startswith("payer_")):
        return None
    return {"approved_by": review["reviewer"], "approved_at": review["at"],
            "letter_sha256": review["letter_sha256"]}


def _evidence(fact: dict) -> dict:
    src = fact["source"]
    if is_resource_fact(fact):
        return {"fact_id": fact["fact_id"], "resource_id": src["resource_id"],
                "path": src["path"], "quote": fact["quote"]}
    return {"fact_id": fact["fact_id"], "doc_id": src["doc_id"], "quote": fact["quote"],
            "char_start": src["char_start"], "char_end": src["char_end"]}


def submission_request(case: dict) -> dict:
    """The Submission service's request (schemas/submission_request.schema.json) for an approved
    case: the approved letter, the verified facts it cites and the nurse's approval."""
    packet, review = case["packet"], case["review"]
    letter = review["letter_text"]
    wanted = set(cited(letter))
    return {
        "case_id": case["case_id"],
        "patient": packet["patient"], "coverage": packet["coverage"],
        "order": packet["order"], "orderer": packet["orderer"],
        "letter": {"text": letter},
        "evidence": [_evidence(f) for f in packet["facts"] if f["fact_id"] in wanted],
        "approval": {"nurse_approved": True, "approved_by": review["reviewer"],
                     "approved_at": review["at"], "letter_sha256": review["letter_sha256"]},
    }
