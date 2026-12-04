"""Coding MCP (contract: mcp_servers/coding/README.md). No database: the ICD-10-CM lookup is built
from tests/fixtures/icd10cm/order_sample.txt; CPT comes from the real policy files."""

import ast
import asyncio
import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcp_servers.coding.lookups import (
    COLUMNS,
    PAIRS_DIR,
    Icd10Unavailable,
    MemoryIcd10,
    PairLists,
    PostgresIcd10,
    load_cpt_services,
    load_pairs,
    words,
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


@pytest.fixture(scope="module")
def sample_rows():
    return parse_order_file(SAMPLE.read_text(encoding="ascii"))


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
    cpt = svc.get_code_details("72148")
    assert cpt["source_system"] == \
        f"chp_mri_lumbar_outpatient_com {policy['version']} ({policy['review']['status']})"
    assert cpt["last_updated"] == policy["source"]["effective_date"]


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
    from scripts.db import connect

    try:
        table = PostgresIcd10(connect)
        row = table.get("M54.50")
    except (psycopg.Error, SystemExit, Icd10Unavailable) as exc:  # no .env, server or table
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


# --- review fixes ----------------------------------------------------------------------------------

B, WO, W = "with and without contrast", "without contrast", "with contrast"


@pytest.mark.parametrize("text, kind", [
    ("MRI lumbar spine with contrast for unexplained weight loss", W),  # "unexplained" is not "plain"
    ("MRI lumbar spine with contrast; plain films negative", W),  # an X-ray, not the study
    ("MRI lumbar with contrast; no contrast allergy", W),
    ("MRI lumbar w/contrast", W), ("MRI lumbar spine with IV contrast", W), ("MRI lumbar with gad", W),
    ("contrast-enhanced MRI lumbar", W), ("MRI lumbar gadolinium-enhanced", W),
    ("MRI lumbar post-contrast", W),
    ("MRI lumbar without gadolinium", WO), ("MRI lumbar w/o IV contrast", WO),
    ("non-contrast MRI L-spine", WO), ("MRI lumbar spine, no contrast", WO), ("plain MRI lumbar", WO),
    ("MRI L-spine w/ and w/o contrast", B), ("MRI lumbar w/wo", B), ("MRI lumbar w/w/o", B),
    ("MRI lumbar wo/w contrast", B), ("lumbar MRI w/o and w contrast", B),
    ("MRI lumbar with and without", B), ("MRI lumbar with/without contrast", B),
    ("MRI lumbar with or without contrast", B), ("MRI lumbar spine pre and post contrast", B),
    ("MRI lumbar spine without then with gadolinium", B),
    ("MRI lumbar, patient with contrast allergy", None), ("MRI lumbar, gadolinium allergy", None),
    ("back pain with or without radiculopathy, MRI lumbar", None),
    ("MRI lumbar spine, explain findings", None),
    ("MRI lumbar with contrast; prior non-contrast MRI 2024", None),  # stated two ways: ambiguous
])
def test_contrast_wording(text, kind):
    assert contrast_kind(text) == kind


def test_policy_displays_read_as_their_own_contrast(svc):
    assert {code: contrast_kind(s["display"]) for code, s in svc.cpt.services.items()} == \
        {"72148": WO, "72149": W, "72158": B}


def test_ambiguous_contrast_ranks_by_wording_and_says_so(svc):
    out = svc.suggest_cpt_hcpcs("MRI lumbar with contrast; prior non-contrast MRI 2024")
    assert "contrast stated more than one way: ranked by wording only" in out["notes"]
    assert all("matches the request" not in c["why"] for c in out["candidates"])


@pytest.mark.parametrize("text, named", [
    ("MRI knee with contrast", "the lumbar spine"),
    ("MRI cervical spine without contrast", "the lumbar spine"),
    ("thoracolumbar MRI", "the lumbar spine"),
    ("lumbar spine x-ray", "an MRI"),
    ("CT abdomen", "an MRI or the lumbar spine"),
    ("MRI knee; history of low back pain", "the lumbar spine"),  # low back only right after MRI
    ("Mr. Jones: lumbar spine x-ray", "an MRI"),  # the title, not MR
    ("MRI L5-S1", "the lumbar spine"),  # a level alone is not read as L/S
])
def test_cpt_suggestions_need_a_lumbar_mri(svc, text, named):
    out = svc.suggest_cpt_hcpcs(text)
    assert out["candidates"] == []
    assert out["problems"] == [f"no policy service fits: the request does not name {named}"]
    assert SOURCE <= set(out)


@pytest.mark.parametrize("text, first", [
    ("MRI L/S spine with contrast", "72149"), ("LS-spine MRI without contrast", "72148"),
    ("Magnetic resonance imaging of lumbosacral spine w/ and w/o contrast", "72158"),
    ("L-spine MRI", None), ("MRI L/S", None), ("MRI LS w/o contrast", "72148"),
    ("MR lumbar spine with contrast", "72149"), ("MRI low back", None),
    ("MRI of the lower back without contrast", "72148"), ("MRI for low back pain", None),
])
def test_cpt_suggestions_accept_lumbar_mri_wording(svc, text, first):
    cands = svc.suggest_cpt_hcpcs(text)["candidates"]
    assert {c["code"] for c in cands} == {"72148", "72149", "72158"}
    if first:
        assert cands[0]["code"] == first


def test_non_icd10_inputs_keep_their_shape(svc):
    snomed = svc.get_code_details("279039007")  # SNOMED Low back pain, which an order may carry
    assert (snomed["found"], snomed["code"]) == (False, "279039007")
    assert "not an ICD-10-CM code" in snomed["message"]
    pair = svc.validate_code_pair("279039007", "72148")
    assert [(p["code"], p["kind"]) for p in pair["problems"]] == [("279039007", "unknown_code")]
    assert svc.get_code_details(" m5450 ")["code"] == "M54.50"  # a real ICD-10 shape is still dotted


def test_a_cpt_modifier_is_reported_not_looked_up(svc):
    r = svc.get_code_details("72148-26")
    assert (r["found"], r["system"], r["code"]) == (False, CPT_SYSTEM, "72148-26")
    assert r["message"] == "72148-26 carries the modifier -26; look up the code alone (72148)"
    pair = svc.validate_code_pair("M54.50", "72148-26")
    assert [p["kind"] for p in pair["problems"]] == ["unknown_code"]
    assert svc.get_code_details("7214")["code"] == "7214"  # too short: not dotted into an ICD shape


def test_cpt_subset_skips_other_code_systems():
    policy = {"policy_id": "p", "version": "1", "review": {"status": "draft"},
              "source": {"effective_date": "2025-12-11"}, "applies_to": {
        "services": [{"system": CPT_SYSTEM, "code": "72148", "display": "MRI lumbar"},
                     {"system": "https://www.cms.gov/hcpcs", "code": "C8931", "display": "MRA"}]}}
    assert set(load_cpt_services([policy]).services) == {"72148"}


def test_both_mcps_use_the_same_cpt_system():
    policy_mcp = pytest.importorskip("mcp_servers.payer_policy.service",
                                     reason="the Policy MCP is on the policy/engine branch")
    assert policy_mcp.CPT_SYSTEM == CPT_SYSTEM


def test_both_mcps_name_a_policy_source_the_same_way(svc):
    policy_mcp = pytest.importorskip("mcp_servers.payer_policy.service",
                                     reason="the Policy MCP is on the policy/engine branch")
    from mcp_servers.payer_policy.integrity import load_policy, policy_files

    rules = policy_mcp.PolicyService([load_policy(p) for p in policy_files()])
    criteria = rules.get_policy_criteria(cpt="72148")
    code = svc.get_code_details("72148")
    assert (code["source_system"], code["last_updated"]) == \
        (criteria["source_system"], criteria["last_updated"])


def test_an_icd10_lookup_with_no_billable_codes_is_refused(sample_rows):
    with pytest.raises(Icd10Unavailable):
        MemoryIcd10([], release="fy2026")
    with pytest.raises(Icd10Unavailable):
        MemoryIcd10([r for r in sample_rows if not r["billable"]], release="fy2026")


def test_the_server_refuses_to_start_without_codes(monkeypatch):
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp_servers.coding import server

    def empty():
        raise Icd10Unavailable("icd10cm_codes holds no billable codes")

    monkeypatch.setattr(server, "build_service", empty)
    with pytest.raises(SystemExit, match="coding MCP: icd10cm_codes holds no billable codes"):
        server.main()


def test_services_extra_installs_what_the_mcp_servers_import():
    """pip install -e '.[services]' must be enough to start every MCP server."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    installed = {d.split("[")[0].split(">")[0].split("=")[0].split("<")[0].strip().lower()
                 for d in project["dependencies"] + project["optional-dependencies"]["services"]}
    local = {p.name for p in ROOT.iterdir() if p.is_dir()} | {p.stem for p in ROOT.glob("*.py")}
    dist = {"yaml": "pyyaml"}
    for path in (ROOT / "mcp_servers").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level \
                else []
            for name in names:
                top = name.split(".")[0]
                if top in sys.stdlib_module_names or top in local:
                    continue
                assert dist.get(top, top) in installed, f"{path.name} imports {top}"


# --- PostgresIcd10 without a database -----------------------------------------------------------
# FakeConnection answers each statement PostgresIcd10 sends from order-file rows. It checks the
# Python around the SQL (row shapes, the release, refusals, reconnecting, text passed only as a
# parameter), not the SQL itself; test_postgres_lookup_when_a_database_is_available does that.

COMMENT = "CMS ICD-10-CM order file, fy2026, ZIP sha256 abc123"
NAMES = [c.strip() for c in COLUMNS.split(",")]


class FakeConnection:
    def __init__(self, rows, *, table=True, comment=COMMENT, fail_on=None):
        self.rows = {r["code"]: r for r in rows}
        self.table, self.comment, self.fail_on = table, comment, fail_on
        self.closed, self.autocommit, self.sent = False, False, []

    def execute(self, sql, params):
        self.sent.append((sql, params))
        if self.fail_on and self.fail_on in sql:
            self.closed = True
            raise OSError("server closed the connection unexpectedly")
        if "to_regclass" in sql:
            return self._cursor(["present"], [(self.table,)])
        if "obj_description" in sql:
            return self._cursor(["c", "loaded"],
                                [(self.comment, any(r["billable"] for r in self.rows.values()))])
        if "WHERE code = %s" in sql:
            return self._rows([self.rows[params[0]]] if params[0] in self.rows else [])
        if "LIKE %s" in sql:
            prefix, base, limit = params[0].rstrip("%"), params[1], params[2]
            return self._rows([r for c, r in sorted(self.rows.items())
                               if c.startswith(prefix) and c != base and r["billable"]][:limit])
        if "ts_rank" in sql:
            query = set(words(params[0]))
            hits = [(len(query & set(words(r["long_desc"]))) / 10, r) for r in self.rows.values()
                    if r["billable"] and query & set(words(r["long_desc"]))]
            hits.sort(key=lambda h: (-h[0], h[1]["code"]))
            return self._cursor(NAMES + ["score"], [tuple(r[n] for n in NAMES) + (score,)
                                                    for score, r in hits[:params[1]]])
        raise AssertionError(f"unexpected SQL: {sql}")

    def _rows(self, rows):
        return self._cursor(NAMES, [tuple(r[n] for n in NAMES) for r in rows])

    @staticmethod
    def _cursor(names, rows):
        return SimpleNamespace(description=[SimpleNamespace(name=n) for n in names],
                               fetchall=lambda: rows)


def test_postgres_lookup_reads_rows_and_the_release(sample_rows):
    conn = FakeConnection(sample_rows)
    table = PostgresIcd10(lambda: conn)
    assert table.release == "fy2026" and conn.autocommit is True
    assert table.get("M54.50") == {n: next(r for r in sample_rows if r["code"] == "M5450")[n]
                                   for n in NAMES}
    assert table.get("Z99.999") is None
    svc = CodingService(table, load_cpt_services(), load_pairs())
    header = svc.get_code_details("M54.5")
    assert (header["status"], [s["code"] for s in header["suggestions"]]) == ("header", ["M54.50"])
    assert header["source_system"] == "icd10cm_codes fy2026"
    cands = svc.suggest_icd10("low back pain")["candidates"]
    assert "M54.50" in [c["code"] for c in cands]
    assert all(isinstance(c["score"], float) and "score" not in c["display"] for c in cands)
    assert svc.validate_code_pair("M54.5", "72148")["problems"][0]["kind"] == "not_billable"


def test_postgres_lookup_without_a_release_comment(sample_rows):
    assert PostgresIcd10(lambda: FakeConnection(sample_rows, comment=None)).release == \
        "unknown release"


def test_postgres_lookup_refuses_a_missing_or_empty_table(sample_rows):
    with pytest.raises(Icd10Unavailable, match="does not exist"):
        PostgresIcd10(lambda: FakeConnection(sample_rows, table=False))
    with pytest.raises(Icd10Unavailable, match="no billable codes"):
        PostgresIcd10(lambda: FakeConnection([]))
    with pytest.raises(Icd10Unavailable, match="no billable codes"):
        PostgresIcd10(lambda: FakeConnection([r for r in sample_rows if not r["billable"]]))


def test_postgres_lookup_reconnects_once(sample_rows):
    first = FakeConnection(sample_rows, fail_on="WHERE code = %s")
    second = FakeConnection(sample_rows)
    conns = iter([first, second])
    table = PostgresIcd10(lambda: next(conns))
    assert table.get("M54.50")["code"] == "M5450"  # first dropped mid-query; second answered
    assert table.get("M54.16")["code"] == "M5416" and len(second.sent) == 2  # second kept

    always = PostgresIcd10(lambda: FakeConnection(sample_rows))
    always.connect = lambda: FakeConnection(sample_rows, fail_on="WHERE code = %s")
    always._conn.closed = True
    with pytest.raises(OSError):
        always.get("M54.50")


def test_postgres_lookup_sends_text_only_as_a_parameter(sample_rows):
    conn = FakeConnection(sample_rows)
    svc = CodingService(PostgresIcd10(lambda: conn), load_cpt_services(), load_pairs())
    svc.suggest_icd10("back pain'); DROP TABLE icd10cm_codes; --")
    svc.get_code_details("M54.5")
    assert conn.sent and all("DROP" not in sql and "M545" not in sql for sql, _ in conn.sent)
