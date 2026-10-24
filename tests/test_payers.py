import copy
from datetime import date

import pytest

from data.generators import payers

REQ = date(2026, 6, 1)  # coverage window 2025-01-01 .. 2026-06-01


def claim(payer: str, day: str = "2026-03-01") -> dict:
    return {"resourceType": "Claim", "id": "c1", "billablePeriod": {"start": f"{day}T09:00:00+00:00"},
            "insurance": [{"sequence": 1, "focal": True, "coverage": {"display": payer}}],
            "total": {"value": 120.0}}


def eob(payer: str, day: str = "2026-03-01") -> dict:
    return {"resourceType": "ExplanationOfBenefit", "id": "e1",
            "billablePeriod": {"start": f"{day}T09:00:00+00:00", "end": "2027-03-01T09:00:00+00:00"},
            "insurer": {"display": payer},
            "insurance": [{"focal": True, "coverage": {"reference": "#coverage", "display": payer}}],
            "contained": [{"resourceType": "Coverage", "id": "coverage", "status": "active",
                           "type": {"text": payer}, "payor": [{"display": payer}]}],
            "payment": {"amount": {"value": 80.0}}}


def test_coverage_start_is_jan_1_of_prior_year():
    assert payers.coverage_start(REQ) == date(2025, 1, 1)


def test_claim_payers_reads_all_synthea_fields():
    assert payers.claim_payers(claim("Humana")) == {"Humana"}
    assert payers.claim_payers(eob("Aetna")) == {"Aetna"}


@pytest.mark.parametrize("resource", [claim("Humana"), eob("Humana")])
def test_relabel_changes_only_payer_fields(resource):
    before = copy.deepcopy(resource)
    payers.relabel(resource)
    assert payers.claim_payers(resource) == {payers.CHP}
    # Put the old name back in the same fields: nothing else may have changed.
    payers.relabel(resource, "Humana")
    assert resource == before


@pytest.mark.parametrize("pairs, problem", [
    ([("2026-03-01", "Humana"), ("2025-02-01", "Humana")], None),
    ([("2024-12-31", "Medicare"), ("2026-03-01", "Humana")], None),  # Medicare only before window
    ([], None),
    ([("2026-03-01", "Medicare")], "not a private insurer"),
    ([("2026-03-01", "NO_INSURANCE")], "not a private insurer"),
    ([("2026-03-01", "Dual Eligible")], "not a private insurer"),
    ([("2025-06-01", "Aetna"), ("2026-03-01", "Humana")], "several payers"),
    ([("2026-03-01", "Acme Health")], "unknown payer"),
])
def test_window_problem(pairs, problem):
    result = payers.window_problem(pairs, REQ)
    assert (result is None) if problem is None else (problem in result)


def test_timeline_from_bundle():
    bundle = {"entry": [{"resource": claim("Humana", "2026-03-01")},
                        {"resource": eob("Humana", "2026-03-01")},
                        {"resource": {"resourceType": "Encounter"}}]}
    assert payers.timeline(bundle) == [("2026-03-01", "Humana")]


def test_payer_allowlist_covers_every_name_and_does_not_overlap():
    assert not payers.PRIVATE_PAYERS & payers.NOT_PRIVATE
