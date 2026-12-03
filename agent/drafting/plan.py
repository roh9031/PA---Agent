"""What the letter has to say, worked out in code from the policy engine's result (no LLM).

For each criterion the letter covers, the plan lists its leaves (the policy's smallest tests) with
the engine's result and the facts that decided them:
- APPROVED: every MET criterion, with its MET leaves (the argument);
- NEEDS_INFO: every INSUFFICIENT_EVIDENCE criterion, with what is documented (MET leaves) and what
  is missing (INSUFFICIENT_EVIDENCE leaves);
- DENIED, criteria not met: criterion 1's documented and unmet parts (the conservative-care story);
- DENIED by a gate: the failed gate.

The LLM only writes narrative sentences from these facts; the plan's conclusions ("meets
criterion 9", "a PT discharge summary is not documented") are written by code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MET, NOT_MET, IE = "MET", "NOT_MET", "INSUFFICIENT_EVIDENCE"
MAX_FACTS_PER_POINT = 3

# a leaf's evidence type -> how a letter names it when it is missing or unmet
PHRASES = {
    "symptom_onset": "the date the symptoms began",
    "symptom_course": "whether the symptoms improved with treatment",
    "conservative_treatment": "the length of conservative treatment",
    # worded so the verifier's absences check does not read a missing detail of a found item as
    # the item itself missing ("the number of visits" is not "physical therapy is not documented")
    "rehab_visit_count": "the number of visits in the therapy course",
    "rehab_discharge_summary": "a PT or chiropractic discharge summary",
    "named_pt_program": "the name of the therapy program",
    "chiropractic_care": "spinal manipulation care",
    "eligible_evaluation": "a visit with an eligible specialist",
    "medication_trial": "a medication trial",
    "medication_response": "the response to a medication trial",
    "adl_interference": "interference with daily activities",
    "activity_modification": "activity modification",
    "member_birth_date": "the member's date of birth",
    "mri_order": "the ordering clinician's credential",
    "low_back_pain": "a low back pain diagnosis",
}
CPT_NAMES = {"72148": "without contrast", "72149": "with contrast",
             "72158": "without contrast, then with contrast"}


@dataclass
class Point:
    """One leaf of the policy as the engine decided it, with the facts that decided it."""
    criterion: str        # "C1", or a gate id ("G2_orderer")
    node_id: str          # "C1.a.strict.discharge_summary"
    evidence: str         # the policy's evidence type
    description: str      # the policy's own wording of the test
    result: str | None
    reason: str = ""
    facts: list[dict] = field(default_factory=list)

    @property
    def phrase(self) -> str:
        return PHRASES.get(self.evidence, f"the evidence for {self.evidence.replace('_', ' ')}")


@dataclass
class Plan:
    decision: str
    denial_reason: str | None
    order: dict | None                                         # the order fact, if found
    argued: dict[str, list[Point]] = field(default_factory=dict)   # MET criterion -> MET leaves
    documented: dict[str, list[Point]] = field(default_factory=dict)  # IE / unmet criterion -> MET
    missing: list[Point] = field(default_factory=list)          # IE leaves of IE criteria
    unmet: list[Point] = field(default_factory=list)            # NOT_MET leaves (criteria not met)
    failed_gate: Point | None = None
    unconfirmed_gate: Point | None = None   # a gate the engine could not confirm (-> NEEDS_INFO)

    def points(self) -> list[Point]:
        """Every point whose facts the narrative may cite."""
        out = [p for ps in self.argued.values() for p in ps]
        out += [p for ps in self.documented.values() for p in ps]
        if self.failed_gate:
            out.append(self.failed_gate)
        return out

    def allowed_fact_ids(self) -> set[str]:
        return {f["fact_id"] for p in self.points() for f in p.facts}


def leaves(rule: dict):
    """The leaves (nodes with an `evidence`) under a policy rule, in policy order."""
    if "evidence" in rule and "id" in rule:
        yield rule
    for key in ("all", "any"):
        for child in rule.get(key, []):
            yield from leaves(child)
    for key in ("when_true", "when_false"):
        if key in rule:
            yield from leaves(rule[key])


def _leaves_with_path(rule: dict, path: tuple = ()):
    """(leaf, its ancestor nodes) under a policy rule, in policy order."""
    if "evidence" in rule and "id" in rule:
        yield rule, path
    for key in ("all", "any"):
        for child in rule.get(key, []):
            yield from _leaves_with_path(child, (*path, rule))
    for key in ("when_true", "when_false"):
        if key in rule:
            yield from _leaves_with_path(rule[key], (*path, rule))


def _result(node: dict, engine: dict) -> str | None:
    """The engine's result for a policy node; for an unnamed all / any, worked out from its
    children the way the engine combines them."""
    if node.get("id") and node["id"] in engine.get("nodes", {}):
        return engine["nodes"][node["id"]].get("result")
    kids = [_result(k, engine) for k in node.get("all", node.get("any", []))]
    if not kids:
        return None
    if "any" in node:
        return MET if MET in kids else (IE if IE in kids else NOT_MET)
    return MET if all(k == MET for k in kids) else (NOT_MET if NOT_MET in kids else IE)


def trusted_date(fact: dict) -> str | None:
    """A date written by code: a resource fact's own date, or the date of the note a quote is in.
    (A note fact's value.date is the model's reading and is not used.)"""
    v = fact.get("value") or {}
    if (fact.get("source") or {}).get("kind") == "resource":
        return v.get("date")
    return v.get("date_of_note")


def _pick(fact_ids: list[str], facts: dict[str, dict]) -> list[dict]:
    """Up to MAX_FACTS_PER_POINT facts, one per distinct quote: note facts first (the review packet
    checks every cited fact against its note's text), then the most recent."""
    seen, out = set(), []
    known = [facts[f] for f in fact_ids if f in facts]
    known.sort(key=lambda f: trusted_date(f) or "", reverse=True)
    known.sort(key=lambda f: (f.get("source") or {}).get("kind") == "resource")
    for f in known:
        key = re.sub(r"\W+", " ", f.get("quote", "")).strip().lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out[:MAX_FACTS_PER_POINT]


def _points(criterion: str, rule: dict, engine: dict, facts: dict[str, dict]) -> list[Point]:
    out = []
    for leaf, path in _leaves_with_path(rule):
        node = engine.get("nodes", {}).get(leaf["id"]) or {}
        if node.get("result") is None:
            continue  # a parameter branch the engine did not take
        if node["result"] != MET and any(_result(a, engine) == MET for a in path):
            continue  # an alternative already satisfied this part ("any" met by a sibling)
        ids = list(node.get("deciding_facts") or node.get("facts") or [])
        out.append(Point(criterion, leaf["id"], leaf["evidence"], leaf.get("description", ""),
                         node.get("result"), node.get("reason", ""), _pick(ids, facts)))
    return out


def make_plan(engine: dict, policy: dict, facts: list[dict]) -> Plan:
    by_id = {f["fact_id"]: f for f in facts}
    plan = Plan(engine["decision"], engine.get("denial_reason"), None)

    for gate in policy.get("gates", []):
        if engine.get("gates", {}).get(gate["id"]) == NOT_MET:
            pts = _points(gate["id"], gate["rule"], engine, by_id)
            # the part that failed, not just the first one
            plan.failed_gate = next((p for p in pts if p.result == NOT_MET),
                                    pts[0] if pts else None)
            break
        if engine.get("gates", {}).get(gate["id"]) == IE and plan.unconfirmed_gate is None:
            pts = _points(gate["id"], gate["rule"], engine, by_id)
            plan.unconfirmed_gate = next((p for p in pts if p.result == IE),
                                         pts[0] if pts else None)
    order_node = next((g for g in policy.get("gates", []) if any(
        leaf["evidence"] == "mri_order" for leaf in leaves(g["rule"]))), None)
    if order_node:
        pts = _points(order_node["id"], order_node["rule"], engine, by_id)
        plan.order = next((f for p in pts for f in p.facts if f.get("type") == "order"), None)
    plan.order = plan.order or next((f for f in facts if f.get("type") == "order"
                                     and (f.get("source") or {}).get("kind") == "resource"), None)

    if plan.failed_gate:
        return plan
    for c in policy["criteria"]:
        result = engine["criteria"].get(c["id"])
        pts = _points(c["id"], c["rule"], engine, by_id)
        if plan.decision == "APPROVED" and result == MET:
            plan.argued[c["id"]] = [p for p in pts if p.result == MET and p.facts]
        elif plan.decision == "NEEDS_INFO" and plan.unconfirmed_gate and result == MET:
            # the gate decides; the met criterion is still the clinical story to summarize
            plan.documented[c["id"]] = [p for p in pts if p.result == MET and p.facts]
        elif plan.decision == "NEEDS_INFO" and result == IE:
            plan.documented[c["id"]] = [p for p in pts if p.result == MET and p.facts]
            plan.missing += [p for p in pts if p.result == IE]
        elif plan.decision == "DENIED" and c["id"] == "C1":
            plan.documented[c["id"]] = [p for p in pts if p.result == MET and p.facts]
            plan.unmet += [p for p in pts if p.result in (NOT_MET, IE)]
    return plan
