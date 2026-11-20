"""The policy engine: evaluate one case against a policy encoding.

Implements docs/design/policy-semantics.md; section numbers are in the comments. Input: the
extractor's facts, the chart fields the policy reads, the request date, parameter overrides and the
order under review. Output: the decision with its denial reason, every gate, criterion and named
node with its result, and for each leaf the reason, the facts that decided it, the values tested and
the facts an exclusion removed; the conflict flags and their details; and the facts set aside. No
LLM: the same input, in any order, always gives the same result.

    from agent.criteria.engine import evaluate
    result = evaluate(policy, facts, request_date="2026-03-02",
                      chart={"Patient.birthDate": "1980-06-01"},
                      request_order="ServiceRequest/123")
"""

from __future__ import annotations

from datetime import date, timedelta

from agent.criteria import derive
from agent.criteria.derive import UNSTATED, Item
from agent.criteria.match import compare, match_fact, normalize

MET, NOT_MET, IE = "MET", "NOT_MET", "INSUFFICIENT_EVIDENCE"
ONSET, ONSET_DATE = "symptom_onset", "onset_date"  # section 9
UNIT_DAYS = {**dict.fromkeys(("d", "day", "days"), 1),
             **dict.fromkeys(("w", "wk", "wks", "week", "weeks"), 7),
             **dict.fromkeys(("mo", "mos", "month", "months"), 30),
             **dict.fromkeys(("y", "yr", "yrs", "year", "years"), 365)}
# Half a unit, rounded: "3 months" is 90 +/- 15 days, so a stated 98 days is the same value.
UNIT_PRECISION = {1: 0, 7: 3, 30: 15, 365: 182}
MAX_DAYS = 365 * 150


def to_date(value) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def fact_date(value: dict) -> date | None:
    """Section 2: value.date, else value.date_of_note."""
    return to_date(value.get("date")) or to_date(value.get("date_of_note"))


def duration_date(value: dict) -> tuple[date | None, int]:
    """Section 2: a derived date and its precision in days: value.date when stated (exact), else
    the note date minus the stated duration."""
    stated = to_date(value.get("date"))
    if stated:
        return stated, 0
    anchor, number = to_date(value.get("date_of_note")), value.get("number")
    days = UNIT_DAYS.get(str(value.get("unit") or "").strip().lower().rstrip("."))
    if not (anchor and days and isinstance(number, (int, float)) and not isinstance(number, bool)):
        return None, 0
    span = number * days
    if not 0 <= span <= MAX_DAYS:
        return None, 0
    return anchor - timedelta(days=round(span)), UNIT_PRECISION[days]


def all_of(results: list[str]) -> str:
    return NOT_MET if NOT_MET in results else IE if IE in results else MET


def any_of(results: list[str]) -> str:
    return MET if MET in results else IE if IE in results else NOT_MET


def _known(value) -> bool:
    return value is not None and value is not UNSTATED


def group_value(value: dict, name: str):
    """Section 6.4: a value's group attribute, a text one by its first word ("left leg" is "left").
    None, which belongs to every group, when unstated or a bilateral side."""
    v = value.get(name)
    if v is None or (name == "side" and normalize(v) == "bilateral"):
        return None
    return str(v).strip().lower().split()[0] if isinstance(v, str) and v.strip() else v


def _shown(value):
    return "not stated" if value is UNSTATED else value.isoformat() if isinstance(value, date) else value


class Evaluation:
    def __init__(self, policy: dict, facts: list[dict], request_date, chart: dict | None = None,
                 parameters: dict | None = None, request_order: str | None = None):
        self.policy = policy
        self.evidence = policy["evidence_types"]
        self.request_date = to_date(request_date)
        if self.request_date is None:
            raise ValueError(f"request_date {request_date!r} is not a date")
        declared = policy.get("parameters", {})
        for name, value in (parameters or {}).items():
            if name not in declared:
                raise ValueError(f"unknown parameters: {[name]}")
            if declared[name]["type"] == "boolean" and not isinstance(value, bool):
                raise ValueError(f"parameter {name} must be a boolean, got {value!r}")
        self.parameters = {name: p["default"] for name, p in declared.items()} | (parameters or {})
        self.request_order = request_order
        self.flags: list[str] = []
        self.conflicts: list[dict] = []
        self.ignored: list[dict] = []
        self.excluded: dict[str, list[dict]] = {}
        self.nodes: dict[str, dict] = {}
        self.criteria: dict[str, str] = {}
        self.items = self._sort(facts, chart or {})
        self._exclude()
        self._resolve_onsets()
        self._drop_early_denials()

    # --- before any leaf runs --------------------------------------------------------------------

    def _ignore(self, fact_id, reason: str):
        self.ignored.append({"fact": fact_id, "reason": reason})

    def _sort(self, facts: list[dict], chart: dict) -> dict[str, list[Item]]:
        """Section 3: every fact into every evidence type it matches; chart fields as evidence."""
        items: dict[str, list[Item]] = {eid: [] for eid in self.evidence}
        for n, fact in enumerate(facts, 1):
            if not isinstance(fact, dict) or not fact.get("type") or not isinstance(fact.get("value"),
                                                                                    dict):
                self._ignore(fact.get("fact_id", f"F{n}") if isinstance(fact, dict) else f"F{n}",
                             "not a fact: needs a type and a value")
                continue
            fid = fact.get("fact_id") or f"F{n}"
            source = fact.get("source") or {}
            if (self.request_order and fact["type"] == "order"
                    and self.request_order not in (source.get("resource_id"), fid)):
                continue  # another order in the chart, not the one under review
            after = False
            for eid, et in self.evidence.items():
                value = match_fact(fact, et, self.policy)
                if value is None:
                    continue
                precision = {}
                for name, attr in et.get("attributes", {}).items():
                    if attr.get("derived") and attr["type"] == "date":
                        derived, precision[name] = duration_date(value)
                        value[name] = derived if derived and derived <= self.request_date else None
                day = fact_date(value)
                if value.get("temporality") == "historical" and not to_date(value.get("date")):
                    # A historical fact is placed only by a date it states, never by its note's date.
                    day = next((value[a] for a in precision if value.get(a)), None)
                if day and day > self.request_date:
                    after = True
                    continue
                items[eid].append(Item(value, day, [fid], fact["type"], source.get("kind") or "note",
                                       source.get("doc_id"), precision))
            if after:
                self._ignore(fid, "dated after the request date")
        for eid, et in self.evidence.items():
            chart_field = et["match"].get("chart_field")
            born = to_date(chart.get(chart_field)) if chart_field else None
            if born:
                req = self.request_date
                age = req.year - born.year - ((req.month, req.day) < (born.month, born.day))
                attr = next(name for name, a in et["attributes"].items() if a.get("derived"))
                items[eid].append(Item({"date": born, attr: age}, born, [chart_field],
                                       source="chart"))
        return items

    def _active(self, item: Item) -> tuple[date, date] | None:
        """Section 4: when an excluding fact is active. A current history fact runs from its date
        to its abatement or the request date; a historical one only over the dates it states."""
        if item.date is None:
            return None
        end = to_date(item.value.get("abated"))
        if item.value.get("temporality") == "historical":
            return (item.date, end or item.date) if to_date(item.value.get("date")) else None
        if item.fact_type == "history":
            return item.date, end or self.request_date
        return item.date, item.date

    def _excluders(self, item: Item, et: dict) -> list[str]:
        if item.date is None:
            return []
        by = []
        for ex in et.get("excluded_by", []):
            window = timedelta(days=ex["window_days"])
            for other in self.items.get(ex["evidence"], []):
                span = self._active(other)
                if span and span[0] - window <= item.date <= span[1] + window:
                    by += other.fact_ids
        return sorted(set(by))

    def _exclude(self):
        for eid, et in self.evidence.items():
            if not et.get("excluded_by") or "derived_from" in et["match"]:
                continue
            keep = []
            for item in self.items[eid]:
                by = self._excluders(item, et)
                if by:
                    self.excluded.setdefault(eid, []).extend(
                        {"fact": f, "by": by} for f in item.fact_ids)
                else:
                    keep.append(item)
            self.items[eid] = keep

    def _resolve_onsets(self):
        """Section 9: an onset later than the episode's first care is a charting error."""
        evaluation = self.policy["evaluation"]
        if not evaluation.get("drop_onset_after_first_care") or ONSET not in self.items:
            return
        care = [item.date for c in evaluation.get("episode_care", [])
                for item in self.items.get(c["evidence"], [])
                if item.source in c["sources"] and item.date and item.date <= self.request_date]
        if not care:
            return
        first = min(care)
        onsets = self.items[ONSET]
        # A duration-derived onset is later only if even its earliest reading is ("1 month" before
        # a note is that date +/- 15 days).
        keep = [item for item in onsets
                if not (item.value.get(ONSET_DATE) and item.value[ONSET_DATE]
                        - timedelta(days=item.precision.get(ONSET_DATE, 0)) > first)]
        if len(keep) < len(onsets) and any(item.value.get(ONSET_DATE) for item in keep):
            dropped = [item for item in onsets if item not in keep]
            self.items[ONSET] = keep
            for leaf in self._leaves_on(ONSET):
                self._flag(leaf, ONSET, None, sorted(str(i.value[ONSET_DATE]) for i in dropped),
                           [f for i in dropped for f in i.fact_ids], resolved=True)

    def _drop_early_denials(self):
        """Section 10: a denial dated before the finding is first documented is its onset."""
        if not self.policy["evaluation"].get("drop_denials_before_first_report"):
            return
        for eid, et in self.evidence.items():
            if False not in et["match"].get("present", []):
                continue
            first: dict = {}  # side -> earliest present date; None: no side or bilateral
            for item in self.items[eid]:
                side = group_value(item.value, "side")
                if item.value.get("present") and item.date:
                    first[side] = min(first.get(side, item.date), item.date)

            def reported_since(item, first=first):
                """The first report covering the denial's side: the same side, or one with no side
                or a bilateral one (which covers every side), as section 6.4 groups them."""
                side = group_value(item.value, "side")
                dates = [first[s] for s in {side, None} if s in first]
                return min(dates) if dates else None

            self.items[eid] = [
                item for item in self.items[eid]
                if item.value.get("present") or item.date is None
                or reported_since(item) is None or item.date >= reported_since(item)]

    # --- rules -----------------------------------------------------------------------------------

    def _leaves_on(self, eid: str):
        def walk(node):
            if node.get("evidence") == eid:
                yield node
            for key in ("all", "any"):
                for child in node.get(key, []):
                    yield from walk(child)
            for key in ("when_true", "when_false"):
                if key in node:
                    yield from walk(node[key])
        for item in [*self.policy["gates"], *self.policy["criteria"]]:
            yield from walk(item["rule"])

    def _flag(self, leaf: dict, eid: str, group, values: list, fact_ids: list[str],
              resolved: bool = False):
        """Section 6.4: the flag is the leaf's conflict_flag; the details go beside it."""
        flag = leaf.get("conflict_flag", f"conflicting_evidence:{eid}")
        if flag not in self.flags:
            self.flags.append(flag)
        detail = {"flag": flag, "evidence": eid, "group": group, "values": values,
                  "facts": sorted(set(fact_ids)), "resolved": resolved}
        if detail not in self.conflicts:
            self.conflicts.append(detail)

    def _skip(self, node: dict):
        """Report the named nodes of a parameter branch not taken."""
        if "id" in node:
            self.nodes[node["id"]] = {"result": None, "reason": "parameter branch not taken"}
        for key in ("all", "any"):
            for child in node.get(key, []):
                self._skip(child)
        for key in ("when_true", "when_false"):
            if key in node:
                self._skip(node[key])

    def node(self, node: dict) -> str:
        return self._node(node)[0]

    def _node(self, node: dict) -> tuple[str, list[str]]:
        """Section 7: all / any are three-valued; a switch follows its parameter. Returns the result
        and the facts that decided it."""
        detail: dict = {}
        if "all" in node or "any" in node:
            kids = [self._node(child) for child in node.get("all", node.get("any"))]
            combine = all_of if "all" in node else any_of
            result = combine([r for r, _ in kids])
            facts = sorted({f for r, fs in kids if r == result for f in fs})
            detail = {"facts": facts}
        elif "parameter" in node:
            on = self.parameters[node["parameter"]]
            result, facts = self._node(node["when_true"] if on else node["when_false"])
            self._skip(node["when_false"] if on else node["when_true"])
            detail = {"facts": facts}
        elif "constant" in node:
            result, facts = node["constant"], []
        elif "criterion" in node:
            result = self.criteria[node["criterion"]]
            facts = self.nodes.get(next(c["rule"].get("id") for c in self.policy["criteria"]
                                        if c["id"] == node["criterion"]), {}).get("facts", [])
        else:
            detail = self.leaf(node)
            result, facts = detail["result"], detail["deciding_facts"]
        if "id" in node:
            self.nodes[node["id"]] = {"result": result, **detail}
        return result, facts

    def leaf(self, node: dict) -> dict:
        """Section 6: qualifying facts, then the test."""
        eid = node["evidence"]
        et = self.evidence[eid]
        match = et["match"]
        excluded = list(self.excluded.get(eid, []))
        if "derived_from" in match:  # section 5: built from inputs inside the leaf's window
            inputs = [self._window(node, self.items[src]) for src in match["derived_from"]]
            attribute = next(name for name, a in et["attributes"].items() if a.get("derived"))
            built = derive.build(match["function"], attribute, inputs, self.request_date)
            items = []
            for item in built:
                by = self._excluders(item, et)
                if by:
                    excluded += [{"fact": f, "by": by} for f in item.fact_ids]
                else:
                    items.append(item)
            items = self._window(node, items)
        else:
            items = self._window(node, self.items[eid])
        items = [item for item in items if self._where(node, item)]
        result, reason, deciding, values = self._test(node, eid, items)
        return {"evidence": eid, "result": result, "reason": reason,
                "facts": sorted({f for item in items for f in item.fact_ids}),
                "deciding_facts": sorted({f for item in deciding for f in item.fact_ids}),
                "values": [_shown(v) for v in values], "excluded": excluded}

    def _window(self, node: dict, items: list[Item]) -> list[Item]:
        if "within_days" in node:
            limit = node["within_days"]
            items = [item for item in items
                     if item.date and 0 <= (self.request_date - item.date).days <= limit]
        if "since" in node:
            ref = node["since"]
            starts = [to_date(item.value.get(ref["attribute"]))
                      for item in self.items.get(ref["evidence"], [])]
            starts = [s for s in starts if s]
            if starts:
                first = min(starts)
                items = [item for item in items if item.date and item.date >= first]
        return items

    @staticmethod
    def _where(node: dict, item: Item) -> bool:
        """A leaf's where: an attribute the fact does not state fails."""
        for name, test in node.get("where", {}).items():
            value = item.value.get(name)
            if not _known(value) or not compare(value, test):
                return False
        return True

    def _read(self, item: Item, attribute: str, elapsed: bool):
        value = item.value.get(attribute)
        if not _known(value) or not elapsed:
            return value
        day = to_date(value)
        return (self.request_date - day).days if day else None

    def _test(self, node: dict, eid: str, items: list[Item]):
        """Returns (result, reason, deciding items, values tested)."""
        if not items:
            return node.get("if_absent", NOT_MET), "no qualifying fact", [], []
        if "count" in node:
            ok = compare(len(items), node["count"])
            return (MET if ok else NOT_MET), f"{len(items)} qualifying facts", items, [len(items)]
        for key in ("value", "elapsed_days"):
            if key in node:
                spec = node[key]
                elapsed = key == "elapsed_days"
                values = [(item, self._read(item, spec["attribute"], elapsed),
                           item.precision.get(spec["attribute"], 0) if elapsed else 0)
                          for item in items]
                return getattr(self, f"_select_{spec['select']}")(node, eid, values, spec["test"])
        return MET, "a qualifying fact", items, []

    @staticmethod
    def _select_any(node, eid, values, test):
        known = [(i, v) for i, v, _ in values if _known(v)]
        passed = [(i, v) for i, v in known if compare(v, test)]
        if passed:
            return MET, "a value passes", [i for i, _ in passed], [v for _, v in passed]
        if len(known) < len(values):
            return IE, "a fact does not state the value", [i for i, _, _ in values], \
                [v for _, v in known]
        return NOT_MET, "no value passes", [i for i, _ in known], [v for _, v in known]

    @staticmethod
    def _select_all(node, eid, values, test):
        known = [(i, v) for i, v, _ in values if _known(v)]
        failing = [(i, v) for i, v in known if not compare(v, test)]
        if failing:
            return NOT_MET, "a value fails", [i for i, _ in failing], [v for _, v in failing]
        if len(known) < len(values):
            return IE, "a fact does not state the value", [i for i, _, _ in values], \
                [v for _, v in known]
        return MET, "every value passes", [i for i, _ in known], [v for _, v in known]

    @staticmethod
    def _select_most_recent(node, eid, values, test):
        known = [(i, v) for i, v, _ in values if _known(v)]
        if not known:
            return IE, "no fact states the value", [i for i, _, _ in values], []
        latest = max(i.date or date.min for i, _ in known)
        tied = [(i, v) for i, v in known if (i.date or date.min) == latest]  # ties: as any
        passed = [(i, v) for i, v in tied if compare(v, test)]
        if passed:
            return MET, "the most recent value passes", [i for i, _ in passed], \
                sorted({v for _, v in passed}, key=str)
        return NOT_MET, "the most recent value fails", [i for i, _ in tied], \
            sorted({v for _, v in tied}, key=str)

    @staticmethod
    def _groups(values, names: list[str]) -> list[list]:
        """Section 6.4: values grouped by the group_by attributes; an unstated value (or a bilateral
        side) belongs to every group."""
        def fits(key, group):
            return all(a is None or a == b for a, b in zip(key, group))
        keyed = [(tuple(group_value(i.value, n) for n in names), (i, v, p)) for i, v, p in values]
        concrete = sorted({k for k, _ in keyed if None not in k}, key=str)
        if not concrete:
            return [[entry for _, entry in keyed]]
        return [[entry for k, entry in keyed if fits(k, c)] for c in concrete]

    @staticmethod
    def _clusters(known: list[tuple]) -> list[list[tuple]]:
        """Distinct values; numbers within either one's precision (a rounded duration) are one."""
        out: list[list[tuple]] = []
        for entry in sorted(known, key=lambda e: (str(type(e[1])), str(normalize(e[1])))):
            _, v, p = entry
            for cluster in out:
                _, w, q = cluster[0]
                same = (abs(v - w) <= max(p, q)
                        if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (v, w))
                        else normalize(v) == normalize(w))
                if same:
                    cluster.append(entry)
                    break
            else:
                out.append([entry])
        return out

    def _select_each(self, node, eid, values, test):
        """Section 6.4: distinct values per group; competing values are flagged and, if their
        results differ, INSUFFICIENT_EVIDENCE."""
        names = node.get("group_by", [])
        results, reasons = [], []
        for group in self._groups(values, names):
            known = [e for e in group if _known(e[1])]
            clusters = self._clusters(known)
            if len(clusters) > 1:
                key = {n: next((i.value.get(n) for i, _, _ in group if i.value.get(n)), None)
                       for n in names}
                self._flag(node, eid, key or None,
                           sorted({str(_shown(v)) for _, v, _ in known}),
                           [f for i, _, _ in known for f in i.fact_ids])
            if any(v is UNSTATED for _, v, _ in group):
                results.append(IE)
                reasons.append("a source does not state the value")
                continue
            if not clusters:
                results.append(IE)
                reasons.append("no fact states the value")
                continue
            passed = []
            for cluster in clusters:
                outcome = {compare(v, test) for _, v, _ in cluster}
                passed.append(True if outcome == {True} else False if outcome == {False} else None)
            if all(p is True for p in passed):
                results.append(MET)
                reasons.append("every value passes")
            elif all(p is False for p in passed):
                results.append(NOT_MET)
                reasons.append("no value passes")
            else:
                results.append(IE)
                reasons.append("conflicting values" if len(clusters) > 1
                               else "a value is too imprecise to decide")
        result = any_of(results)
        reason = next(r for r, x in zip(reasons, results) if x == result)
        known = [(i, v) for i, v, _ in values if _known(v)]
        distinct = []
        for _, v in known:
            if v not in distinct:
                distinct.append(v)
        return result, reason, [i for i, _ in known] or [i for i, _, _ in values], \
            sorted(distinct, key=str)

    # --- the decision ----------------------------------------------------------------------------

    def run(self) -> dict:
        """Section 8: gates first, then the criteria; every result is reported."""
        policy = self.policy
        for criterion in policy["criteria"]:
            self.criteria[criterion["id"]] = self.node(criterion["rule"])
        gates = {gate["id"]: self.node(gate["rule"]) for gate in policy["gates"]}
        overall = self.node(policy["decision"]["criteria_logic"])
        failed = next((g for g in policy["gates"] if gates[g["id"]] == NOT_MET), None)
        if failed:
            decision, reason = "DENIED", failed["on_fail"]["reason"]
        elif IE in gates.values():
            decision, reason = policy["decision"]["gate_insufficient"], None
        elif overall == MET:
            decision, reason = "APPROVED", None
        elif overall == IE:
            decision, reason = "NEEDS_INFO", None
        else:
            decision, reason = "DENIED", policy["decision"]["criteria_not_met_reason"]
        return {
            "policy_id": policy["policy_id"], "policy_version": policy["version"],
            "request_date": self.request_date.isoformat(), "parameters": self.parameters,
            "decision": decision, "denial_reason": reason, "gates": gates,
            "criteria": self.criteria, "criteria_logic": overall, "nodes": self.nodes,
            "flags": sorted(self.flags), "conflicts": self.conflicts, "ignored_facts": self.ignored,
        }


def evaluate(policy: dict, facts: list[dict], request_date, chart: dict | None = None,
             parameters: dict | None = None, request_order: str | None = None) -> dict:
    """Evaluate one case: the decision, every gate / criterion / node result and the flags.
    request_order: the order under review (its resource id or fact id) when the chart has several."""
    return Evaluation(policy, facts, request_date, chart, parameters, request_order).run()
