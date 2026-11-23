"""EHR MCP against a running HAPI loaded with data-v1 (README "Getting the data").

Skipped when HAPI is not reachable (CI has none). For every dev case it checks that get_conditions
returns every Condition HAPI holds for the patient, injected ones included, and that nothing in the
output marks which ones were planted. The test, not the server, reads the specs: only to find each
case's patient.
"""

import json
import pathlib
import re
import urllib.request

import pytest

from mcp_servers.ehr.hapi_client import DEFAULT_BASE, HapiClient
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


def dev_cases() -> list[tuple[str, str]]:
    """(case_id, patient id) for every assigned dev spec."""
    out = []
    for path in sorted((ROOT / "data" / "scenarios").glob("mri-*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        pf = spec["base_patient"]["patient_file"]
        if spec["split"] == "dev" and pf:
            out.append((spec["case_id"], UUID.findall(pf)[-1]))
    return out


@pytest.mark.parametrize("case_id,patient", dev_cases())
def test_get_conditions_is_complete_and_leaks_nothing(case_id, patient):
    client = HapiClient()
    raw = client.search("Condition", {"subject": f"Patient/{patient}"})
    injected = [r for r in raw if any(t.get("code") == "injected"
                                      for t in (r.get("meta") or {}).get("tag", []))]
    assert injected, f"{case_id}: no injected Condition in HAPI; is data-v1 loaded?"

    out = EHRService(client, OpaqueIds()).get_conditions(patient)
    assert out["count"] == len(raw)
    text = json.dumps(out)
    assert "pa-agent" not in text
    assert case_id not in text and not re.search(r"mri-\d{4}", text)
    assert not UUID.search(text), "a real FHIR id got through"
    # the planted low back pain diagnosis is still there, just unmarked
    assert any("back pain" in json.dumps(c["resource"].get("code", {})).lower()
               for c in out["conditions"])
