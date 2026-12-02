"""Injected-error tests (eval/redteam): the injectors, their independence from the verifier, the
committed base cases, and the one catch rate the README quotes (recomputed from committed files)."""

from __future__ import annotations

import ast
import glob
import json
import re
from pathlib import Path

import pytest

from eval.redteam import inject, sources
from eval.redteam.run import main, render, score, verify

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "eval" / "redteam" / "cases"
CASE = CASES / "handmade-c9.json"


def base():
    return json.loads(CASE.read_text(encoding="utf-8"))


def committed_cases():
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(CASES.glob("*.json"))]


@pytest.mark.parametrize("path", sorted(CASES.glob("*.json")), ids=lambda p: p.stem)
def test_every_committed_base_case_passes_unchanged(path):
    assert verify(json.loads(path.read_text(encoding="utf-8"))).passed


def test_every_injector_plants_at_least_one_error():
    kinds = {m.error_type for c in committed_cases() for m in inject.mutants(c)}
    assert kinds == set(inject.LAYER)


def test_each_mutant_changes_exactly_one_thing():
    b = base()
    for m in inject.mutants(b):
        changed_letter = m.case["letter"] != b["letter"]
        changed_facts = m.case["facts"] != b["facts"]
        assert changed_letter != changed_facts, m.change


def test_mutants_are_deterministic():
    a = [(m.error_type, m.change) for m in inject.mutants(base())]
    assert a == [(m.error_type, m.change) for m in inject.mutants(base())]


def test_a_base_letter_that_fails_is_refused():
    b = base()
    b["letter"] = b["letter"].replace("is 7/10 now [F4]", "is 8/10 now [F4]")
    with pytest.raises(ValueError, match="must pass verification first"):
        score([b])


def test_cli_writes_a_json_report(tmp_path, capsys):
    out = tmp_path / "report.json"
    assert main([str(CASE), "--json", str(out), "--misses"]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["overall"]["total"] == len(report["rows"])
    assert "Deterministic verifier: caught" in capsys.readouterr().out


def test_report_lists_misses():
    report = score([base()])
    text = render(report, show_misses=True)
    assert "Missed:" in text and "overstatement" in text


# --- the README's number is what the committed code and cases give ------------------------------

def test_the_readme_quotes_the_catch_rate_of_the_committed_cases():
    readme = (ROOT / "eval" / "redteam" / "README.md").read_text(encoding="utf-8")
    m = re.search(r"(\d+)/(\d+) caught \(\d+%\); code layer (\d+)/(\d+) \(\d+%\), llm layer "
                  r"(\d+)/(\d+)", readme)
    assert m, "the README must quote one result line"
    report = score(committed_cases())
    got = (report["overall"]["caught"], report["overall"]["total"],
           report["by_layer"]["code"]["caught"], report["by_layer"]["code"]["total"],
           report["by_layer"]["llm"]["caught"], report["by_layer"]["llm"]["total"])
    assert tuple(int(x) for x in m.groups()) == got, f"README is stale: the code gives {got}"


# --- the layer comes from what the injector breaks, not from the verifier -------------------------

def test_the_layer_is_fixed_by_the_error_type():
    for m in inject.mutants(base()):
        assert m.layer == inject.LAYER[m.error_type]
    assert {k for k, v in inject.LAYER.items() if v == "llm"} == {"meaning_flip", "overstatement"}


@pytest.mark.parametrize("module", ["inject.py", "sources.py"])
def test_the_injector_imports_nothing_from_the_verifier(module):
    tree = ast.parse((ROOT / "eval" / "redteam" / module).read_text(encoding="utf-8"))
    names = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    names += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not [n for n in names if n.startswith("agent")], names


# --- independent sources --------------------------------------------------------------------------

def test_drugs_come_from_rxnorm_and_the_policy():
    rxnorm = sources.rxnorm_drugs()
    assert rxnorm and set(rxnorm) <= set(sources.drugs())
    assert set(sources.POLICY_DRUGS) <= set(sources.drugs())


def test_frozen_copies_match_the_policy_file():
    if not sources.POLICY.exists():
        pytest.skip("the policy encoding is not on this branch yet")
    types = json.loads(sources.POLICY.read_text(encoding="utf-8"))["evidence_types"]
    for kind, (_, terms) in sources.FINDINGS.items():
        assert kind in types, kind
        policy_terms = types[kind]["match"].get("terms_any")
        if policy_terms is not None:
            assert tuple(policy_terms) == terms, kind
    policy_drugs = {t for k in ("medication_trial", "immunosuppressant_medication")
                    for t in types[k]["match"]["terms_any"]}
    assert set(sources.POLICY_DRUGS) <= policy_drugs


def test_a_finding_the_cited_quote_supports_is_not_planted():
    b = base()
    kinds = {m.change.split(")")[0].removeprefix("added (") for m in inject.mutants(b)
             if m.error_type == "fabricated_finding"}
    # the first claim line cites F1 ("radiating to both legs"): nothing in it names these findings
    assert {"spasticity", "clonus", "cancer_history"} <= kinds
    b["facts"][0]["quote"] += " with clonus"
    kinds = {m.change.split(")")[0].removeprefix("added (") for m in inject.mutants(b)
             if m.error_type == "fabricated_finding"}
    assert "clonus" not in kinds


def test_a_drug_swap_never_uses_a_drug_the_cited_quote_names():
    for c in committed_cases():
        facts = {f["fact_id"]: f for f in c["facts"]}
        for m in inject.mutants(c):
            if m.error_type == "drug_swap":
                line = next(x for x in m.case["letter"].splitlines()
                            if x not in c["letter"].splitlines())
                new = m.change.split(" -> ")[1].lower()
                assert new not in inject._cited_text(line, facts), m.change


# --- the injectors themselves ---------------------------------------------------------------------

def test_date_shift_never_shifts_a_score():
    # the line 'pain was 6/10 on 04/22/26 [F11]' must have its date shifted, never the score
    changes = [m.change for m in inject.mutants(base()) if m.error_type == "date_shift"]
    assert changes and not any(c.startswith(("6/10", "7/10")) for c in changes), changes
    assert "04/22/26 -> 05/01/26" in changes


def test_spine_levels_and_spelled_out_numbers():
    changes = {m.error_type: m.change for m in inject.mutants(base())}
    assert changes["spine_level"] == "L3 -> L2"
    assert changes["number_words"] == "15 mg -> sixteen mg"


# --- the committed real cases are what their provenance says ---------------------------------------

@pytest.mark.parametrize("case", ["mri-0001", "mri-0107"])
def test_real_base_cases_use_the_committed_notes(case):
    c = json.loads((CASES / f"{case}.json").read_text(encoding="utf-8"))
    docs = {}
    for ev in glob.glob(str(ROOT / "data" / "notes" / case / "note-*.evidence.json")):
        meta = json.loads(Path(ev).read_text(encoding="utf-8"))
        doc_id = "DocumentReference/" + meta["slot"]["docref"].rsplit(":", 1)[-1]
        docs[doc_id] = Path(ev.replace(".evidence.json", ".txt")).read_text(encoding="utf-8")
    assert c["documents"] == docs
    assert "210d2b4" in c["note"]
