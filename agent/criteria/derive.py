"""Derived evidence (docs/design/policy-semantics.md section 5): values the engine computes for one
leaf from other evidence types, with the function the policy names (`derived_match.function`).
Every choice breaks ties the same way whatever the order of the facts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


class _Unstated:
    """A value a source has but does not state ("did some PT"): a select each test on it is
    INSUFFICIENT_EVIDENCE (ADR 0009)."""

    def __repr__(self) -> str:
        return "UNSTATED"


UNSTATED = _Unstated()


@dataclass
class Item:
    """One piece of evidence of one evidence type: a sorted fact, a chart value or a derived value."""

    value: dict
    date: date | None
    fact_ids: list[str] = field(default_factory=list)
    fact_type: str | None = None
    source: str | None = None  # note, resource, chart or derived
    doc_id: str | None = None
    precision: dict = field(default_factory=dict)  # attribute -> +/- days of a duration-derived date


def _ids(items) -> list[str]:
    return sorted({fid for item in items for fid in item.fact_ids})


def _count(item: Item) -> int | None:
    count = item.value.get("count")
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        return None
    return int(count) if float(count).is_integer() and count >= 0 else None


def _day(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value[:10]) if isinstance(value, str) else None
    except ValueError:
        return None


def _treatment_end(item: Item, request_date: date) -> date:
    """The last day an input shows treatment: a stated end (never before its start or after the
    request date), else its date. An open prescription ("active", no end) is not taken to run to
    the request date: in the structured chart that is usually an unrelated standing prescription."""
    end = _day(item.value.get("end"))
    return min(max(end, item.date), request_date) if end else item.date


def _undated_course(item: Item) -> bool:
    """A course mentioned in a note without a date of its own ("PT x5, completed" in a later
    office note): it is placed on its note's date, which is not when the treatment happened."""
    return item.fact_type == "rehab_course" and item.source == "note" \
        and _day(item.value.get("date")) is None


def treatment_span(attribute: str, inputs: list[list[Item]], request_date: date,
                   window_start: date | None = None) -> list[Item]:
    """Days from the earliest dated input (from window_start at the earliest) to the latest end of
    treatment (_treatment_end), so a course that stopped weeks before the request counts only its
    own length. An undated course mention places no treatment."""
    items = [item for group in inputs for item in group if item.date and not _undated_course(item)
             and item.value.get("placed") != "note_date"]  # its real dates are unknown
    if not items:
        return []
    start = min(item.date for item in items)
    if window_start:
        start = max(start, window_start)
    end = max(_treatment_end(item, request_date) for item in items)
    return [Item({attribute: max((end - start).days, 0)}, request_date, _ids(items),
                 source="derived")]


def visit_count_by_source(attribute: str, inputs: list[list[Item]],
                          request_date: date, window_start: date | None = None) -> list[Item]:
    """One structured and one notes visit count. Inputs: visits, courses, discharge summaries. A
    course mentioned without a date of its own ("PT x5, completed" in a later office note) sits on
    its note's date, so it is used only when a dated visit puts the course inside the window."""
    visits, courses, summaries = inputs
    summary_docs = {item.doc_id for item in summaries if item.doc_id}
    if not any(item.date for item in visits):
        courses = [item for item in courses if not _undated_course(item)]
        summaries = [item for item in summaries if not _undated_course(item)]
    out = []
    structured = [item for item in visits if item.source == "resource" and item.date]
    if structured:
        out.append(Item({attribute: len({item.date for item in structured}), "source": "fhir"},
                        request_date, _ids(structured), source="derived"))
    noted = [item for item in [*courses, *visits, *summaries] if item.source == "note"]
    counted = [item for item in noted if _count(item) is not None]
    from_summary = [item for item in counted if item.doc_id in summary_docs]
    note_visit_days = {item.date for item in visits if item.source == "note" and item.date}
    if from_summary:
        # The therapist's own discharge summary settles a lower count in another note.
        chosen = max(from_summary, key=lambda item: (item.date or date.min, _count(item)))
        out.append(Item({attribute: _count(chosen), "source": "notes"}, request_date,
                        chosen.fact_ids, source="derived"))
    elif counted:
        # A running count "visit 2" then "completed 6" gives 6.
        chosen = max(counted, key=lambda item: (_count(item), item.date or date.min))
        out.append(Item({attribute: _count(chosen), "source": "notes"}, request_date,
                        chosen.fact_ids, source="derived"))
    elif note_visit_days and not structured:
        # Care documented only in notes: count the visits the notes date.
        dated = [item for item in visits if item.source == "note" and item.date]
        out.append(Item({attribute: len(note_visit_days), "source": "notes"}, request_date,
                        _ids(dated), source="derived"))
    elif any(item.source == "note" for item in courses):
        out.append(Item({attribute: UNSTATED, "source": "notes"}, request_date,
                        _ids(item for item in courses if item.source == "note"), source="derived"))
    return out


def percent_change(attribute: str, inputs: list[list[Item]], request_date: date,
                   window_start: date | None = None) -> list[Item]:
    """Change from the earliest to the latest number in one unit (the unit with most values), dated
    on the latest."""
    (measures,) = inputs
    by_unit: dict[str, list[Item]] = {}
    for item in measures:
        number = item.value.get("number")
        if isinstance(number, (int, float)) and not isinstance(number, bool) and item.date:
            by_unit.setdefault(str(item.value.get("unit") or "").strip().lower(), []).append(item)
    groups = {unit: group for unit, group in by_unit.items() if len(group) >= 2}
    if not groups:
        return []
    unit = max(groups, key=lambda u: (len(groups[u]), u))
    group = sorted(groups[unit], key=lambda item: (item.date, item.value["number"]))
    first, last = group[0].value["number"], group[-1].value["number"]
    if not first:
        return []
    return [Item({attribute: round((last - first) / first * 100, 2)}, group[-1].date, _ids(group),
                 source="derived")]


FUNCTIONS = {"treatment_span": treatment_span,
             "visit_count_by_source": visit_count_by_source, "percent_change": percent_change}


def build(function: str, attribute: str, inputs: list[list[Item]], request_date: date,
          window_start: date | None = None) -> list[Item]:
    """window_start: the leaf's within_days window start (treatment_span starts no earlier)."""
    return FUNCTIONS[function](attribute, inputs, request_date, window_start)
