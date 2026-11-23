"""EHR MCP: sanitizing, paging and the get_conditions tool, against an in-memory fake HAPI.

The live check against a running HAPI with the data-v1 cases is tests/test_ehr_mcp_live.py.
"""

import asyncio
import json
import re

import pytest

from mcp_servers.ehr import hapi_client
from mcp_servers.ehr.hapi_client import HapiClient
from mcp_servers.ehr.sanitize import OpaqueIds, sanitize
from mcp_servers.ehr.service import EHRService

PATIENT = "42fdae00-1158-f714-5751-8f3726a0e404"
INJECTED_ID = "9f0b9268-03e4-5a79-82e9-b722c81e93d6"  # uuid5, like every injected resource
BASE_ID = "1c2d3e4f-aaaa-bbbb-cccc-000000000001"


def injected_condition() -> dict:
    return {
        "resourceType": "Condition", "id": INJECTED_ID,
        "meta": {"versionId": "1", "lastUpdated": "2026-11-23T01:26:39.334+00:00",
                 "tag": [{"system": "urn:pa-agent:case-id", "code": "mri-0001"},
                         {"system": "urn:pa-agent:tag", "code": "injected"}]},
        "identifier": [{"system": "urn:pa-agent:note-slot", "value": "mri-0001:note-0"},
                       {"system": "http://example.org/real", "value": "keep-me"}],
        "subject": {"reference": f"Patient/{PATIENT}"},
        "encounter": {"reference": "http://localhost:8080/fhir/Encounter/enc-9/_history/1"},
        "code": {"text": "Low back pain"},
        "onsetDateTime": "2025-11-24T09:00:00+00:00",
    }


def base_condition() -> dict:
    return {
        "resourceType": "Condition", "id": BASE_ID,
        "meta": {"versionId": "1", "lastUpdated": "2026-11-23T01:26:39.334+00:00"},
        "subject": {"reference": f"Patient/{PATIENT}"},
        "code": {"text": "Hypertension"},
        "onsetDateTime": "2019-03-01T09:00:00+00:00",
    }


class FakeHapi:
    """Answers Condition?subject=Patient/<id> from a fixed list, like HapiClient.search."""

    def __init__(self, resources: list[dict]):
        self.resources = resources
        self.searches: list[tuple[str, dict]] = []

    def search(self, rtype: str, params: dict) -> list[dict]:
        self.searches.append((rtype, params))
        return [r for r in self.resources if r["resourceType"] == rtype
                and r.get("subject", {}).get("reference") == params.get("subject")]


def assert_no_leak(output: dict, *real_ids: str) -> None:
    text = json.dumps(output)
    assert "pa-agent" not in text
    assert not re.search(r"mri-\d{4}", text)
    for rid in real_ids:
        assert rid not in text


# --- sanitize ------------------------------------------------------------------------------------

def test_sanitize_drops_meta_local_tags_and_identifiers_and_keeps_the_rest():
    clean = sanitize(injected_condition(), ids=None)
    assert "meta" not in clean
    assert clean["identifier"] == [{"system": "http://example.org/real", "value": "keep-me"}]
    assert clean["id"] == INJECTED_ID  # ids=None keeps real ids
    assert clean["code"] == {"text": "Low back pain"}
    assert_no_leak(clean)


def test_sanitize_strips_local_marks_nested_anywhere():
    r = {"resourceType": "DocumentReference", "id": "d1",
         "content": [{"attachment": {"contentType": "text/plain"},
                      "format": {"tag": [{"system": "urn:pa-agent:tag", "code": "injected"}]}}],
         "author": [{"identifier": [{"system": "urn:pa-agent:roster", "value": "dr-07"}]}]}
    clean = sanitize(r, ids=None)
    assert clean["content"][0] == {"attachment": {"contentType": "text/plain"}, "format": {}}
    assert clean["author"] == [{}]


def test_sanitize_never_changes_the_input():
    original = injected_condition()
    sanitize(original, OpaqueIds(b"k"))
    assert original == injected_condition()


def test_opaque_ids_are_uniform_stable_and_reversible_only_inside():
    ids = OpaqueIds(b"secret")
    a = ids.to_opaque("Condition", INJECTED_ID)
    b = ids.to_opaque("Condition", BASE_ID)
    assert a == ids.to_opaque("Condition", INJECTED_ID)  # stable within a run
    assert re.fullmatch(r"x[0-9a-f]{20}", a) and re.fullmatch(r"x[0-9a-f]{20}", b)
    assert ids.to_real("Condition", a) == INJECTED_ID
    assert ids.to_real("Condition", "x" + "0" * 20) is None
    assert OpaqueIds(b"other").to_opaque("Condition", INJECTED_ID) != a  # keyed per server


def test_references_are_rewritten_with_the_same_opaque_ids():
    ids = OpaqueIds(b"secret")
    clean = sanitize(injected_condition(), ids)
    assert clean["subject"]["reference"] == f"Patient/{ids.to_opaque('Patient', PATIENT)}"
    assert clean["encounter"]["reference"] == f"Encounter/{ids.to_opaque('Encounter', 'enc-9')}"
    assert_no_leak(clean, INJECTED_ID, PATIENT, "enc-9")


# --- the service ---------------------------------------------------------------------------------

def test_get_conditions_returns_clean_records_oldest_first():
    fake = FakeHapi([injected_condition(), base_condition()])
    svc = EHRService(fake, OpaqueIds(b"secret"))
    out = svc.get_conditions(PATIENT)

    assert fake.searches == [("Condition", {"subject": f"Patient/{PATIENT}"})]
    assert out["count"] == 2
    assert [c["resource"]["code"]["text"] for c in out["conditions"]] == [
        "Hypertension", "Low back pain"]  # by onset, not by load order
    for rec in out["conditions"]:
        assert set(rec) == {"resource_id", "source_system", "last_updated", "resource"}
        assert rec["source_system"] == "hapi-fhir"
        assert rec["last_updated"] == "2026-11-23T01:26:39.334+00:00"
        assert rec["resource_id"] == f"Condition/{rec['resource']['id']}"
        assert rec["resource"]["subject"]["reference"] == out["patient_id"]
    assert_no_leak(out, INJECTED_ID, BASE_ID, PATIENT)


def test_get_conditions_accepts_the_opaque_patient_id_it_handed_out():
    fake = FakeHapi([injected_condition(), base_condition()])
    svc = EHRService(fake, OpaqueIds(b"secret"))
    first = svc.get_conditions(f"Patient/{PATIENT}")
    again = svc.get_conditions(first["patient_id"])
    assert again == first
    assert fake.searches[1] == ("Condition", {"subject": f"Patient/{PATIENT}"})


def test_opaque_ids_can_be_switched_off_but_tags_are_still_stripped():
    svc = EHRService(FakeHapi([injected_condition()]), opaque_ids=False)
    out = svc.get_conditions(PATIENT)
    assert out["patient_id"] == f"Patient/{PATIENT}"
    assert out["conditions"][0]["resource_id"] == f"Condition/{INJECTED_ID}"
    assert_no_leak(out)


def test_unknown_patient_gives_an_empty_list():
    out = EHRService(FakeHapi([injected_condition()]), OpaqueIds(b"k")).get_conditions("nobody")
    assert out["count"] == 0 and out["conditions"] == []


# --- the HAPI client -----------------------------------------------------------------------------

def test_search_follows_every_next_page(monkeypatch):
    pages = {
        "first": {"entry": [{"resource": {"id": "1"}}, {"resource": {"id": "2"}}],
                  "link": [{"relation": "next", "url": "page-2"}]},
        "page-2": {"entry": [{"resource": {"id": "3"}}], "link": [{"relation": "self"}]},
    }
    seen = []

    def fake_get(self, url):
        seen.append(url)
        return pages["first"] if url.startswith("http://hapi.test/fhir/Condition?") else pages[url]

    monkeypatch.setattr(HapiClient, "_get", fake_get)
    found = HapiClient("http://hapi.test/fhir/").search("Condition", {"subject": "Patient/p1"})
    assert [r["id"] for r in found] == ["1", "2", "3"]
    assert seen[0] == "http://hapi.test/fhir/Condition?subject=Patient%2Fp1&_count=200"
    assert seen[1] == "page-2"


def test_unreachable_hapi_raises_a_clear_error():
    client = HapiClient("http://127.0.0.1:9/fhir", timeout=1)
    with pytest.raises(hapi_client.HapiError, match="cannot reach HAPI"):
        client.search("Condition", {"subject": "Patient/p1"})


# --- the MCP server ------------------------------------------------------------------------------

def test_mcp_tool_wraps_the_service():
    pytest.importorskip("mcp", reason="needs the MCP SDK (pip install 'mcp>=2,<3')")
    from mcp_servers.ehr.server import build_server

    svc = EHRService(FakeHapi([injected_condition(), base_condition()]), OpaqueIds(b"secret"))
    server = build_server(svc)
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert set(tools) == {"get_conditions"}

    result = asyncio.run(server.call_tool("get_conditions", {"patient_id": PATIENT}))
    assert not result.is_error
    assert result.structured_content["count"] == 2
    assert_no_leak(result.structured_content, INJECTED_ID, BASE_ID, PATIENT)
