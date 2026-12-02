"""Injected-error tests (eval/redteam): the deterministic verifier must catch every error that is
its job, on the committed base case. LLM-layer errors are measured, not required here."""

from __future__ import annotations

import json
from pathlib import Path

from eval.redteam import inject
from eval.redteam.run import main, render, score, verify

CASE = Path(__file__).resolve().parents[1] / "eval" / "redteam" / "cases" / "handmade-c9.json"


def base():
    return json.loads(CASE.read_text(encoding="utf-8"))


def test_base_case_passes_unchanged():
    assert verify(base()).passed


def test_every_injector_plants_at_least_one_error():
    kinds = {m.error_type for m in inject.mutants(base())}
    assert kinds >= {"number_change", "date_shift", "drug_swap", "meaning_flip", "overstatement",
                     "fabricated_finding", "uncited_claim", "tag_removed", "unknown_tag",
                     "wrong_citation", "family_as_patient", "plan_as_done", "false_absence",
                     "criterion_not_met_argued", "criterion_dropped", "quote_tampered"}


def test_each_mutant_changes_exactly_one_thing():
    b = base()
    for m in inject.mutants(b):
        changed_letter = m.case["letter"] != b["letter"]
        changed_facts = m.case["facts"] != b["facts"]
        assert changed_letter != changed_facts, m.change


def test_mutants_are_deterministic():
    a = [(m.error_type, m.change) for m in inject.mutants(base())]
    assert a == [(m.error_type, m.change) for m in inject.mutants(base())]


def test_the_verifier_catches_every_code_layer_error():
    report = score([base()])
    missed = [r for r in report["misses"] if r["layer"] == "code"]
    assert not missed, missed
    assert report["by_layer"]["code"]["rate"] == 1.0


def test_report_lists_llm_layer_misses():
    report = score([base()])
    assert report["by_layer"]["llm"]["total"] > 0
    assert all(r["layer"] == "llm" for r in report["misses"])
    text = render(report, show_misses=True)
    assert "Missed:" in text and "overstatement" in text


def test_a_base_letter_that_fails_is_refused():
    b = base()
    b["letter"] = b["letter"].replace("is 7/10 now [F4]", "is 8/10 now [F4]")
    try:
        score([b])
    except ValueError as e:
        assert "must pass verification first" in str(e)
    else:
        raise AssertionError("a failing base letter was scored")


def test_cli_writes_a_json_report(tmp_path, capsys):
    out = tmp_path / "report.json"
    assert main([str(CASE), "--json", str(out), "--misses"]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["overall"]["total"] == len(report["rows"])
    assert "Deterministic verifier: caught" in capsys.readouterr().out


# --- second review: the injectors themselves -----------------------------------------------------

def test_date_shift_never_shifts_a_score():
    # the line 'pain was 6/10 on 04/22/26 [F11]' must have its date shifted, never the score
    changes = [m.change for m in inject.mutants(base()) if m.error_type == "date_shift"]
    assert changes and not any(c.startswith(("6/10", "7/10")) for c in changes), changes
    assert "04/22/26 -> 05/01/26" in changes


def test_wrong_citation_counts_polarity_as_detectable():
    # a sentence re-pointed at a denied, family or planned fact is caught by the polarity check,
    # so it is the deterministic verifier's job, not the LLM's
    rows = {m.change: m.layer for m in inject.mutants(base()) if m.error_type == "wrong_citation"}
    assert rows["['F7'] -> ['F8']"] == "code"
    report = score([base()])
    assert all(r["caught"] for r in report["rows"] if r["layer"] == "code")
