"""The Payer Policy MCP (mcp_servers/payer_policy/): service.PolicyService on the real MRI lumbar
policy and on variants of it, then server.py's MCP tools. The service tests need no files beyond
policies/; the server tests skip themselves without the MCP SDK (pip install -e '.[services]'), as
in CI."""

import asyncio
import copy
import json
import pathlib
import sys
from datetime import date

import pytest

from agent.criteria.engine import evaluate
from mcp_servers.payer_policy.integrity import PolicyError, load_policy, policy_files
from mcp_servers.payer_policy.service import CPT_SYSTEM, PolicyService

ROOT = pathlib.Path(__file__).resolve().parent.parent
MRI = ROOT / "policies" / "mri_lumbar" / "chp_mri_lumbar_outpatient_com.json"
POLICY = load_policy(MRI)
MRI_ID = POLICY["policy_id"]
MRI_CPTS = ["72148", "72149", "72158"]
C1_DOCUMENTS = ["office_notes", "rehab_notes", "rehab_discharge_summary", "medication_history"]
JUNK = [None, "", "   ", 72148, 3.5, True, ["72148"], {"cpt": "72148"}, "72148; DROP", "７２１４８"]


def variant(policy_id, *, status=None, products=None, setting=None, prior_auth=None, payer=None,
            services=None):
    """A copy of the MRI policy under another id, with the given applies_to / review changes."""
    p = copy.deepcopy(POLICY)
    p["policy_id"] = policy_id
    if status is not None:
        p["review"]["status"] = status
    if products is not None:
        p["applies_to"]["products"] = products
    if setting is not None:
        p["applies_to"]["setting"] = setting
    if prior_auth is not None:
        p["applies_to"]["prior_auth_required"] = prior_auth
    if payer is not None:
        p["source"]["payer"] = payer
    if services is not None:
        p["applies_to"]["services"] = services
    return p


def cpt(code, system=CPT_SYSTEM):
    return {"system": system, "code": code, "display": f"procedure {code}"}


def same_as_json(result):
    """Every answer must survive the JSON an MCP client receives."""
    return json.loads(json.dumps(result)) == result


@pytest.fixture
def svc():
    return PolicyService([copy.deepcopy(POLICY)])


# --- start-up ----------------------------------------------------------------------------------

def test_a_policy_loaded_twice_stops_the_service():
    with pytest.raises(ValueError, match="loaded twice"):
        PolicyService([POLICY, copy.deepcopy(POLICY)])


def test_no_policies_means_everything_is_unknown():
    empty = PolicyService([])
    assert empty.check_pa_required("72148")["status"] == "no_policy"
    assert empty.get_policy_criteria(cpt="72148")["found"] is False
    assert empty.get_required_attachments(MRI_ID)["known_policies"] == []


# --- check_pa_required -------------------------------------------------------------------------

@pytest.mark.parametrize("code", MRI_CPTS)
def test_every_lumbar_mri_code_needs_prior_authorization(svc, code):
    result = svc.check_pa_required(code)
    assert result["required"] is True and result["status"] == "found"
    [entry] = result["policies"]
    assert entry["policy_id"] == MRI_ID and entry["policy_version"] == POLICY["version"]
    assert entry["payer"] == "Capital Health Plan" and entry["prior_auth_required"] is True
    assert entry["service"]["code"] == code and entry["service"]["system"] == CPT_SYSTEM
    assert entry["service"]["display"].startswith("Magnetic resonance")
    assert entry["effective_date"] == POLICY["source"]["effective_date"]
    assert entry["review_status"] == "draft" and entry["warning"].startswith("draft:")
    assert same_as_json(result)


@pytest.mark.parametrize("raw", [" 72148 ", "72148\n"])
def test_cpt_whitespace_is_ignored(svc, raw):
    assert svc.check_pa_required(raw)["status"] == "found"


@pytest.mark.parametrize("raw", JUNK + ["7214", "721488", "M54.50", "72-148"])
def test_a_malformed_cpt_is_invalid_input_not_an_answer(svc, raw):
    result = svc.check_pa_required(raw)
    assert result["status"] == "invalid_input" and result["required"] is None
    assert result["policies"] == [] and same_as_json(result)


@pytest.mark.parametrize("code", ["99213", "72141", "0001T", "0001t"])
def test_a_code_no_policy_names_is_unknown_never_not_required(svc, code):
    result = svc.check_pa_required(code)
    assert result["status"] == "no_policy"
    assert result["required"] is None, "unknown must never read as 'not required'"
    assert "ask the payer" in result["message"]


@pytest.mark.parametrize("field", ["product", "setting"])
@pytest.mark.parametrize("value", [None, "", "  "])
def test_product_and_setting_are_required(svc, field, value):
    result = svc.check_pa_required("72148", **{field: value})
    assert result["status"] == "invalid_input" and result["required"] is None


@pytest.mark.parametrize("product", ["Medicare", "Medicaid", "Dual Eligible", "Commercial PPO"])
def test_another_product_is_unknown_for_that_plan(svc, product):
    result = svc.check_pa_required("72148", product=product)
    assert result["status"] == "no_policy_for_plan" and result["required"] is None
    [named] = result["named_by"]
    assert named["policy_id"] == MRI_ID and named["products"] == ["Commercial"]
    assert named["setting"] == "outpatient"


def test_named_by_is_a_copy(svc):
    named = svc.check_pa_required("72148", product="Medicare")["named_by"][0]
    named["products"].append("Medicare")
    assert svc.check_pa_required("72148", product="Medicare")["status"] == "no_policy_for_plan"
    assert svc.policies[MRI_ID]["applies_to"]["products"] == ["Commercial"]


def test_product_setting_and_payer_ignore_case(svc):
    result = svc.check_pa_required("72148", product="COMMERCIAL", setting="OutPatient",
                                   payer="CAPITAL health PLAN")
    assert result["status"] == "found"


def test_an_inpatient_mri_is_not_covered_by_an_outpatient_policy(svc):
    assert svc.check_pa_required("72148", setting="inpatient")["status"] == "no_policy_for_plan"


def test_a_policy_for_any_setting_matches_every_setting():
    svc = PolicyService([variant("any_setting", setting="any")])
    for setting in ("inpatient", "outpatient"):
        assert svc.check_pa_required("72148", setting=setting)["status"] == "found"


@pytest.mark.parametrize("payer", [None, "", "  "])
def test_no_payer_matches_any_payer(svc, payer):
    assert svc.check_pa_required("72148", payer=payer)["status"] == "found"


def test_another_payer_is_unknown(svc):
    result = svc.check_pa_required("72148", payer="Aetna")
    assert result["status"] == "no_policy_for_plan" and result["required"] is None
    assert result["named_by"][0]["payer"] == "Capital Health Plan"


def test_a_policy_that_does_not_require_authorization_answers_false():
    svc = PolicyService([variant("no_pa", prior_auth=False)])
    result = svc.check_pa_required("72148")
    assert result["status"] == "found" and result["required"] is False


def test_only_the_policy_for_the_asked_product_answers():
    svc = PolicyService([POLICY, variant("medicare_mri", products=["Medicare"], prior_auth=False)])
    commercial = svc.check_pa_required("72148")
    assert [p["policy_id"] for p in commercial["policies"]] == [MRI_ID]
    medicare = svc.check_pa_required("72148", product="Medicare")
    assert [p["policy_id"] for p in medicare["policies"]] == ["medicare_mri"]
    assert medicare["required"] is False


def test_required_if_any_matching_policy_requires_it():
    svc = PolicyService([POLICY, variant("second", prior_auth=False)])
    result = svc.check_pa_required("72148")
    assert result["required"] is True and len(result["policies"]) == 2


def test_only_cpt_services_match_a_cpt_code():
    hcpcs = variant("hcpcs_only", services=[cpt("72148", system="urn:pa-agent:not-cpt")])
    assert PolicyService([hcpcs]).check_pa_required("72148")["status"] == "no_policy"


def test_a_cpt_with_a_letter_is_matched_upper_case():
    svc = PolicyService([variant("cat3", services=[cpt("0275T")])])
    result = svc.check_pa_required("0275t")
    assert result["status"] == "found" and result["policies"][0]["service"]["code"] == "0275T"


# --- review status -----------------------------------------------------------------------------

def test_strict_mode_serves_no_draft(svc):
    strict = PolicyService([POLICY], require_reviewed=True)
    check = strict.check_pa_required("72148")
    assert check["status"] == "not_reviewed" and check["required"] is None
    for result in (strict.get_policy_criteria(policy_id=MRI_ID),
                   strict.get_policy_criteria(cpt="72148"),
                   strict.get_required_attachments(MRI_ID)):
        assert result["found"] is False and result["review_status"] == "draft"
        assert "policy" not in result and "attachments" not in result


@pytest.mark.parametrize("status", ["draft", "in_review"])
def test_an_unreviewed_policy_is_served_with_a_warning_in_development(status):
    svc = PolicyService([variant("p", status=status)])
    for result in (svc.check_pa_required("72148")["policies"][0],
                   svc.get_policy_criteria(policy_id="p"),
                   svc.get_required_attachments("p")):
        assert result["review_status"] == status
        assert result["warning"].startswith(f"{status}:")


def test_a_reviewed_policy_has_no_warning_and_passes_strict_mode():
    svc = PolicyService([variant("signed", status="reviewed")], require_reviewed=True)
    check = svc.check_pa_required("72148")
    assert check["status"] == "found" and "warning" not in check["policies"][0]
    assert "warning" not in svc.get_policy_criteria(policy_id="signed")
    assert "warning" not in svc.get_required_attachments("signed")


def test_strict_mode_serves_the_reviewed_policy_beside_a_draft():
    svc = PolicyService([POLICY, variant("signed", status="reviewed")], require_reviewed=True)
    result = svc.check_pa_required("72148")
    assert [p["policy_id"] for p in result["policies"]] == ["signed"]


# --- get_policy_criteria -----------------------------------------------------------------------

def test_criteria_by_id_is_the_whole_policy(svc):
    result = svc.get_policy_criteria(policy_id=MRI_ID)
    assert result["found"] is True and result["policy"] == POLICY
    assert result["gates"] == ["G1_age", "G2_orderer", "G3_low_back_pain"]
    assert [c["id"] for c in result["criteria"]] == [f"C{i}" for i in range(1, 11)]
    assert all(c["title"] for c in result["criteria"])
    assert result["policy_version"] == POLICY["version"] and result["review_status"] == "draft"
    assert same_as_json(result)


@pytest.mark.parametrize("code", MRI_CPTS + [" 72148 "])
def test_criteria_by_cpt_finds_the_same_policy(svc, code):
    result = svc.get_policy_criteria(cpt=code)
    assert result["found"] is True and result["policy_id"] == MRI_ID and result["policy"] == POLICY


@pytest.mark.parametrize("args", [{}, {"policy_id": MRI_ID, "cpt": "72148"},
                                  {"policy_id": "", "cpt": "  "}, {"policy_id": None, "cpt": None}])
def test_criteria_needs_exactly_one_of_id_or_cpt(svc, args):
    result = svc.get_policy_criteria(**args)
    assert result["found"] is False and "exactly one" in result["message"]


def test_an_unknown_policy_lists_the_known_ones(svc):
    result = svc.get_policy_criteria(policy_id="chp_mri_cervical")
    assert result["found"] is False and result["known_policies"] == [MRI_ID]


def test_policy_ids_are_exact(svc):
    assert svc.get_policy_criteria(policy_id=MRI_ID.upper())["found"] is False


def test_an_unknown_cpt_finds_no_policy(svc):
    result = svc.get_policy_criteria(cpt="99213")
    assert result["found"] is False and "99213" in result["message"]


def test_a_cpt_two_policies_name_needs_a_policy_id():
    svc = PolicyService([POLICY, variant("medicare_mri", products=["Medicare"])])
    result = svc.get_policy_criteria(cpt="72148")
    assert result["found"] is False
    assert sorted(c["policy_id"] for c in result["candidates"]) == [MRI_ID, "medicare_mri"]
    assert svc.get_policy_criteria(policy_id="medicare_mri")["found"] is True


def test_the_served_policy_cannot_be_changed_by_a_caller(svc):
    first = svc.get_policy_criteria(policy_id=MRI_ID)
    first["policy"]["version"] = "9.9.9"
    first["policy"]["criteria"].clear()
    first["policy"]["parameters"].clear()
    first["policy"]["evidence_types"][next(iter(POLICY["evidence_types"]))].clear()
    again = svc.get_policy_criteria(policy_id=MRI_ID)
    assert again["policy"] == POLICY and again["policy_version"] == POLICY["version"]


def test_the_served_policy_gives_the_engine_the_same_answer(svc):
    """The orchestrator passes `policy` to the engine unchanged, through JSON."""
    served = json.loads(json.dumps(svc.get_policy_criteria(cpt="72148")["policy"]))
    request, chart = date(2026, 3, 2), {"Patient.birthDate": "1980-06-01"}
    order = {"type": "order", "quote": "order CPT 72148",
             "value": {"text": "order CPT 72148", "date": "2026-02-23", "cpt": "72148",
                       "credential": "MD", "specialty": "Orthopedics"},
             "source": {"kind": "resource", "resource_id": "ServiceRequest/mri"}}
    for facts in ([], [order]):
        assert (evaluate(served, facts, request, chart=chart)
                == evaluate(POLICY, facts, request, chart=chart))


# --- get_required_attachments ------------------------------------------------------------------

def test_attachments_for_c1(svc):
    result = svc.get_required_attachments(MRI_ID, "C1")
    assert result["found"] is True and result["requested"] == ["C1"]
    assert [a["document"] for a in result["attachments"]] == C1_DOCUMENTS
    assert all(a["supports"] == ["C1"] for a in result["attachments"])
    assert result["problems"] == [] and same_as_json(result)


@pytest.mark.parametrize("item", [*POLICY["gates"], *POLICY["criteria"]], ids=lambda i: i["id"])
def test_each_gate_and_criterion_gets_exactly_its_supporting_documents(svc, item):
    result = svc.get_required_attachments(MRI_ID, item["id"])
    expected = [d for d in POLICY["documents"] if d in item.get("supporting_documents", [])]
    assert [a["document"] for a in result["attachments"]] == expected
    for a in result["attachments"]:
        assert a["description"] == POLICY["documents"][a["document"]]["description"]


def test_no_criteria_means_every_gate_and_criterion(svc):
    result = svc.get_required_attachments(MRI_ID)
    items = [*POLICY["gates"], *POLICY["criteria"]]
    assert result["requested"] == [i["id"] for i in items]
    supports = {d: [i["id"] for i in items if d in i.get("supporting_documents", [])]
                for d in POLICY["documents"]}
    expected = [{"document": d, "description": POLICY["documents"][d]["description"],
                 "supports": ids} for d, ids in supports.items() if ids]
    assert result["attachments"] == expected and result["problems"] == []


def test_a_gate_with_no_documents_needs_none(svc):
    result = svc.get_required_attachments(MRI_ID, "G1_age")
    assert result["attachments"] == [] and result["problems"] == []


def test_a_list_of_ids_merges_their_documents(svc):
    result = svc.get_required_attachments(MRI_ID, ["G2_orderer", "C1", "C2"])
    by_doc = {a["document"]: a["supports"] for a in result["attachments"]}
    assert by_doc["mri_order"] == ["G2_orderer"]
    assert by_doc["office_notes"] == ["C1", "C2"]
    assert by_doc["ed_notes"] == ["C2"] and by_doc["rehab_notes"] == ["C1"]
    assert list(by_doc) == [d for d in POLICY["documents"] if d in by_doc]


def test_repeated_and_padded_ids_count_once(svc):
    result = svc.get_required_attachments(MRI_ID, ["C1", " C1 ", "C1"])
    assert result["requested"] == ["C1"] and result["problems"] == []
    assert all(a["supports"] == ["C1"] for a in result["attachments"])


def test_unknown_ids_are_problems_and_the_rest_is_served(svc):
    result = svc.get_required_attachments(MRI_ID, ["C1", "C99", "c2", "", 7])
    assert result["requested"] == ["C1"]
    assert [a["document"] for a in result["attachments"]] == C1_DOCUMENTS
    bad = ["C99", "c2", "", 7]
    assert len(result["problems"]) == len(bad)
    assert all(repr(raw) in p for raw, p in zip(bad, result["problems"]))


@pytest.mark.parametrize("criteria", [7, 3.5, True, {"C1": True}, ("C1",)])
def test_criteria_of_another_type_is_a_problem(svc, criteria):
    result = svc.get_required_attachments(MRI_ID, criteria)
    assert result["attachments"] == [] and result["problems"] == [
        "criteria must be an id or a list of ids"]


def test_an_empty_list_is_a_problem_not_everything(svc):
    result = svc.get_required_attachments(MRI_ID, [])
    assert result["attachments"] == [] and "leave it out" in result["problems"][0]


@pytest.mark.parametrize("policy_id", JUNK + ["chp_mri_cervical"])
def test_attachments_for_an_unknown_policy(svc, policy_id):
    result = svc.get_required_attachments(policy_id, "C1")
    assert result["found"] is False and result["known_policies"] == [MRI_ID]
    assert same_as_json(result)


# --- robustness: a bad input is an answer, never an exception ------------------------------------

@pytest.mark.parametrize("raw", JUNK)
def test_no_tool_raises_on_junk(svc, raw):
    results = [svc.check_pa_required(raw), svc.check_pa_required("72148", product=raw),
               svc.check_pa_required("72148", setting=raw), svc.check_pa_required("72148", payer=raw),
               svc.get_policy_criteria(policy_id=raw), svc.get_policy_criteria(cpt=raw),
               svc.get_required_attachments(raw), svc.get_required_attachments(MRI_ID, raw)]
    assert all(same_as_json(r) for r in results)
    assert svc.policies[MRI_ID] == POLICY


# --- server.py (needs the MCP SDK) ---------------------------------------------------------------

@pytest.fixture
def mcp_server(svc):
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp_servers.payer_policy.server import build_server

    return build_server(svc)


def call(server, name, args):
    result = asyncio.run(server.call_tool(name, args))
    assert not result.is_error
    return result.structured_content


def test_mcp_lists_the_three_tools(mcp_server):
    tools = {t.name: t for t in asyncio.run(mcp_server.list_tools())}
    assert set(tools) == {"check_pa_required", "get_policy_criteria", "get_required_attachments"}
    schemas = {name: t.input_schema for name, t in tools.items()}
    assert sorted(schemas["check_pa_required"]["properties"]) == ["cpt", "payer", "product",
                                                                  "setting"]
    assert schemas["check_pa_required"]["required"] == ["cpt"]
    assert sorted(schemas["get_policy_criteria"]["properties"]) == ["cpt", "policy_id"]
    assert not schemas["get_policy_criteria"].get("required")
    assert schemas["get_required_attachments"]["required"] == ["policy_id"]
    assert all(t.description for t in tools.values())
    assert "never decides medical necessity" in mcp_server.instructions
    assert "never 'not required'" in mcp_server.instructions


@pytest.mark.parametrize("name, args", [
    ("check_pa_required", {"cpt": "72148"}),
    ("check_pa_required", {"cpt": "99213"}),
    ("check_pa_required", {"cpt": "72148", "product": "Medicare"}),
    ("check_pa_required", {"cpt": "72158", "setting": "outpatient", "payer": "Capital Health Plan"}),
    ("get_policy_criteria", {"cpt": "72149"}),
    ("get_policy_criteria", {"policy_id": MRI_ID}),
    ("get_policy_criteria", {}),
    ("get_required_attachments", {"policy_id": MRI_ID}),
    ("get_required_attachments", {"policy_id": MRI_ID, "criteria": "C1"}),
    ("get_required_attachments", {"policy_id": MRI_ID, "criteria": ["G2_orderer", "C5"]}),
    ("get_required_attachments", {"policy_id": "nope"}),
])
def test_mcp_tools_return_exactly_the_service_answer(mcp_server, svc, name, args):
    assert call(mcp_server, name, args) == getattr(svc, name)(**args)


def test_mcp_criteria_is_the_whole_policy(mcp_server):
    assert call(mcp_server, "get_policy_criteria", {"cpt": "72148"})["policy"] == POLICY


@pytest.mark.parametrize("name, args", [
    ("check_pa_required", {}),
    ("check_pa_required", {"cpt": 72148}),
    ("get_required_attachments", {"criteria": "C1"}),
    ("get_required_attachments", {"policy_id": MRI_ID, "criteria": 5}),
    ("no_such_tool", {}),
])
def test_mcp_rejects_badly_typed_or_missing_arguments(mcp_server, name, args):
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError):
        asyncio.run(mcp_server.call_tool(name, args))


def test_build_service_loads_every_policy_under_policies():
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp_servers.payer_policy.server import build_service

    service = build_service()
    assert sorted(service.policies) == sorted(load_policy(p)["policy_id"] for p in policy_files())
    assert service.policies[MRI_ID] == POLICY and service.require_reviewed is False
    assert build_service(require_reviewed=True).check_pa_required("72148")["status"] == "not_reviewed"


def test_a_broken_policy_stops_the_server_at_start_up(tmp_path, monkeypatch):
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp_servers.payer_policy import server

    broken = copy.deepcopy(POLICY)
    broken["criteria"][0]["supporting_documents"] = ["no_such_document"]
    path = tmp_path / "broken_policy.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    monkeypatch.setattr(server, "policy_files", lambda: [MRI, path])
    with pytest.raises(PolicyError):
        server.build_server()


@pytest.mark.parametrize("flags, status", [([], "found"), (["--require-reviewed"], "not_reviewed")])
def test_the_server_answers_over_stdio(flags, status):
    """Starts `python -m mcp_servers.payer_policy.server` as the orchestrator will."""
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install -e '.[services]')")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def session():
        params = StdioServerParameters(command=sys.executable, cwd=str(ROOT),
                                       args=["-m", "mcp_servers.payer_policy.server", *flags])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            init = await client.initialize()
            assert init.server_info.name == "payer_policy"
            bad = await client.call_tool("check_pa_required", {"cpt": 72148})
            assert bad.is_error
            good = await client.call_tool("check_pa_required", {"cpt": "72148"})
            assert not good.is_error
            return good.structured_content

    assert asyncio.run(asyncio.wait_for(session(), timeout=60))["status"] == status
