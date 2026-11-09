"""Pure rules of the nurse review step: packet shape, citation integrity and the case life cycle.

The nurse is the last check before a payer sees anything, so this module repeats the project's core
rule at that point instead of trusting upstream: **a quote counts only if it is exactly the cited
span of its document.** `integrity()` re-runs the span check on every fact with
agent/verification/deterministic/spans.verify_span and resolves every `[F#]` tag in the letter. A
letter that cites a missing or unverified fact cannot be approved, whatever the pipeline's own
verifiers reported.

Case status:

    received -> in_review | blocked          (packet delivered; blocked = failed integrity)
    in_review -> approved | returned | needs_info | escalated
    needs_info, escalated -> approved | returned (and each other)
    returned, blocked -> in_review | blocked  (the agent delivers a revised packet)
    approved -> payer_pended | payer_approved | payer_denied | payer_error   (submission)
    payer_pended -> payer_approved | payer_denied | payer_error              (polling)

DENIED from the agent is a recommendation ("criteria not met, route to a physician reviewer"), not
a determination: a nurse may still approve such a packet, but only with a written reason.
"""

from __future__ import annotations

import hashlib
import re

from agent.verification.deterministic.spans import verify_span

TAG = re.compile(r"\[F(\d+)\]")
DECISIONS = ("APPROVED", "DENIED", "NEEDS_INFO")
ACTIONS = ("approve", "return", "request_info", "escalate")
STATUS_AFTER = {"approve": "approved", "return": "returned", "request_info": "needs_info",
                "escalate": "escalated"}
REVIEWABLE = {"in_review", "needs_info", "escalated"}
ACCEPTS_PACKET = {"received", "returned", "blocked", "in_review"}
PAYER_STATUS = {"approved": "payer_approved", "approved_in_part": "payer_approved",
                "modified": "payer_approved", "denied": "payer_denied", "pended": "payer_pended",
                "error": "payer_error", "unknown": "payer_pended"}
REQUIRED = {
    "patient": ("id", "birth_date", "gender"),
    "coverage": ("id", "payer_name", "member_id"),
    "order": ("service_request_id", "cpt", "diagnosis_codes", "authored_on"),
    "orderer": ("id", "name", "credential"),
    "recommendation": ("decision", "gates", "criteria_results"),
    "letter": ("text",),
}


def letter_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def packet_problems(packet: dict) -> list[str]:
    """Why `packet` is not a review packet (schemas/review_packet.schema.json); empty = it is."""
    if not isinstance(packet, dict):
        return ["the packet must be an object"]
    problems = []
    if not isinstance(packet.get("case_id"), str) or not packet.get("case_id"):
        problems.append("case_id is required")
    for section, fields in REQUIRED.items():
        part = packet.get(section)
        if not isinstance(part, dict):
            problems.append(f"{section} is required")
            continue
        problems += [f"{section}.{f} is required" for f in fields if part.get(f) in (None, "", [])]
    rec = packet.get("recommendation") if isinstance(packet.get("recommendation"), dict) else {}
    if rec.get("decision") and rec["decision"] not in DECISIONS:
        problems.append(f"recommendation.decision must be one of {', '.join(DECISIONS)}")
    for name in ("facts", "documents"):
        if not isinstance(packet.get(name), list):
            problems.append(f"{name} must be a list")
    seen: set[str] = set()
    for i, f in enumerate(packet.get("facts") if isinstance(packet.get("facts"), list) else []):
        src = f.get("source") if isinstance(f, dict) and isinstance(f.get("source"), dict) else {}
        if (not isinstance(f, dict) or not re.fullmatch(r"F\d+", str(f.get("fact_id", "")))
                or not isinstance(f.get("quote"), str) or not src.get("doc_id")
                or not isinstance(src.get("char_start"), int)
                or not isinstance(src.get("char_end"), int)):
            problems.append(f"facts[{i}] needs fact_id (F<n>), quote and source "
                            "{doc_id, char_start, char_end}")
        elif f["fact_id"] in seen:
            problems.append(f"facts[{i}]: {f['fact_id']} appears more than once")
        else:
            seen.add(f["fact_id"])
    docs: set[str] = set()
    for i, d in enumerate(packet.get("documents") if isinstance(packet.get("documents"), list) else []):
        if not isinstance(d, dict) or not d.get("doc_id") or not isinstance(d.get("text"), str):
            problems.append(f"documents[{i}] needs doc_id and text")
        elif d["doc_id"] in docs:
            problems.append(f"documents[{i}]: {d['doc_id']} appears more than once")
        else:
            docs.add(d["doc_id"])
    return problems


def cited(letter: str) -> list[str]:
    """Fact ids the letter cites, in first-mention order, without repeats."""
    out: list[str] = []
    for n in TAG.findall(letter):
        if f"F{n}" not in out:
            out.append(f"F{n}")
    return out


def integrity(packet: dict, letter: str | None = None) -> dict:
    """Check every fact's span and every `[F#]` tag of `letter` (default: the packet's letter).

    `facts` maps each fact id to `verified`, `quote_mismatch` (the quote is not the document's text
    at the cited span) or `unknown_document`. `ok` is true only if the letter cites at least one
    fact and every fact it cites exists and is verified. Unverified facts the letter does not cite
    are reported in `warnings`, not blocking."""
    text = packet["letter"]["text"] if letter is None else letter
    docs = {d["doc_id"]: d["text"] for d in packet["documents"]}
    facts = {}
    for f in packet["facts"]:
        doc = docs.get(f["source"]["doc_id"])
        if doc is None:
            facts[f["fact_id"]] = "unknown_document"
        elif f["source"]["char_start"] < f["source"]["char_end"] and verify_span(doc, f):
            facts[f["fact_id"]] = "verified"
        else:
            facts[f["fact_id"]] = "quote_mismatch"
    tags = cited(text)
    unknown = [t for t in tags if t not in facts]
    failed = [t for t in tags if facts.get(t, "verified") != "verified"]
    why = {"quote_mismatch": "but its quote is not the text at the cited place in the source note",
           "unknown_document": "but its source document is not in the packet"}
    blocking = [f"The letter cites {t}, which is not among the packet's facts." for t in unknown]
    blocking += [f"The letter cites {t}, {why[facts[t]]}." for t in failed]
    if not tags:
        blocking.append("The letter cites no facts.")
    return {
        "ok": not blocking,
        "facts": facts,
        "cited": tags,
        "blocking": blocking,
        "warnings": [f"{fid} is not verified ({state}) and is not cited"
                     for fid, state in facts.items() if state != "verified" and fid not in tags],
        "letter_sha256": letter_sha256(text),
    }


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
    if case["packet"]["recommendation"]["decision"] != "APPROVED" and not comment.strip():
        problems.append("the agent did not recommend approval "
                        f"({case['packet']['recommendation']['decision']}): approving needs a "
                        "comment with the reason")
    return problems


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
        "evidence": [{"fact_id": f["fact_id"], "doc_id": f["source"]["doc_id"], "quote": f["quote"],
                      "char_start": f["source"]["char_start"], "char_end": f["source"]["char_end"]}
                     for f in packet["facts"] if f["fact_id"] in wanted],
        "approval": {"nurse_approved": True, "approved_by": review["reviewer"],
                     "approved_at": review["at"], "letter_sha256": review["letter_sha256"]},
    }
