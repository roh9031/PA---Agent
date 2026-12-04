import copy
import json
import urllib.parse

import pytest

from data.generators import fhir_builder as fb
from scripts import load_hapi as lh

NOTE_TAG = {"system": fb.TAG_SYSTEM, "code": "note-slot"}


class FakeHapi:
    """An in-memory FHIR server with just enough behaviour for the loader: PUT by id, conditional
    create on identifier, `_id` / `_tag` / `identifier` searches with `_summary=count`, and reads."""

    def __init__(self):
        self.store: dict[tuple[str, str], dict] = {}
        self.calls: list[str] = []
        self.next_id = 0

    def wait_ready(self):
        return "FakeHapi 0"

    def post_bundle(self, bundle):
        self.calls.append(bundle["entry"][0]["resource"]["resourceType"]
                          if bundle["type"] == "batch" else
                          next(e["resource"]["id"] for e in bundle["entry"]
                               if e["resource"]["resourceType"] == "Patient"))
        out = []
        for e in bundle["entry"]:
            r, req = copy.deepcopy(e["resource"]), e["request"]
            if req["method"] == "PUT":
                rtype, rid = req["url"].split("/")
                self.store[(rtype, rid)] = r
            elif "ifNoneExist" in req:
                if not self._search(r["resourceType"], req["ifNoneExist"]):
                    self.store[(r["resourceType"], r["id"])] = r
            else:  # a plain POST creates a new resource every time, as a real server does
                self.next_id += 1
                self.store[(r["resourceType"], f"srv-{self.next_id}")] = {**r, "id": f"srv-{self.next_id}"}
            out.append({"response": {"status": "201 Created"}})
        return {"entry": out}

    def _search(self, rtype, query):
        params = dict(urllib.parse.parse_qsl(query))
        hits = [r for (t, _), r in self.store.items() if t == rtype]
        if "_id" in params:
            ids = set(params["_id"].split(","))
            hits = [r for r in hits if r["id"] in ids]
        if "_tag" in params:
            system, code = params["_tag"].split("|")
            hits = [r for r in hits if {"system": system, "code": code}
                    in r.get("meta", {}).get("tag", [])]
        if "identifier" in params:
            system, _, value = params["identifier"].partition("|")
            hits = [r for r in hits if any(i.get("system") == system and value in ("", i.get("value"))
                                           for i in r.get("identifier", []))]
        return hits

    def get(self, path):
        if "?" not in path:
            rtype, rid = path.split("/")
            return self.store[(rtype, rid)]
        rtype, query = path.split("?", 1)
        hits = self._search(rtype, query)
        if "_summary=count" in query:
            return {"total": len(hits)}
        return {"entry": [{"resource": r} for r in hits]}


def entry(rtype, rid, *, cond=None, tags=(), **fields):
    req = {"method": "POST", "url": rtype, **({"ifNoneExist": cond} if cond else {})}
    return {"fullUrl": f"urn:uuid:{rid}", "request": req,
            "resource": {"resourceType": rtype, "id": rid, **({"meta": {"tag": list(tags)}} if tags
                                                               else {}), **fields}}


def case_bundle(case="mri-9001", note_data="bm90ZQ=="):
    injected = ({"system": fb.TAG_SYSTEM, "code": "injected"}, {"system": fb.CASE_SYSTEM, "code": case})
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        entry("Patient", "p-1"),
        entry("Encounter", "e-1"),
        entry("Practitioner", "pr-1", cond="identifier=urn:pa-agent:practitioner|pcp-md-01",
              tags=injected, identifier=[{"system": "urn:pa-agent:practitioner", "value": "pcp-md-01"}]),
        entry("Condition", "c-1", tags=injected),
        entry("DocumentReference", "d-1", tags=(*injected, NOTE_TAG),
              content=[{"attachment": {"contentType": "text/plain", "data": note_data}}]),
    ]}


def support(tmp_path):
    hospital = {"resourceType": "Bundle", "type": "batch", "entry": [
        entry("Organization", "o-1", cond="identifier=https://github.com/synthetichealth/synthea|o-1",
              identifier=[{"system": "https://github.com/synthetichealth/synthea", "value": "o-1"}])]}
    practitioner = {"resourceType": "Bundle", "type": "batch", "entry": [
        entry("Practitioner", "sp-1", cond="identifier=http://hl7.org/fhir/sid/us-npi|999",
              identifier=[{"system": "http://hl7.org/fhir/sid/us-npi", "value": "999"}]),
        entry("PractitionerRole", "sr-1")]}
    for name, b in zip(lh.SUPPORT_FILES, (hospital, practitioner), strict=True):
        (tmp_path / name).write_text(json.dumps(b), encoding="utf-8")
    return tmp_path


def test_prepare_makes_plain_posts_idempotent_puts():
    out = lh.prepare(case_bundle())
    reqs = {e["resource"]["id"]: e["request"] for e in out["entry"]}
    assert reqs["p-1"] == {"method": "PUT", "url": "Patient/p-1"}
    assert reqs["pr-1"]["method"] == "POST" and "ifNoneExist" in reqs["pr-1"]  # conditional kept
    bad = case_bundle()
    del bad["entry"][1]["resource"]["id"]
    with pytest.raises(lh.LoadError, match="has no id"):
        lh.prepare(bad)


def test_refuses_a_bundle_with_empty_note_slots():
    with pytest.raises(lh.LoadError, match="empty note slot"):
        lh.check_loadable("mri-9001", case_bundle(note_data=""))
    lh.check_loadable("mri-9001", case_bundle())


def test_load_twice_creates_no_duplicates_and_verifies(tmp_path):
    pool, server = support(tmp_path), FakeHapi()
    for _ in range(2):
        lh.load_support(server, pool, log=lambda *a: None)
        lh.load_case(server, "mri-9001", case_bundle())
    assert len(server.store) == 8  # 5 case resources + 3 support resources, each once
    assert lh.verify_support(server, pool) == []
    row = lh.verify_case(server, "mri-9001", case_bundle())
    assert row["ok"], row["problems"]
    assert (row["by_id"], row["conditional"], row["injected"], row["notes"]) == \
        ("4/4", "1/1", "2/2", "1/1")


def test_verification_catches_missing_resources_duplicates_and_changed_notes(tmp_path):
    server = FakeHapi()
    lh.load_case(server, "mri-9001", case_bundle())
    del server.store[("Condition", "c-1")]
    server.store[("Practitioner", "dupe")] = {**server.store[("Practitioner", "pr-1")], "id": "dupe"}
    server.store[("DocumentReference", "d-1")]["content"][0]["attachment"]["data"] = "b3RoZXI="
    row = lh.verify_case(server, "mri-9001", case_bundle())
    assert not row["ok"]
    text = " ".join(row["problems"])
    assert "Condition missing" in text and "matches 2" in text and "text differs" in text


def test_main_refuses_before_touching_the_server_and_loads_support_first(tmp_path, monkeypatch):
    (tmp_path / "pool_dir").mkdir()
    built, pool, server = tmp_path / "built", support(tmp_path / "pool_dir"), FakeHapi()
    built.mkdir()
    monkeypatch.setattr(lh, "FhirClient", lambda base: server)
    (built / "mri-9001.json").write_text(json.dumps(case_bundle(note_data="")), encoding="utf-8")
    assert lh.main(["--built-dir", str(built), "--pool-dir", str(pool)]) == 1
    assert server.calls == []  # nothing was sent
    (built / "mri-9001.json").write_text(json.dumps(case_bundle()), encoding="utf-8")
    assert lh.main(["--built-dir", str(built), "--pool-dir", str(pool)]) == 0
    assert server.calls == ["Organization", "Practitioner", "p-1"]  # hospital, practitioner, case


def test_skip_empty_loads_the_filled_cases_and_lists_the_rest(tmp_path, monkeypatch, capsys):
    (tmp_path / "pool_dir").mkdir()
    built, pool, server = tmp_path / "built", support(tmp_path / "pool_dir"), FakeHapi()
    built.mkdir()
    monkeypatch.setattr(lh, "FhirClient", lambda base: server)
    (built / "mri-9001.json").write_text(json.dumps(case_bundle()), encoding="utf-8")
    (built / "mri-9002.json").write_text(json.dumps(case_bundle(note_data="")), encoding="utf-8")
    args = ["--built-dir", str(built), "--pool-dir", str(pool)]
    assert lh.main(args) == 1 and server.calls == []  # still refused without the flag
    assert lh.main([*args, "--skip-empty"]) == 0
    out = capsys.readouterr().out
    assert "skipping 1 case(s) with empty note slots: mri-9002" in out and "1/1 cases verified" in out
