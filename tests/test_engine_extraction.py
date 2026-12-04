"""The policy engine on REAL extractor output: the committed extraction results in
tests/fixtures/extraction/ (extractor v0.2, dev cases), evaluated as the orchestrator will, through
evaluate_extraction, against each case's answer key. Unlike tests/test_engine_oracle.py these facts
carry the extractor's own paraphrases, value checks, quote_dates and coverage, and they are in git,
so CI runs this test (it skips on a branch that predates the fixtures)."""

import json
import pathlib
from datetime import date

import pytest

from agent.criteria.engine import evaluate_extraction

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = sorted((ROOT / "tests" / "fixtures" / "extraction").glob("mri-*.json"))
POLICY = json.loads((ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json")
                    .read_text(encoding="utf-8"))
C1_PARTS = {"duration": "C1.duration", "failed_to_improve": "C1.failed_to_improve",
            "treatment_6_weeks": "C1.treatment_6_weeks", "1a_rehab": "C1.a", "1b_evaluation": "C1.b",
            "1c_medication": "C1.c", "1d_function": "C1.d"}

pytestmark = pytest.mark.skipif(not FIXTURES, reason="no extractor fixtures on this branch yet")


def birth_date(age: int, request: date) -> str:
    """A birth date that makes the member exactly `age` on the request date (the extraction result
    carries no birth date; the orchestrator takes it from the chart)."""
    try:
        return request.replace(year=request.year - age).isoformat()
    except ValueError:  # 29 February
        return request.replace(year=request.year - age, day=28).isoformat()


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_real_extractor_output_agrees_with_the_answer_key(path):
    extraction = json.loads(path.read_text(encoding="utf-8"))
    spec = json.loads((ROOT / "data" / "scenarios" / f"{path.stem}.json").read_text(encoding="utf-8"))
    expected, request = spec["expected"], date.fromisoformat(spec["mri_request_date"])
    chart = {"Patient.birthDate": birth_date(spec["base_patient"]["age_at_request"], request)}
    orders = [f for f in extraction["facts"]
              if f["type"] == "order" and (f.get("source") or {}).get("kind") == "resource"]
    result = evaluate_extraction(POLICY, extraction, request, chart=chart,
                                 parameters=expected["config"],
                                 request_order=orders[-1]["source"]["resource_id"] if orders else None)
    assert result["decision"] == expected["expected_decision"]
    assert result["denial_reason"] == expected["denial_reason"]
    assert result["criteria"] == expected["criteria_results"]
    assert {"age": result["gates"]["G1_age"], "orderer": result["gates"]["G2_orderer"]} == \
        expected["gates"]
    assert {k: result["nodes"][n]["result"] for k, n in C1_PARTS.items()} == \
        expected["c1_components"]
    assert set(result["flags"]) == {":".join(f.split(":")[:2]) for f in expected["flags"]}
    assert result.get("request_order", {}).get("matched", True)
    assert result["evidence_as_of"] == extraction.get("as_of")
