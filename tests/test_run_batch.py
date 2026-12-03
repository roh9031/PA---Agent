import copy
import json
import pathlib

import pytest

from data.generators import select_base_patients as sel
from scripts import run_batch as rb

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"
PATIENT = "Alan10_Clean20_aaaa.json"  # male, born 1996-03-01, last clinical date 2026-05-10


@pytest.fixture
def env(tmp_path) -> dict:
    index, pool, scen, out = (tmp_path / d for d in ("index", "pool", "scenarios", "built"))
    for d in (index, pool, scen):
        d.mkdir()
    (pool / PATIENT).write_bytes((FIXTURES / PATIENT).read_bytes())
    (index / "curated.txt").write_text(
        "# test\ncategory\tfile\tage_at_reference\tgender\tsize_bytes\tmax_clinical_date\tflags\n"
        f"clean\t{PATIENT}\t30\tmale\t1\t2026-05-10\t-\n", encoding="utf-8")
    (index / "patients.jsonl").write_text(json.dumps(
        {"file": PATIENT, "gender": "male", "birth_date": "1996-03-01",
         "max_clinical_date": "2026-05-10"}) + "\n", encoding="utf-8")
    (index / "payers.jsonl").write_text(json.dumps({"file": PATIENT, "claims": []}) + "\n",
                                        encoding="utf-8")
    return {"index": index, "pool": pool, "scen": scen, "out": out}


def add_spec(env: dict, case_id: str, **changes) -> pathlib.Path:
    """An unassigned copy of mri-0001's story, in the fixture patient's split and age."""
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    s = {k: v for k, v in s.items() if k != "expected"} | {
        "case_id": case_id, "split": sel.split_of(PATIENT), "mri_request_date": None}
    s["base_patient"] |= {"age_range": {"min": 25, "max": 35}, "age_at_request": None,
                          "patient_file": None}
    for key, value in changes.items():
        s[key] = value
    path = env["scen"] / f"{case_id}.json"
    path.write_text(json.dumps(s), encoding="utf-8")
    return path


def run(env: dict) -> dict:
    return rb.run(env["scen"], env["index"], env["pool"], env["out"])


def test_batch_assigns_labels_and_builds(env):
    path = add_spec(env, "mri-1001")
    r = run(env)
    spec = json.loads(path.read_text(encoding="utf-8"))
    assert r["assigned"] == [("mri-1001", PATIENT, 30, spec["mri_request_date"])]
    assert spec["expected"]["expected_decision"] == "APPROVED"
    assert (env["out"] / "mri-1001.json").exists()
    assert not (r["mismatches"] or r["build_failures"] or r["unassigned"] or r["tag_errors"])
    assert "Final decisions:" in rb.render(r)


def test_batch_reports_preview_mismatch(env, monkeypatch):
    add_spec(env, "mri-1001")
    real = rb.gt.preview_expected

    def wrong_preview(spec, config=None):
        return copy.deepcopy(real(spec, config)) | {"expected_decision": "DENIED",
                                                    "denial_reason": "criteria_not_met"}
    monkeypatch.setattr(rb.gt, "preview_expected", wrong_preview)
    r = run(env)
    assert r["mismatches"] == [("mri-1001", "DENIED (criteria_not_met)", "APPROVED")]


def test_batch_reports_build_failures(env):
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    late_order = [{"specialty": "pcp", "days_before_request": 95},
                  {"specialty": "orthopedics", "days_before_request": 30}]  # 30 > 14 days
    add_spec(env, "mri-1001", evaluations=late_order, tags=s["tags"])
    r = run(env)
    assert "must be within 14 days" in r["build_failures"]["mri-1001"]


def test_batch_reports_specs_no_patient_fits(env):
    path = add_spec(env, "mri-1001")
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["base_patient"]["age_range"] = {"min": 60, "max": 70}  # the only patient is 30
    path.write_text(json.dumps(spec), encoding="utf-8")
    r = run(env)
    assert r["unassigned"] == ["mri-1001"] and r["assigned"] == []
    assert "aged 60-70" in r["selector_log"]


def test_batch_cli_exit_status(env):
    add_spec(env, "mri-1001")
    args = ["--scenarios-dir", str(env["scen"]), "--index-dir", str(env["index"]),
            "--pool-dir", str(env["pool"]), "--out-dir", str(env["out"])]
    assert rb.main(args) == 0


def test_batch_reembeds_saved_notes_after_a_rebuild(env, tmp_path):
    """A rebuild empties the note slots; the batch puts saved notes back without a model call."""
    from data.generators import fhir_builder as fb
    from data.generators import note_writer as nw
    path = add_spec(env, "mri-1001")
    run(env)  # assigns and builds: every slot empty
    spec = json.loads(path.read_text(encoding="utf-8"))
    built = json.loads((env["out"] / "mri-1001.json").read_text(encoding="utf-8"))
    slots = nw.slots_from_bundle(spec, built)
    notes = tmp_path / "notes"
    for slot in slots[:-1]:
        nw.save_note(notes / "mri-1001", {"text": "a note", "meta": {"slot": slot}})
    r = rb.run(env["scen"], env["index"], env["pool"], env["out"], notes_dir=notes)
    assert "mri-1001" in r["note_problems"] and not r["reembedded"]  # one note missing
    last = slots[-1]
    nw.save_note(notes / "mri-1001", {"text": "last note", "meta": {"slot": last}})
    r = rb.run(env["scen"], env["index"], env["pool"], env["out"], notes_dir=notes)
    assert r["reembedded"] == ["mri-1001"] and not r["note_problems"]
    built = json.loads((env["out"] / "mri-1001.json").read_text(encoding="utf-8"))
    assert not fb.empty_note_slots(built)
