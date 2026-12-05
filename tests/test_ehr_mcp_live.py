"""EHR MCP against a running HAPI loaded with data-v1 (README "Getting the data").

Skipped when HAPI is not reachable (CI has none). For every dev case it checks that each tool returns
everything HAPI holds for the patient, injected resources included, that nothing in the output marks
which ones were planted, and that every committed note comes back byte-for-byte through
get_document_text. The test, not the server, reads the specs (to find each case's patient) and
data/notes/ (to compare the notes).
"""

import base64
import json
import pathlib
import re
import urllib.request

import pytest

from mcp_servers.ehr.hapi_client import DEFAULT_BASE, HapiClient, HapiError
from mcp_servers.ehr.sanitize import OpaqueIds
from mcp_servers.ehr.service import EHRService

ROOT = pathlib.Path(__file__).resolve().parent.parent
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _hapi_up() -> bool:
    try:
        with urllib.request.urlopen(f"{DEFAULT_BASE}/metadata", timeout=2):
            return True
    except OSError:  # URLError, connection refused, timeout
        return False


pytestmark = pytest.mark.skipif(not _hapi_up(), reason=f"no HAPI at {DEFAULT_BASE}")


def assigned_cases(split: str | None) -> list[tuple[str, str]]:
    """(case_id, patient id) for every assigned spec, of one split or (None) of both."""
    out = []
    for path in sorted((ROOT / "data" / "scenarios").glob("mri-*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        pf = spec["base_patient"]["patient_file"]
        if pf and split in (None, spec["split"]):
            out.append((spec["case_id"], UUID.findall(pf)[-1]))
    return out


def dev_cases() -> list[tuple[str, str]]:
    return assigned_cases("dev")


def injected(resources: list[dict]) -> list[dict]:
    return [r for r in resources if any(t.get("code") == "injected"
                                        for t in (r.get("meta") or {}).get("tag", []))]


PLAIN_REFERENCE = re.compile(r"[A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64}")


def references(node) -> list[str]:
    if isinstance(node, dict):
        own = [node["reference"]] if isinstance(node.get("reference"), str) else []
        return own + [r for v in node.values() for r in references(v)]
    if isinstance(node, list):
        return [r for v in node for r in references(v)]
    return []


def assert_clean(case_id: str, output: dict, opaque: bool = False) -> None:
    text = json.dumps(output)
    assert "pa-agent" not in text, f"{case_id}: a pa-agent mark got through"
    assert not re.search(r"mri-\d{4}", text), f"{case_id}: a case id got through"
    assert '"meta"' not in text, f"{case_id}: meta got through"
    if opaque:
        assert not UUID.search(text), f"{case_id}: a real FHIR id got through"
    odd = [r for r in references(output) if not PLAIN_REFERENCE.fullmatch(r)
           and not r.startswith(("#", "Practitioner?", "Organization?", "Location?"))]
    assert not odd, f"{case_id}: references not in Type/id form: {odd[:3]}"


def loaded_patient(client: HapiClient, case_id: str, patient: str) -> None:
    """Skip a case whose patient isn't in this HAPI (main may list cases from a newer release)."""
    try:
        client.read("Patient", patient)
    except HapiError as e:
        if e.status in (404, 410):
            pytest.skip(f"{case_id}: patient not loaded in this HAPI")
        raise


@pytest.mark.parametrize("case_id,patient", dev_cases())
def test_every_tool_is_complete_and_leaks_nothing(case_id, patient):
    client = HapiClient()
    loaded_patient(client, case_id, patient)
    svc = EHRService(client)  # the default: real ids
    subject = {"subject": f"Patient/{patient}"}

    raw_conditions = client.search("Condition", subject)
    assert injected(raw_conditions), f"{case_id}: no injected Condition; is data-v1 loaded?"
    conditions = svc.get_conditions(patient)
    assert conditions["count"] == len(raw_conditions)
    assert any("back pain" in json.dumps(c["resource"].get("code", {})).lower()
               for c in conditions["conditions"])
    assert_clean(case_id, conditions)

    raw_meds = client.search("MedicationRequest", subject)
    meds = svc.get_medications(patient)
    assert meds["count"] == len(raw_meds)
    for m in meds["medications"]:  # every request names its drug one way or the other
        assert m["medication"] or m["resource"].get("medicationCodeableConcept")
    assert_clean(case_id, meds)

    raw_obs = client.search("Observation", subject)
    obs = svc.get_observations(patient)
    assert obs["count"] == len(raw_obs)
    assert_clean(case_id, obs)
    vitals = svc.get_observations(patient, category="vital-signs")
    assert 0 < vitals["count"] < obs["count"]

    raw_docs = client.search("DocumentReference", subject)
    docs = svc.get_documents(patient)
    assert docs["count"] == len(raw_docs)
    assert_clean(case_id, docs)
    assert "\"data\"" not in json.dumps(docs)

    # every document's text equals the raw decode, and every committed note is among them
    raw_texts = sorted(base64.b64decode(c["attachment"]["data"]).decode("utf-8")
                       for d in raw_docs for c in d["content"][:1] if c["attachment"].get("data"))
    texts = []
    for d in docs["documents"]:
        if d["has_text"]:
            out = svc.get_document_text(d["resource_id"])
            assert out["found"] is True
            assert_clean(case_id, {k: v for k, v in out.items() if k != "text"})
            texts.append(out["text"])
    assert sorted(texts) == raw_texts
    notes = sorted((ROOT / "data" / "notes" / case_id).glob("note-*.txt"))
    assert notes, f"{case_id}: no committed notes"
    for note in notes:
        assert note.read_bytes().decode("utf-8") in texts, f"{case_id}: {note.name} not served"


@pytest.mark.parametrize("case_id,patient", dev_cases())
def test_opaque_mode_hides_every_real_id(case_id, patient):
    """The option for callers that show records to a model directly."""
    client = HapiClient()
    loaded_patient(client, case_id, patient)
    svc = EHRService(client, OpaqueIds())
    for out in (svc.get_conditions(patient), svc.get_medications(patient),
                svc.get_observations(patient), svc.get_documents(patient)):
        assert_clean(case_id, out, opaque=True)


@pytest.mark.parametrize("case_id,patient", dev_cases())
def test_get_chart_gives_load_chart_what_the_built_bundle_does(case_id, patient):
    """get_chart, read by the extractor's own load_chart, against the case's built bundle (the
    test may read it; the server never does): same patient, order and notes, and every note's
    author has a specialty, which the built bundle alone can't give for Synthea's practitioners."""
    from agent.extraction.chart import load_chart, practitioner, resolve

    built_path = ROOT / "data" / "synthea" / "built" / f"{case_id}.json"
    if not built_path.exists():
        pytest.skip(f"{case_id}: no built bundle (data release not unpacked)")
    client = HapiClient()
    loaded_patient(client, case_id, patient)
    bundle = EHRService(client).get_chart(patient)
    assert_clean(case_id, bundle)
    assert "Provenance" not in {e["resource"]["resourceType"] for e in bundle["entry"]}

    got = load_chart(bundle)
    want = load_chart(json.loads(built_path.read_text(encoding="utf-8")))
    assert (got.patient_id, got.birth_date, got.sex, got.order_date) == (
        want.patient_id, want.birth_date, want.sex, want.order_date)
    assert [(n.ref, n.date, n.text) for n in got.notes] == [
        (n.ref, n.date, n.text) for n in want.notes]
    for n in got.notes:
        if n.author:
            assert n.specialty, f"{case_id}: {n.ref} by {n.author} has no specialty"

    # the orderer gate: the MRI order's requester and credential (DC in mri-0005) as built
    def orderer(chart):
        order = next(r for r in chart.of_type("ServiceRequest")
                     if any(c.get("code") in {"72148", "72149", "72158"}
                            for c in r.get("code", {}).get("coding", [])))
        assert resolve(chart, order["requester"]) is not None
        return practitioner(chart, order["requester"])

    name, credential, specialty = orderer(got)
    assert credential, f"{case_id}: the orderer has no credential"
    assert (name, credential, specialty) == orderer(want)


@pytest.mark.parametrize("case_id,patient", assigned_cases(None))
def test_get_chart_is_whole_for_every_loaded_case(case_id, patient):
    """Every case in the running HAPI (data-v2: 73, both splits). Structure only: the chart's
    notes and spec are never read here, so test-split content stays unseen."""
    from mcp_servers.ehr.service import _literal_references

    client = HapiClient()
    loaded_patient(client, case_id, patient)
    bundle = EHRService(client).get_chart(patient)
    assert_clean(case_id, bundle)
    resources = [e["resource"] for e in bundle["entry"]]
    by_ref = {f"{r['resourceType']}/{r['id']}": r for r in resources}

    missing = {r for r in _literal_references(resources) - set(by_ref)
               if r.split("/")[0] in ("Practitioner", "Medication", "Organization", "Location")}
    assert not missing, f"{case_id}: references to resources not in the chart: {sorted(missing)[:3]}"
    text = json.dumps(bundle)
    assert not re.search(r'"(managingOrganization|organization)": \{"identifier"', text), \
        f"{case_id}: an identifier-only organization reference is left"

    payers = {by_ref[p["reference"]].get("name") for r in resources
              if r["resourceType"] == "Coverage" for p in r.get("payor", [])
              if p.get("reference") in by_ref}
    assert "Capital Health Plan" in payers, f"{case_id}: no Capital Health Plan payer ({payers})"
