"""The policy engine on the 16 dev cases, fed the facts a correct extractor would emit
(data/engine_oracle/, built by scripts/build_engine_oracle.py from the extractor's own structured
path and the notes' gold evidence). Every decision, denial reason, gate, criterion, C1 part and
conflict flag must equal the answer key (each spec's `expected`).

This is an upper bound: it tests the rulebook and the engine, not the extractor. Dev cases only. The
engine reads no spec; only this test does, to compare. The fixtures are local data (gitignored: part
of each comes from the built bundles), so this test skips when they have not been built, as in CI."""

import copy
import json
import pathlib

import pytest

from agent.criteria.engine import IE, MET, NOT_MET, evaluate

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURE_DIR = ROOT / "data" / "engine_oracle"
FIXTURES = sorted(FIXTURE_DIR.glob("mri-*.json"))
POLICY = json.loads((ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json")
                    .read_text(encoding="utf-8"))
C1_PARTS = {"duration": "C1.duration", "failed_to_improve": "C1.failed_to_improve",
            "treatment_6_weeks": "C1.treatment_6_weeks", "1a_rehab": "C1.a", "1b_evaluation": "C1.b",
            "1c_medication": "C1.c", "1d_function": "C1.d"}

pytestmark = pytest.mark.skipif(
    not FIXTURES, reason="no dev-case fixtures in data/engine_oracle/ "
                         "(local data; build them with scripts/build_engine_oracle.py)")


def load(case_id):
    fixture = json.loads((FIXTURE_DIR / f"{case_id}.json").read_text(encoding="utf-8"))
    expected = json.loads((ROOT / "data" / "scenarios" / f"{case_id}.json")
                          .read_text(encoding="utf-8"))["expected"]
    return fixture, expected


def run(fixture, **parameters):
    return evaluate(POLICY, fixture["facts"], fixture["request_date"], chart=fixture["chart"],
                    parameters=parameters or None)


def test_every_dev_case_with_notes_has_a_fixture():
    noted = {p.name for p in (ROOT / "data" / "notes").glob("mri-*") if p.is_dir()}
    dev = {n for n in noted
           if json.loads((ROOT / "data" / "scenarios" / f"{n}.json").read_text())["split"] == "dev"}
    assert {p.stem for p in FIXTURES} == dev


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_engine_agrees_with_the_answer_key(path):
    fixture, expected = load(path.stem)
    result = run(fixture, **expected["config"])
    assert result["decision"] == expected["expected_decision"]
    assert result["denial_reason"] == expected["denial_reason"]
    assert result["criteria"] == expected["criteria_results"]
    assert {"age": result["gates"]["G1_age"], "orderer": result["gates"]["G2_orderer"]} == \
        expected["gates"]
    assert {k: result["nodes"][n]["result"] for k, n in C1_PARTS.items()} == \
        expected["c1_components"]
    # The answer key may name the course, trial or finding after the flag (":0"); the engine cannot
    # know the spec's numbering and reports those details in result["conflicts"] instead.
    assert set(result["flags"]) == {":".join(f.split(":")[:2]) for f in expected["flags"]}


# --- trap variants of a real case (mri-0001: C1, APPROVED) -------------------------------------

def _without_discharge_summary(fixture):
    facts = fixture["facts"]
    summary_docs = {f["source"]["doc_id"] for f in facts if f.get("gold", "").endswith("discharge_summary")
                    and f["type"] == "rehab_discharge_summary" and "discharge summary" in f["quote"].lower()
                    and f["source"]["kind"] == "note"}
    keep = [f for f in facts if not f.get("gold", "").endswith(":discharge_summary")
            and f["source"].get("doc_id") not in summary_docs]
    return {**fixture, "facts": keep}


def test_mri_0001_without_its_discharge_summary_needs_info_adr_0004():
    fixture = _without_discharge_summary(load("mri-0001")[0])
    result = run(fixture)
    assert result["nodes"]["C1.a.strict.discharge_summary"]["result"] == IE
    assert result["criteria"]["C1"] == IE and result["decision"] == "NEEDS_INFO"
    assert run(fixture, require_discharge_summary=False)["decision"] == "APPROVED"


def test_mri_0001_ordered_by_a_chiropractor_is_denied():
    fixture = copy.deepcopy(load("mri-0001")[0])
    for fact in fixture["facts"]:
        if fact["type"] == "order":
            fact["value"]["credential"] = "DC"
    result = run(fixture)
    assert result["criteria"]["C1"] == MET  # a met criterion never overrides a failed gate
    assert result["decision"] == "DENIED"
    assert result["denial_reason"] == "administrative_orderer_not_eligible"


def test_mri_0001_with_symptoms_improving_fails_c1():
    fixture = copy.deepcopy(load("mri-0001")[0])
    for fact in fixture["facts"]:
        if fact["type"] == "symptom_course":
            fact["value"]["text"] = "much better since PT"
    result = run(fixture)
    assert result["nodes"]["C1.failed_to_improve"]["result"] == NOT_MET
    assert result["decision"] == "DENIED"
