"""Checks a policy encoding needs beyond its JSON schema (schemas/policy.schema.json).

The schema checks shapes; this module checks that the pieces refer to each other correctly: every leaf
names a declared evidence type and attribute, every parameter, document and decision record exists
and is used, criterion references appear only in the decision logic and cover every criterion, ids
are unique, and derived evidence has no cycles. The Payer Policy MCP must refuse a policy with any
problem; scripts/validate_schemas.py and tests/test_policies.py run these checks on every policy.

Pure functions only (no I/O) except known_decision_refs and load_policy.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "schemas" / "policy.schema.json"
DECISIONS = ROOT / "docs" / "decisions"

# Attributes every fact may carry (schemas/fact.schema.json), so leaves may test them without
# declaring them on the evidence type.
COMMON_ATTRIBUTES = {"present", "subject", "temporality", "date", "text"}
# Every value field the extractor writes (agent/extraction/notes.py SCHEMA and structured.py on the
# extractor branch). A match's where may filter on these without declaring them; a misspelt key would
# otherwise pass every fact silently, since an unstated attribute passes a match's where.
EXTRACTOR_VALUE_FIELDS = COMMON_ATTRIBUTES | {
    "number", "unit", "drug", "response", "count", "specialty", "side", "date_of_note", "test", "flag",
    "low", "high", "detail", "credential", "practitioner", "encounter_class", "status", "end", "sig", "therapy",
    "level", "procedure", "conclusion", "abated", "codes", "cpt", "reason_codes", "immunosuppressant",
    "patient_reported", "diagnosis_codes", "quote_dates", "drug_in"}
ORDERING = {"gt", "gte", "lt", "lte"}


class PolicyError(Exception):
    """A policy file that fails its schema or its integrity checks."""


def known_decision_refs(decisions_dir: Path = DECISIONS) -> set[str]:
    """'ADR NNNN' for every decision record file (docs/decisions/NNNN-*.md)."""
    return {f"ADR {p.name[:4]}" for p in decisions_dir.glob("[0-9][0-9][0-9][0-9]-*.md")}


def _walk(node: dict, path: str, in_decision: bool):
    """Yield (node, path, in_decision) for a rule node and everything below it."""
    yield node, path, in_decision
    for key in ("all", "any"):
        for i, child in enumerate(node.get(key, [])):
            yield from _walk(child, f"{path}.{key}[{i}]", in_decision)
    for key in ("when_true", "when_false"):
        if key in node:
            yield from _walk(node[key], f"{path}.{key}", in_decision)


def _nodes(policy: dict):
    for i, gate in enumerate(policy.get("gates", [])):
        yield from _walk(gate["rule"], f"gates[{i}]({gate['id']}).rule", False)
    for i, crit in enumerate(policy.get("criteria", [])):
        yield from _walk(crit["rule"], f"criteria[{i}]({crit['id']}).rule", False)
    yield from _walk(policy["decision"]["criteria_logic"], "decision.criteria_logic", True)


def _keyed(value, wanted: str, path: str = ""):
    """Yield (value, path) for every wanted key anywhere below value."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == wanted:
                yield child, path
            else:
                yield from _keyed(child, wanted, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _keyed(child, wanted, f"{path}[{i}]")


def _decision_refs(policy: dict):
    """Yield (ref, path) for every decision_refs entry anywhere in the policy."""
    for refs, path in _keyed(policy, "decision_refs"):
        for ref in refs:
            yield ref, path


def _source_refs(policy: dict):
    """Yield (source_ref, path) for every source_ref anywhere in the policy."""
    yield from _keyed(policy, "source_ref")


def _comparison_problems(path: str, name: str, test: dict, attr: dict | None) -> list[str]:
    """A comparison on a declared attribute: ordering only on numbers, listed values in its enum."""
    if attr is None:
        return []
    problems = []
    if ORDERING & set(test) and attr["type"] not in ("number", "integer"):
        problems.append(f"{path}: {sorted(ORDERING & set(test))} on {name!r}, a {attr['type']} "
                        "attribute")
    if "enum" in attr:
        allowed = {v.lower() for v in attr["enum"]}
        listed = [test["eq"]] if "eq" in test else []
        listed += [*test.get("in", []), *test.get("not_in", [])]
        bad = [v for v in listed if str(v).lower() not in allowed]
        if bad:
            problems.append(f"{path}: {bad} not among {name!r} values {attr['enum']}")
    return problems


def _derived_cycles(evidence: dict) -> list[str]:
    graph = {eid: (et["match"].get("derived_from") or []) for eid, et in evidence.items()}
    problems, done = [], set()

    def visit(eid, stack):
        if eid in stack:
            problems.append("derived evidence cycle: " + " -> ".join([*stack, eid]))
            return
        if eid in done or eid not in graph:
            return
        for nxt in graph[eid]:
            visit(nxt, [*stack, eid])
        done.add(eid)

    for eid in graph:
        visit(eid, [])
    return problems


def policy_problems(policy: dict, known_refs: set[str] | None = None) -> list[str]:
    """Every cross-reference problem in a schema-valid policy; empty means consistent.

    known_refs: the decision records that exist ('ADR 0004', ...); None skips that check.
    """
    problems: list[str] = []
    evidence = policy.get("evidence_types", {})
    parameters = policy.get("parameters", {})
    documents = policy.get("documents", {})
    criteria_ids = [c["id"] for c in policy.get("criteria", [])]

    # Ids: gates, criteria and every node id are unique; criteria are numbered C1..Cn in order.
    seen: dict[str, str] = {}
    labelled = [(g["id"], f"gates[{i}]") for i, g in enumerate(policy.get("gates", []))]
    labelled += [(c, f"criteria[{i}]") for i, c in enumerate(criteria_ids)]
    labelled += [(n["id"], p) for n, p, _ in _nodes(policy) if "id" in n]
    for node_id, path in labelled:
        if node_id in seen:
            problems.append(f"{path}: id {node_id!r} already used at {seen[node_id]}")
        seen.setdefault(node_id, path)
    expected = [f"C{i}" for i in range(1, len(criteria_ids) + 1)]
    if criteria_ids != expected:
        problems.append(f"criteria must be numbered {expected}, found {criteria_ids}")
    reasons = [g["on_fail"]["reason"] for g in policy.get("gates", [])]
    for reason in {r for r in reasons if reasons.count(r) > 1}:
        problems.append(f"gate on_fail reason {reason!r} is used by more than one gate")
    if policy.get("decision", {}).get("criteria_not_met_reason") in reasons:
        problems.append("decision.criteria_not_met_reason repeats a gate's on_fail reason")

    # Evidence types: derived_from / excluded_by resolve, attributes are declared, terms agree.
    used_evidence: set[str] = set()
    for eid, et in evidence.items():
        match = et["match"]
        expected_inputs = {"visit_count_by_source": 3, "percent_change": 1}.get(match.get("function"))
        if expected_inputs and len(match["derived_from"]) != expected_inputs:
            problems.append(f"evidence_types.{eid}: {match['function']} takes {expected_inputs} "
                            f"derived_from inputs, found {len(match['derived_from'])}")
        for ref in match.get("derived_from", []):
            used_evidence.add(ref)
            if ref not in evidence:
                problems.append(f"evidence_types.{eid}: derived_from {ref!r} is not an evidence type")
            elif ref == eid:
                problems.append(f"evidence_types.{eid}: derived_from itself")
        for ex in et.get("excluded_by", []):
            used_evidence.add(ex["evidence"])
            if ex["evidence"] not in evidence:
                problems.append(f"evidence_types.{eid}: excluded_by {ex['evidence']!r} is not an "
                                "evidence type")
            elif ex["evidence"] == eid:
                problems.append(f"evidence_types.{eid}: excluded_by itself")
        for ref in et.get("corroborated_by", {}).get("evidence", []):
            used_evidence.add(ref)
            if ref not in evidence:
                problems.append(f"evidence_types.{eid}: corroborated_by {ref!r} is not an "
                                "evidence type")
        outside = set(match.get("terms_apply_to", [])) - set(match.get("fact_types", []))
        if outside:
            problems.append(f"evidence_types.{eid}: terms_apply_to names fact types the match does "
                            f"not take: {sorted(outside)}")
        tests = [match, *match.get("classify", {}).get("classes", [])]
        for test in tests:
            clash = set(test.get("terms_none", [])) & (set(test.get("terms_any", []))
                                                      | set(test.get("terms_also_any", [])))
            if clash:
                problems.append(f"evidence_types.{eid}: terms both required and forbidden: "
                                f"{sorted(clash)}")
        attrs = et.get("attributes", {})
        if "classify" in match:
            name = match["classify"]["attribute"]
            if not attrs.get(name, {}).get("derived"):
                problems.append(f"evidence_types.{eid}: classify attribute {name!r} must be "
                                "declared with derived: true")
            values = [c["value"] for c in match["classify"]["classes"]]
            if len(set(values)) != len(values):
                problems.append(f"evidence_types.{eid}: classify has duplicate class values")
            if attrs.get(name, {}).get("enum") and set(values) != set(attrs[name]["enum"]):
                problems.append(f"evidence_types.{eid}: classify values {sorted(values)} differ "
                                f"from attribute {name!r} enum")
        if ("derived_from" in match or "chart_field" in match) and not any(
                a.get("derived") for a in attrs.values()):
            problems.append(f"evidence_types.{eid}: derived or chart evidence needs a derived "
                            "attribute")
        for name, test in match.get("where", {}).items():
            if name not in attrs and name not in EXTRACTOR_VALUE_FIELDS:
                problems.append(f"evidence_types.{eid}: match filters on {name!r}, which is neither "
                                "declared nor an extractor value field")
            problems += _comparison_problems(f"evidence_types.{eid}.match.where", name, test,
                                             attrs.get(name))
    problems += _derived_cycles(evidence)
    for eid in policy.get("evaluation", {}).get("historical_at_note_date", []):
        if eid not in evidence:
            problems.append(f"evaluation.historical_at_note_date: {eid!r} is not an evidence type")
    for i, care in enumerate(policy.get("evaluation", {}).get("episode_care", [])):
        used_evidence.add(care["evidence"])
        if care["evidence"] not in evidence:
            problems.append(f"evaluation.episode_care[{i}]: {care['evidence']!r} is not an "
                            "evidence type")

    # Rule nodes: evidence, attributes, parameters and criterion references.
    used_parameters: set[str] = set()
    referenced_criteria: list[str] = []
    for node, path, in_decision in _nodes(policy):
        if "criterion" in node:
            if not in_decision:
                problems.append(f"{path}: criterion references belong in decision.criteria_logic")
            if node["criterion"] not in criteria_ids:
                problems.append(f"{path}: unknown criterion {node['criterion']!r}")
            referenced_criteria.append(node["criterion"])
            continue
        if "parameter" in node:
            used_parameters.add(node["parameter"])
            if node["parameter"] not in parameters:
                problems.append(f"{path}: unknown parameter {node['parameter']!r}")
            continue
        if "evidence" not in node:
            continue
        if in_decision:
            problems.append(f"{path}: decision.criteria_logic may only combine criteria")
        for dnq in node.get("does_not_qualify", []):
            used_evidence.add(dnq["evidence"])
            if dnq["evidence"] not in evidence:
                problems.append(f"{path}: does_not_qualify {dnq['evidence']!r} is not an evidence "
                                "type")
            elif dnq["evidence"] == node["evidence"]:
                problems.append(f"{path}: does_not_qualify names the leaf's own evidence type")
        eid = node["evidence"]
        used_evidence.add(eid)
        if eid not in evidence:
            problems.append(f"{path}: unknown evidence type {eid!r}")
            continue
        attrs = evidence[eid].get("attributes", {})
        tested = [*node.get("where", {})]
        for key in ("value", "elapsed_days"):
            if key in node:
                tested.append(node[key]["attribute"])
        for name in tested:
            if name not in attrs and name not in COMMON_ATTRIBUTES:
                problems.append(f"{path}: attribute {name!r} is not declared on evidence type "
                                f"{eid!r}")
        if "elapsed_days" in node:
            name = node["elapsed_days"]["attribute"]
            if name in attrs and attrs[name]["type"] != "date":
                problems.append(f"{path}: elapsed_days needs a date attribute, {name!r} is "
                                f"{attrs[name]['type']}")
        if sum(k in node for k in ("count", "value", "elapsed_days")) > 1:
            problems.append(f"{path}: a leaf has at most one of count, value, elapsed_days")
        # Evidence that keeps denials (present: false) would count "denies weakness" as weakness
        # unless the leaf looks at present.
        if False in evidence[eid]["match"].get("present", []) and "present" not in tested:
            problems.append(f"{path}: evidence type {eid!r} keeps denied findings; the leaf must "
                            "test or filter 'present'")
        for name, test in node.get("where", {}).items():
            problems += _comparison_problems(f"{path}.where", name, test, attrs.get(name))
        if "value" in node:
            name = node["value"]["attribute"]
            problems += _comparison_problems(f"{path}.value", name, node["value"]["test"],
                                             attrs.get(name))
        selects = [node[k]["select"] for k in ("value", "elapsed_days") if k in node]
        for flag in ("conflict_flag", "unstated_flag"):
            if flag in node and selects != ["each"]:
                problems.append(f"{path}: {flag} needs a select each test")
        if "group_by" in node:
            if selects != ["each"]:
                problems.append(f"{path}: group_by needs a select each test")
            for name in node["group_by"]:
                if name not in attrs and name not in EXTRACTOR_VALUE_FIELDS:
                    problems.append(f"{path}: group_by {name!r} is neither declared nor an "
                                    "extractor value field")
        outside = set(node.get("group_unstated_apart", [])) - set(node.get("group_by", []))
        if outside:
            problems.append(f"{path}: group_unstated_apart names {sorted(outside)}, which are not "
                            "in its group_by")
        if "derived_from" in evidence[eid]["match"] and "within_days" not in node:
            problems.append(f"{path}: derived evidence {eid!r} is built from a window; the leaf "
                            "needs within_days")
        if "since" in node:
            ref = node["since"]
            used_evidence.add(ref["evidence"])
            ref_attr = evidence.get(ref["evidence"], {}).get("attributes", {}).get(ref["attribute"])
            if ref["evidence"] not in evidence:
                problems.append(f"{path}: since names unknown evidence {ref['evidence']!r}")
            elif not ref_attr or ref_attr["type"] != "date":
                problems.append(f"{path}: since needs a declared date attribute, "
                                f"{ref['evidence']}.{ref['attribute']} is not one")
        # A look-alike must be enforced, not just documented: excluded by the leaf's evidence, or
        # one of its words is a terms_none of the leaf's evidence.
        own = evidence[eid]
        for dnq in node.get("does_not_qualify", []):
            other = evidence.get(dnq["evidence"])
            if other is None:
                continue
            excluded = any(ex["evidence"] == dnq["evidence"] for ex in own.get("excluded_by", []))
            vetoed = set(other["match"].get("terms_any", [])) & set(
                own["match"].get("terms_none", []))
            if not (excluded or vetoed):
                problems.append(f"{path}: does_not_qualify {dnq['evidence']!r} is not enforced "
                                f"(add it to {eid}'s excluded_by or terms_none)")

    for eid in sorted(set(evidence) - used_evidence):
        problems.append(f"evidence_types.{eid}: never used by a leaf, does_not_qualify, "
                        "excluded_by or derived_from")
    for name in sorted(set(parameters) - used_parameters):
        problems.append(f"parameters.{name}: never used by a rule")
    for cid in criteria_ids:
        if cid not in referenced_criteria:
            problems.append(f"decision.criteria_logic: criterion {cid} is never used")
    for cid in {c for c in referenced_criteria if referenced_criteria.count(c) > 1}:
        problems.append(f"decision.criteria_logic: criterion {cid} is used more than once")

    # Documents: every supporting document exists and every document supports something.
    used_documents: set[str] = set()
    for kind in ("gates", "criteria"):
        for item in policy.get(kind, []):
            for doc in item.get("supporting_documents", []):
                used_documents.add(doc)
                if doc not in documents:
                    problems.append(f"{kind}.{item['id']}: unknown document {doc!r}")
    for doc in sorted(set(documents) - used_documents):
        problems.append(f"documents.{doc}: not a supporting document of any gate or criterion")

    # Source references point at pages the source document has.
    pages = policy.get("source", {}).get("pages")
    if pages:
        for ref, path in _source_refs(policy):
            if ref["page"] > pages:
                problems.append(f"{path}: source_ref page {ref['page']} is past the source's "
                                f"{pages} pages")

    # Services: one entry per code.
    codes = [(s["system"], s["code"]) for s in policy.get("applies_to", {}).get("services", [])]
    for system, code in {c for c in codes if codes.count(c) > 1}:
        problems.append(f"applies_to.services: {system}|{code} is listed more than once")

    if known_refs is not None:
        for ref, path in _decision_refs(policy):
            if ref not in known_refs:
                problems.append(f"{path}: {ref} has no file in docs/decisions/")
    return problems


def schema_problems(policy: dict, schema_path: Path = SCHEMA) -> list[str]:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    return [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
            for e in Draft202012Validator(schema).iter_errors(policy)]


def load_policy(path: Path, decisions_dir: Path = DECISIONS) -> dict:
    """Read a policy file; raise PolicyError if it fails its schema or its integrity checks."""
    policy = json.loads(Path(path).read_text(encoding="utf-8"))
    problems = schema_problems(policy)
    if not problems:
        problems = policy_problems(policy, known_decision_refs(decisions_dir))
    if problems:
        raise PolicyError(f"{path}: " + "; ".join(problems))
    return policy


def policy_files(root: Path = ROOT) -> list[Path]:
    """Every policy encoding under policies/ (the source PDFs' JSON siblings)."""
    return sorted(p for p in (root / "policies").glob("*/*.json") if re.match(r"^[a-z0-9_]+\.json$",
                                                                                 p.name))
