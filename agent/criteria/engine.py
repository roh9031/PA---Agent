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

import itertools
from datetime import date, datetime, timedelta

from agent.criteria import derive
from agent.criteria.derive import UNSTATED, Item
from agent.criteria.match import compare, match_fact, normalize

MET, NOT_MET, IE = "MET", "NOT_MET", "INSUFFICIENT_EVIDENCE"
ORDERING = ("gt", "gte", "lt", "lte")
# The group of values that do not state a group_unstated_apart attribute (section 6.4).
UNNAMED = "(not stated)"
# Side values that cover every side (section 6.4).
BILATERAL = {"bilateral", "bilaterally", "both", "both sides", "b/l", "bilat", "bil"}
IMPRECISE = "a value is too imprecise to decide"
ONSET, ONSET_DATE = "symptom_onset", "onset_date"  # section 9
UNIT_DAYS = {**dict.fromkeys(("d", "day", "days"), 1),
             **dict.fromkeys(("w", "wk", "wks", "week", "weeks"), 7),
             **dict.fromkeys(("mo", "mos", "month", "months"), 30),
             **dict.fromkeys(("y", "yr", "yrs", "year", "years"), 365)}
# Half a unit, rounded: "3 months" is 90 +/- 15 days, so a stated 98 days is the same value.
UNIT_PRECISION = {1: 0, 7: 3, 30: 15, 365: 182}
MAX_DAYS = 365 * 150


def to_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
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


def latest_quote_date(value: dict) -> date | None:
    """Section 2: the latest date the fact's quote states (the extractor's value.quote_dates)."""
    days = [to_date(d) for d in value.get("quote_dates") or [] if isinstance(d, str)]
    return max((d for d in days if d), default=None)


def ref_key(value) -> str | None:
    """Section 1: one resource named any way: "ServiceRequest/abc", "abc", "urn:uuid:abc" and a
    server URL ".../ServiceRequest/abc/_history/2" all name abc."""
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip()
    if v.lower().startswith("urn:uuid:"):
        v = v[len("urn:uuid:"):]
    return v.split("/_history/")[0].rstrip("/").rsplit("/", 1)[-1].lower() or None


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
    if not isinstance(v, (str, int, float, bool)):  # a list or object is read as its text
        v = None if v is None else str(v)
    if v is None or (name == "side" and normalize(v) in BILATERAL):
        return None
    return str(v).strip().lower().split()[0] if isinstance(v, str) and v.strip() else v


def _shown(value):
    return "not stated" if value is UNSTATED else value.isoformat() if isinstance(value, date) else value


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def verdict(value, precision: int, test: dict) -> bool | None:
    """Section 6.3: whether a value passes the test. A rounded value (a duration with a precision,
    section 2) passes or fails only if its whole range does; None when the range straddles the test
    ("6 weeks", 42 +/- 3 days, against more than 42 days)."""
    if not precision or not _is_number(value):
        return compare(value, test)
    low, high = value - precision, value + precision
    points = {low, value, high} | {t + d for op, t in test.items() if op in ORDERING and _is_number(t)
                                   for d in (-1, 0, 1) if low <= t + d <= high}
    results = {compare(x, test) for x in points}
    return results.pop() if len(results) == 1 else None


def verdicts(values: list[tuple], test: dict) -> list[tuple]:
    """(item, value, precision, verdict) for each value; an unknown value's verdict is None. A
    rounded value whose range straddles the test takes the verdict of the exact values within its
    precision when they agree: they are the same value (section 6.4), and the exact one decides."""
    exact = [v for _, v, p in values if _known(v) and not p and _is_number(v)]
    out = []
    for item, v, p in values:
        ok = verdict(v, p, test) if _known(v) else None
        if ok is None and _known(v) and p:
            near = {compare(w, test) for w in exact if abs(v - w) <= p}
            ok = near.pop() if len(near) == 1 else None
        out.append((item, v, p, ok))
    return out


class Evaluation:
    def __init__(self, policy: dict, facts: list[dict], request_date, chart: dict | None = None,
                 parameters: dict | None = None, request_order: str | None = None,
                 coverage: list[dict] | None = None):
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
        self.order_matched = False
        self.at_note_date = set(policy["evaluation"].get("historical_at_note_date", []))
        # Section 6.2: fact kinds the extractor could not search fully (coverage "incomplete").
        self.incomplete = {c.get("kind") for c in coverage or []
                           if isinstance(c, dict) and c.get("status") == "incomplete"} - {None}
        self.flags: list[str] = []
        self.conflicts: list[dict] = []
        self.ignored: list[dict] = []
        self.excluded: dict[str, list[dict]] = {}
        self.nodes: dict[str, dict] = {}
        self.criteria: dict[str, str] = {}
        self.items = self._sort(facts, chart or {})
        self._corroborate()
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
            fid = str(fact.get("fact_id") or f"F{n}")
            source = fact.get("source") if isinstance(fact.get("source"), dict) else {}
            if self.request_order and fact["type"] == "order":
                if self.request_order != fid and ref_key(self.request_order) != ref_key(
                        source.get("resource_id")):
                    continue  # another order in the chart, not the one under review
                self.order_matched = True
            after = False
            for eid, et in self.evidence.items():
                value = match_fact(fact, et, self.policy)
                if value is None:
                    continue
                precision = {}
                stated = dict(value)  # the fact's own dates, before a derived attribute named date
                for name, attr in et.get("attributes", {}).items():
                    if attr.get("derived") and attr["type"] == "date":
                        derived, precision[name] = duration_date(value)
                        value[name] = derived if derived and derived <= self.request_date else None
                day = fact_date(stated)
                if value.get("temporality") == "historical" and not to_date(stated.get("date")):
                    # A historical fact is placed only by a date it states, never by its note's date:
                    # a stated duration, else the latest date its quote states.
                    day = (next((value[a] for a in precision if value.get(a)), None)
                           or latest_quote_date(stated))
                    if day is None and eid in self.at_note_date:
                        # Undated: on or before its note; this policy places it there.
                        day = to_date(stated.get("date_of_note"))
                        value["placed"] = "note_date"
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

    def _corroborate(self):
        """Section 4: a structured fact of a type with corroborated_by counts only when a note fact
        of the named types names the same thing (a drug by its first word): the structured chart
        lists every prescription, and only the ones the notes tie to this episode are its care."""
        for eid, et in self.evidence.items():
            rule = et.get("corroborated_by")
            if not rule:
                continue
            attr = rule["attribute"]
            named = {group_value(item.value, attr) for src in rule["evidence"]
                     for item in self.items.get(src, []) if item.source == "note"} - {None}
            keep = []
            for item in self.items[eid]:
                if item.source != "resource" or group_value(item.value, attr) in named:
                    keep.append(item)
                else:
                    self.excluded.setdefault(eid, []).extend(
                        {"fact": f, "by": ["no note names it"]} for f in item.fact_ids)
            self.items[eid] = keep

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
              resolved: bool = False, flag: str | None = None):
        """Section 6.4: the flag is the leaf's conflict_flag (or the one given, e.g. its
        unstated_flag); the details go beside it."""
        flag = flag or leaf.get("conflict_flag", f"conflicting_evidence:{eid}")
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

    def _unread(self, eid: str) -> bool:
        """Section 6.2: the evidence reads a fact kind the extractor did not search fully."""
        if not self.incomplete:
            return False
        match = self.evidence[eid]["match"]
        kinds = set(match.get("fact_types", []))
        for src in match.get("derived_from", []):
            kinds |= set(self.evidence[src]["match"].get("fact_types", []))
        return bool(kinds & self.incomplete)

    def leaf(self, node: dict) -> dict:
        """Section 6: qualifying facts, then the test."""
        eid = node["evidence"]
        et = self.evidence[eid]
        match = et["match"]
        excluded = list(self.excluded.get(eid, []))
        if "derived_from" in match:  # section 5: built from inputs inside the leaf's window
            inputs = [self._window(node, self.items[src]) for src in match["derived_from"]]
            attribute = next(name for name, a in et["attributes"].items() if a.get("derived"))
            window_start = (self.request_date - timedelta(days=node["within_days"])
                            if "within_days" in node else None)
            built = derive.build(match["function"], attribute, inputs, self.request_date,
                                 window_start)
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
        if not items and self._unread(eid):
            return {"evidence": eid, "result": IE,
                    "reason": "not every note was read (extraction coverage incomplete)",
                    "facts": [], "deciding_facts": [], "values": [], "excluded": excluded}
        result, reason, deciding, values = self._test(node, eid, items)
        return {"evidence": eid, "result": result, "reason": reason,
                "facts": sorted({f for item in items for f in item.fact_ids}),
                "deciding_facts": sorted({f for item in deciding for f in item.fact_ids}),
                "values": [_shown(v) for v in values], "excluded": excluded}

    def _last_day(self, item: Item) -> date:
        """The last day a fact shows: its stated end (a medication taken until then), else its date."""
        end = to_date(item.value.get("end"))
        return min(max(end, item.date), self.request_date) if end else item.date

    def _window(self, node: dict, items: list[Item]) -> list[Item]:
        if "within_days" in node:
            # Section 6.1: a fact counts if it falls in the window, or (a medication with an end)
            # was still going on inside it.
            limit = node["within_days"]
            items = [item for item in items
                     if item.date and 0 <= (self.request_date - item.date).days
                     and (self.request_date - self._last_day(item)).days <= limit]
        if "since" in node:
            ref = node["since"]
            # Section 6.1: from the earliest reading of the onset ("3 months" is 90 +/- 15 days).
            starts = [to_date(item.value.get(ref["attribute"])) for item in
                      self.items.get(ref["evidence"], [])]
            starts = [s - timedelta(days=item.precision.get(ref["attribute"], 0))
                      for s, item in zip(starts, self.items.get(ref["evidence"], [])) if s]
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
        known = [(i, v, ok) for i, v, _, ok in verdicts(values, test) if _known(v)]
        passed = [(i, v) for i, v, ok in known if ok is True]
        if passed:
            return MET, "a value passes", [i for i, _ in passed], [v for _, v in passed]
        if len(known) < len(values):
            return IE, "a fact does not state the value", [i for i, _, _ in values], \
                [v for _, v, _ in known]
        if any(ok is None for _, _, ok in known):
            return IE, IMPRECISE, [i for i, _, ok in known if ok is None], [v for _, v, _ in known]
        return NOT_MET, "no value passes", [i for i, _, _ in known], [v for _, v, _ in known]

    @staticmethod
    def _select_all(node, eid, values, test):
        known = [(i, v, ok) for i, v, _, ok in verdicts(values, test) if _known(v)]
        failing = [(i, v) for i, v, ok in known if ok is False]
        if failing:
            return NOT_MET, "a value fails", [i for i, _ in failing], [v for _, v in failing]
        if len(known) < len(values):
            return IE, "a fact does not state the value", [i for i, _, _ in values], \
                [v for _, v, _ in known]
        if any(ok is None for _, _, ok in known):
            return IE, IMPRECISE, [i for i, _, ok in known if ok is None], [v for _, v, _ in known]
        return MET, "every value passes", [i for i, _, _ in known], [v for _, v, _ in known]

    @staticmethod
    def _select_most_recent(node, eid, values, test):
        known = [(i, v, ok) for i, v, _, ok in verdicts(values, test) if _known(v)]
        if not known:
            return IE, "no fact states the value", [i for i, _, _ in values], []
        latest = max(i.date or date.min for i, _, _ in known)
        tied = [(i, v, ok) for i, v, ok in known if (i.date or date.min) == latest]  # ties: as any
        passed = [(i, v) for i, v, ok in tied if ok is True]
        if passed:
            return MET, "the most recent value passes", [i for i, _ in passed], \
                sorted({v for _, v in passed}, key=str)
        if any(ok is None for _, _, ok in tied):
            return IE, IMPRECISE, [i for i, _, ok in tied if ok is None], \
                sorted({v for _, v, _ in tied}, key=str)
        return NOT_MET, "the most recent value fails", [i for i, _, _ in tied], \
            sorted({v for _, v, _ in tied}, key=str)

    @staticmethod
    def _groups(values, names: list[str], apart=()) -> list[list]:
        """Section 6.4: values grouped by the group_by attributes; an unstated value (or a bilateral
        side) belongs to every group, except for an attribute in `apart`, where the values that do
        not state it form a group of their own (a response naming no drug is about no drug in
        particular, so it competes with none)."""
        def fits(key, group):  # agree wherever both state the attribute
            return all(a is None or b is None or a == b for a, b in zip(key, group))

        def key_of(item):
            return tuple(UNNAMED if (n in apart and group_value(item.value, n) is None)
                         else group_value(item.value, n) for n in names)
        keyed = [(key_of(i), (i, v, p)) for i, v, p in values]
        # One group per combination of stated values (left + urgency, left + retention), holding
        # every value that agrees with it; a group inside another adds nothing.
        per_name = [sorted({k[n] for k, _ in keyed if k[n] is not None}, key=str) or [None]
                    for n in range(len(names))]
        cells = sorted(itertools.product(*per_name), key=str)
        members = [frozenset(n for n, (k, _) in enumerate(keyed) if fits(k, cell)) for cell in cells]
        kept = [m for i, m in enumerate(members)
                if m and not any(m < o or (m == o and j < i) for j, o in enumerate(members))]
        return [[keyed[n][1] for n in sorted(m)] for m in kept]

    @staticmethod
    def _clusters(known: list[tuple]) -> list[list[tuple]]:
        """Section 6.4: distinct values. Each distinct exact number is one value; a rounded number
        joins the nearest exact value within its precision, else the rounded values within each
        other's precision form one. Other values compare as text. The same in any input order."""
        numbers = sorted((e for e in known if _is_number(e[1])), key=lambda e: (e[1], e[2]))
        exact = sorted({e[1] for e in numbers if not e[2]})
        out: dict = {("exact", v): [] for v in exact}
        loose: list[list[tuple]] = []
        for entry in numbers:
            _, v, p = entry
            if not p:
                out[("exact", v)].append(entry)
                continue
            near = [w for w in exact if abs(v - w) <= p]
            if near:
                out[("exact", min(near, key=lambda w: (abs(v - w), w)))].append(entry)
            elif loose and any(abs(v - w) <= max(p, q) for _, w, q in loose[-1]):
                loose[-1].append(entry)
            else:
                loose.append([entry])
        texts: dict = {}
        for entry in known:
            if not _is_number(entry[1]):
                texts.setdefault(str(normalize(entry[1])), []).append(entry)
        return [*out.values(), *loose, *(texts[k] for k in sorted(texts))]

    def _select_each(self, node, eid, values, test):
        """Section 6.4: distinct values per group; competing values are flagged and, if their
        results differ, INSUFFICIENT_EVIDENCE."""
        names = node.get("group_by", [])
        results, reasons = [], []
        for group in self._groups(values, names, node.get("group_unstated_apart", ())):
            known = [e for e in group if _known(e[1])]
            clusters = self._clusters(known)
            key = {n: next((i.value.get(n) for i, _, _ in group if i.value.get(n)), None)
                   for n in names}
            if len(clusters) > 1:
                self._flag(node, eid, key or None,
                           sorted({str(_shown(v)) for _, v, _ in known}),
                           [f for i, _, _ in known for f in i.fact_ids])
            if any(v is UNSTATED for _, v, _ in group):
                if "unstated_flag" in node:
                    self._flag(node, eid, key or None,
                               sorted({str(_shown(v)) for _, v, _ in group}, key=str),
                               [f for i, _, _ in group for f in i.fact_ids],
                               flag=node["unstated_flag"])
                results.append(IE)
                reasons.append("a source does not state the value")
                continue
            if not clusters:
                results.append(IE)
                reasons.append("no fact states the value")
                continue
            # Verdicts over the whole group, so an exact value settles a rounded one in its cluster.
            judged = {id(entry): ok for entry, (*_, ok) in zip(known, verdicts(known, test))}
            passed = []
            for cluster in clusters:
                outcome = {judged[id(entry)] for entry in cluster}
                passed.append(True if outcome == {True} else False if outcome == {False} else None)
            if all(p is True for p in passed):
                results.append(MET)
                reasons.append("every value passes")
            elif all(p is False for p in passed):
                results.append(NOT_MET)
                reasons.append("no value passes")
            else:
                results.append(IE)
                reasons.append("conflicting values" if len(clusters) > 1 else IMPRECISE)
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
            **({"request_order": {"value": self.request_order, "matched": self.order_matched}}
               if self.request_order else {}),
            **({"coverage_incomplete": sorted(self.incomplete)} if self.incomplete else {}),
        }


def evaluate(policy: dict, facts: list[dict], request_date, chart: dict | None = None,
             parameters: dict | None = None, request_order: str | None = None,
             coverage: list[dict] | None = None) -> dict:
    """Evaluate one case: the decision, every gate / criterion / node result and the flags.
    request_order: the order under review (its resource id in any form, or its fact id) when the
    chart has several; the result says whether it matched. coverage: the extraction result's
    coverage list; a kind marked "incomplete" turns a leaf that finds nothing into
    INSUFFICIENT_EVIDENCE instead of NOT_MET."""
    return Evaluation(policy, facts, request_date, chart, parameters, request_order,
                      coverage).run()


def evaluate_extraction(policy: dict, extraction: dict, request_date, chart: dict | None = None,
                        parameters: dict | None = None, request_order: str | None = None) -> dict:
    """Evaluate one extraction result as the extractor returns it (schemas/extraction_result
    .schema.json): its facts, its coverage (section 6.2) and its as_of, the day its evidence window
    ended, reported as evidence_as_of. The chart fields (Patient.birthDate) come from the chart,
    not the extraction result; pass the submission date to the extractor so as_of is that day."""
    result = evaluate(policy, extraction.get("facts") or [], request_date, chart, parameters,
                      request_order, extraction.get("coverage"))
    as_of = to_date(extraction.get("as_of"))
    result["evidence_as_of"] = as_of.isoformat() if as_of else None
    return result
