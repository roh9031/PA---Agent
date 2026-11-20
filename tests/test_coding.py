"""Coding MCP (contract: mcp_servers/coding/README.md). No database: the ICD-10-CM lookup is built
from tests/fixtures/icd10cm/order_sample.txt; CPT comes from the real policy files."""

import asyncio
import json
from pathlib import Path

import pytest

from mcp_servers.coding.lookups import (
    PAIRS_DIR,
    MemoryIcd10,
    PairLists,
    load_cpt_services,
    load_pairs,
)
from mcp_servers.coding.service import CPT_SYSTEM, ICD10_SYSTEM, CodingService, contrast_kind
from scripts.load_icd10cm import parse_order_file

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "tests" / "fixtures" / "icd10cm" / "order_sample.txt"
SOURCE = {"source_system", "last_updated"}


@pytest.fixture(scope="module")
def icd10():
    return MemoryIcd10(parse_order_file(SAMPLE.read_text(encoding="ascii")), release="fy2026")


@pytest.fixture(scope="module")
def svc(icd10):
    return CodingService(icd10, load_cpt_services(), load_pairs())


# --- the contract's cases --------------------------------------------------------------------------

def test_contract_billable_code_without_the_dot(svc):
    r = svc.get_code_details("M5450")
    assert (r["found"], r["code"], r["billable"], r["status"]) == (True, "M54.50", True, "billable")
    assert r["system"] == ICD10_SYSTEM


def test_contract_retired_header(svc):
    r = svc.get_code_details("M54.5")
    assert (r["found"], r["status"], r["billable"]) == (True, "header", False)


def test_contract_unknown_code(svc):
    assert svc.get_code_details("Z99.999")["found"] is False


def test_contract_cpt_from_the_policy(svc):
    r = svc.get_code_details("72149")
    assert (r["found"], r["system"]) == (True, CPT_SYSTEM)
    assert r["display"] == ("Magnetic resonance (eg, proton) imaging, spinal canal and contents, "
                            "lumbar; with contrast material(s)")


def test_contract_valid_pair(svc):
    assert svc.validate_code_pair("M54.50", "72148")["valid"] is True


def test_contract_pair_with_the_retired_code(svc):
    r = svc.validate_code_pair("M54.5", "72148")
    assert r["valid"] is False
    assert [p["kind"] for p in r["problems"]] == ["not_billable"]


def test_contract_pair_with_an_uncovered_cpt(svc):
    r = svc.validate_code_pair("M54.50", "99213")
    assert r["valid"] is False
    assert [p["kind"] for p in r["problems"]] == ["cpt_not_covered"]


def test_contract_suggest_cpt_with_and_without_contrast(svc):
    assert svc.suggest_cpt_hcpcs("lumbar MRI with and without contrast")["candidates"][0]["code"] == "72158"


def test_contract_suggest_icd10_billable_only(svc):
    cands = svc.suggest_icd10("low back pain")["candidates"]
    codes = [c["code"] for c in cands]
    assert "M54.50" in codes
    assert "M54.5" not in codes
    for c in cands:
        assert svc.get_code_details(c["code"])["billable"] is True


# --- beyond the contract's table -------------------------------------------------------------------

def test_header_comes_with_billable_replacements(svc):
    r = svc.get_code_details("M54.5")
    assert [s["code"] for s in r["suggestions"]] == ["M54.50"]  # the sample has only M54.50 under it
    p = svc.validate_code_pair("M54.5", "72148")["problems"][0]
    assert "M54.50" in p["message"] and p["code"] == "M54.5"


def test_pair_not_on_the_reviewed_list(svc):
    r = svc.validate_code_pair("B20", "72148")  # billable, but not a reviewed MRI diagnosis
    assert r["valid"] is False
    assert [p["kind"] for p in r["problems"]] == ["pair_not_supported"]
    assert svc.validate_code_pair("M54.16", "72158")["valid"] is True


def test_unknown_codes_in_a_pair(svc):
    r = svc.validate_code_pair("Z99.999", "lumbar")
    assert [p["kind"] for p in r["problems"]] == ["unknown_code", "unknown_code"]


def test_bad_input_is_a_result_not_an_exception(svc):
    assert svc.get_code_details(72148)["found"] is False
    assert svc.validate_code_pair(None, "72148")["valid"] is False
    assert svc.suggest_icd10("")["problems"]
    assert svc.suggest_icd10("low back pain", limit="many")["candidates"]  # falls back to 10
    assert svc.suggest_cpt_hcpcs("  ")["problems"]


def test_every_result_names_its_source(svc):
    for r in (svc.get_code_details("M54.50"), svc.get_code_details("M54.5"),
              svc.get_code_details("Z99.999"), svc.get_code_details("72148"),
              svc.get_code_details("99213"), svc.get_code_details(5),
              svc.validate_code_pair("M54.5", "99213"), svc.suggest_icd10("back pain"),
              svc.suggest_icd10(""), svc.suggest_cpt_hcpcs("MRI lumbar")):
        assert SOURCE <= set(r), r
    assert svc.get_code_details("M54.50")["source_system"] == "icd10cm_codes fy2026"
    policy = json.loads((ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json")
                        .read_text(encoding="utf-8"))
    assert svc.get_code_details("72148")["source_system"] == \
        f"chp_mri_lumbar_outpatient_com {policy['version']}"


def test_suggest_cpt_reads_the_stated_contrast(svc):
    def first(text):
        return svc.suggest_cpt_hcpcs(text)["candidates"][0]["code"]

    assert first("MRI lumbar spine without contrast") == "72148"
    assert first("MRI L-spine with contrast") == "72149"
    assert first("lumbar MRI w/o and w contrast") == "72158"
    out = svc.suggest_cpt_hcpcs("MRI lumbar spine without contrast")
    assert {c["code"] for c in out["candidates"]} == {"72148", "72149", "72158"}  # subset only
    assert all(c["why"] for c in out["candidates"])
    assert contrast_kind("patient with back pain") is None  # "with" alone is not contrast


def test_cpt_subset_is_exactly_the_policy_services(svc):
    policy = json.loads((ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json")
                        .read_text(encoding="utf-8"))
    assert set(svc.cpt.services) == {s["code"] for s in policy["applies_to"]["services"]}


def test_reviewed_pair_codes_are_verified_and_billable(icd10):
    """CLAUDE.md: never type a code from memory. Every code on a pair list must be in
    verified_codes.json, billable in the order file sample, and every CPT a policy service."""
    verified = json.loads((ROOT / "data" / "generators" / "config" / "verified_codes.json")
                          .read_text(encoding="utf-8"))
    verified_icd = {e["code"]: e for e in verified["icd10cm"].values()}
    policy_cpt = set(load_cpt_services().services)
    for path in sorted(PAIRS_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert set(data["cpt"]) <= policy_cpt, path
        for d in data["diagnoses"]:
            assert verified_icd[d["code"]]["billable"] is True, d
            assert verified_icd[d["code"]]["display"] == d["display"], d
            assert icd10.get(d["code"])["billable"] is True, d


def test_no_pair_lists_means_every_pair_is_unsupported(icd10):
    bare = CodingService(icd10, load_cpt_services(), PairLists())
    assert [p["kind"] for p in bare.validate_code_pair("M54.50", "72148")["problems"]] == \
        ["pair_not_supported"]


def test_postgres_lookup_when_a_database_is_available():
    psycopg = pytest.importorskip("psycopg")
    from mcp_servers.coding.lookups import PostgresIcd10
    from scripts.db import connect

    try:
        table = PostgresIcd10(connect)
        row = table.get("M54.50")
    except (psycopg.Error, SystemExit) as exc:  # no .env, no server, or table not loaded
        pytest.skip(f"no icd10cm_codes database: {exc}")
    if row is None:
        pytest.skip("icd10cm_codes is empty (run make icd10cm)")
    svc = CodingService(table, load_cpt_services(), load_pairs())
    assert svc.get_code_details("M54.5")["status"] == "header"
    assert "M54.50" in [s["code"] for s in svc.get_code_details("M54.5")["suggestions"]]
    assert "M54.50" in [c["code"] for c in svc.suggest_icd10("chronic low back pain")["candidates"]]


def test_mcp_tools_wrap_the_service(svc):
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp_servers.coding.server import build_server

    server = build_server(svc)
    tools = {t.name for t in asyncio.run(server.list_tools())}
    assert tools == {"get_code_details", "validate_code_pair", "suggest_cpt_hcpcs", "suggest_icd10"}

    def call(name, args):
        result = asyncio.run(server.call_tool(name, args))
        assert not result.is_error
        return result.structured_content

    assert call("get_code_details", {"code": "M54.5"})["status"] == "header"
    pair = call("validate_code_pair", {"icd10": "M54.5", "cpt": "72148"})
    assert [p["kind"] for p in pair["problems"]] == ["not_billable"]
    assert call("suggest_cpt_hcpcs", {"text": "lumbar MRI with and without contrast"}
                )["candidates"][0]["code"] == "72158"
    assert "M54.50" in [c["code"] for c in call("suggest_icd10", {"text": "low back pain"})["candidates"]]
