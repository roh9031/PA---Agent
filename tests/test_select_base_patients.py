import copy
import csv
import json
import pathlib
from datetime import date, timedelta

import pytest
from jsonschema import Draft202012Validator

from data.generators import select_base_patients as sel
from data.generators.build_patient_index import age_on
from data.generators.ground_truth import compute_expected

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"


def patient(file, *, gender="female", birth="1980-08-15", max_clinical="2026-08-01",
            category="clean", flags=(), split="dev") -> dict:
    return {"file": file, "gender": gender, "birth_date": birth, "max_clinical_date": max_clinical,
            "category": category, "flags": list(flags), "split": split}


def spec(case_id, *, ages=(45, 45), sex="any", allowed=(), split="dev", seed=1) -> dict:
    return {"case_id": case_id, "seed": seed, "split": split,
            "base_patient": {"age_range": {"min": ages[0], "max": ages[1]}, "age_at_request": None,
                             "sex": sex, "allowed_confounders": list(allowed),
                             "patient_file": None}}


# --- split ---------------------------------------------------------------------------------------

def test_split_is_stable_and_about_twenty_percent():
    names = [f"Patient{i}_x.json" for i in range(2000)]
    first = [sel.split_of(n) for n in names]
    assert first == [sel.split_of(n) for n in names]
    assert 0.17 < first.count("dev") / len(names) < 0.23


def test_split_does_not_depend_on_pool_order():
    names = ["a.json", "b.json", "c.json"]
    assert {n: sel.split_of(n) for n in names} == {n: sel.split_of(n) for n in reversed(names)}


# --- request date --------------------------------------------------------------------------------

def test_exact_age_request_dates_respect_birthday():
    dates = sel.valid_request_dates("1980-08-15", "2026-08-01", 45, 45)
    assert dates[0] == date(2026, 8, 1) and dates[-1] == date(2026, 8, 14)  # turns 46 on 8/15
    assert all(age_on("1980-08-15", d) == 45 for d in dates)
    after = sel.valid_request_dates("1980-08-15", "2026-08-01", 46, 46)
    assert after[0] == date(2026, 8, 15) and after[-1] == date(2026, 8, 31)


def test_age_range_covers_whole_window_across_birthday():
    dates = sel.valid_request_dates("1980-08-15", "2026-08-01", 40, 50)
    assert dates[0] == date(2026, 8, 1) and dates[-1] == date(2026, 8, 31)


def test_no_request_date_when_range_unreachable_in_window():
    assert sel.valid_request_dates("1980-08-15", "2026-08-01", 47, 60) == []
    assert sel.valid_request_dates("1980-08-15", "2026-08-01", 30, 44) == []


# --- matching ------------------------------------------------------------------------------------

@pytest.mark.parametrize("s, p, ok", [
    (spec("a"), patient("p"), True),
    (spec("a", sex="male"), patient("p", gender="female"), False),
    (spec("a", split="test"), patient("p", split="dev"), False),
    (spec("a"), patient("p", category="cancer"), False),  # clean spec, confounded patient
    (spec("a", allowed=["cancer"]), patient("p", category="cancer"), True),
    (spec("a", allowed=["cancer"]), patient("p"), False),  # confounder spec needs the confounder
    (spec("a", allowed=["cancer"]), patient("p", category="hiv"), False),
    (spec("a"), patient("p", flags=["seizure_or_concussion_history"]), False),  # dev avoids flags
    (spec("a", split="test"), patient("p", split="test", flags=["seizure_or_concussion_history"]),
     True),
])
def test_fits(s, p, ok):
    assert sel.fits(s, p) is ok


def test_selected_date_satisfies_rule():
    chosen, failures, _ = sel.select([spec("a")], [patient("p")])
    p, req = chosen["a"]
    assert not failures
    assert date(2026, 8, 1) <= req <= date(2026, 8, 1) + timedelta(days=sel.REQUEST_WINDOW_DAYS)
    assert age_on(p["birth_date"], req) == 45


def test_patient_never_used_twice():
    chosen, failures, _ = sel.select([spec("a"), spec("b")], [patient("p")])
    assert set(chosen) == {"a"}
    assert "no unused dev patient" in failures["b"]


def test_age_range_picks_any_age_inside_it():
    pool = [patient("p40", birth="1986-01-01"), patient("p60", birth="1966-01-01")]
    chosen, failures, _ = sel.select([spec("a", ages=(35, 45))], pool)
    p, req = chosen["a"]
    assert not failures and p["file"] == "p40" and age_on(p["birth_date"], req) == 40


def test_exact_age_failure_is_reported_not_bent():
    chosen, failures, _ = sel.select([spec("a", ages=(50, 50))], [patient("p")])
    assert not chosen and "aged 50 within 30 days" in failures["a"]
    _, failures, _ = sel.select([spec("a", ages=(50, 60))], [patient("p")])
    assert "aged 50-60 within 30 days" in failures["a"]


def test_inverted_age_range_reported():
    _, failures, _ = sel.select([spec("a", ages=(50, 40))], [patient("p")])
    assert failures["a"] == "age_range min 50 > max 40"


def test_unknown_confounder_category_reported():
    _, failures, _ = sel.select([spec("a", allowed=["lupus"])], [patient("p")])
    assert "unknown confounder categories ['lupus']" in failures["a"]


def test_deterministic_and_seed_sensitive():
    pool = [patient(f"p{i}") for i in range(30)]
    specs = [spec(f"c{i}") for i in range(5)]

    def run(seed):
        return {k: (p["file"], d) for k, (p, d) in sel.select(specs, pool, seed)[0].items()}

    assert run(0) == run(0)
    assert run(0) != run(1)


def test_adding_a_later_spec_keeps_earlier_assignments():
    pool = [patient(f"p{i}") for i in range(30)]
    before, _, _ = sel.select([spec("c1"), spec("c2")], pool)
    after, _, _ = sel.select([spec("c1"), spec("c2"), spec("c3")], pool)
    assert {k: after[k] for k in before} == before


# --- locking -------------------------------------------------------------------------------------

def assigned(s: dict, p: dict, req: str) -> dict:
    """Mark spec `s` as already assigned to patient `p` on `req`."""
    s["base_patient"] |= {"patient_file": p["file"],
                          "age_at_request": age_on(p["birth_date"], date.fromisoformat(req))}
    s["mri_request_date"] = req
    return s


def test_assigned_spec_is_locked():
    pool = [patient(f"p{i}") for i in range(10)]
    s = assigned(spec("a"), pool[7], "2026-08-05")
    chosen, failures, locked = sel.select([s], pool, seed=99)
    assert locked == {"a"} and not failures
    assert chosen["a"] == (pool[7], date(2026, 8, 5))


def test_locked_patient_never_given_to_another_spec():
    pool = [patient("p0"), patient("p1")]
    a = assigned(spec("b-late"), pool[0], "2026-08-05")  # sorts after "a", still reserves p0
    chosen, failures, _ = sel.select([spec("a"), a], pool)
    assert chosen["a"][0]["file"] == "p1" and not failures
    _, failures, _ = sel.select([spec("a"), a], [pool[0]])
    assert "no unused dev patient" in failures["a"]


def test_invalid_locked_assignment_reported_but_kept():
    pool = [patient("p0", gender="female")]
    s = assigned(spec("a", sex="male"), pool[0], "2026-08-05")  # spec edited after assignment
    chosen, failures, locked = sel.select([s], pool)
    assert "a" in locked and "a" not in chosen
    assert "--reassign a" in failures["a"]
    assert s["base_patient"]["patient_file"] == "p0"  # select() never mutates specs


@pytest.mark.parametrize("req, problem", [
    ("2026-07-01", "date window"),  # before max_clinical_date
    ("2026-08-20", "date window"),  # patient is 46 by then, outside 45-45
])
def test_locked_date_and_age_rechecked(req, problem):
    pool = [patient("p0")]
    s = assigned(spec("a"), pool[0], "2026-08-05")
    s["mri_request_date"] = req
    _, failures, _ = sel.select([s], pool)
    assert problem in failures["a"]


def test_locked_patient_missing_from_pool():
    s = assigned(spec("a"), patient("gone"), "2026-08-05")
    _, failures, _ = sel.select([s], [patient("p0")])
    assert "not in the curated pool" in failures["a"]


def test_reassign_repicks_only_named_specs():
    pool = [patient(f"p{i}") for i in range(20)]
    a = assigned(spec("a"), pool[0], "2026-08-05")
    b = assigned(spec("b"), pool[1], "2026-08-05")
    chosen, failures, locked = sel.select([a, b], pool, reassign={"b"})
    assert locked == {"a"} and not failures
    assert chosen["a"][0]["file"] == "p0"
    assert chosen["b"][0]["file"] != "p0"  # the locked patient is reserved
    fresh, _, _ = sel.select([a, spec("b")], pool)
    assert chosen["b"] == fresh["b"]  # a re-pick is the same as picking an unassigned spec


def test_cli_rejects_unknown_reassign_ids(tmp_path, capsys):
    path = tmp_path / "mri-0001.json"
    path.write_text((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"),
                    encoding="utf-8")
    assert sel.main([str(path), "--reassign", "mri-9999"]) == 2
    assert "unknown case IDs ['mri-9999']" in capsys.readouterr().err


def test_cli_write_leaves_locked_specs_untouched(tmp_path):
    for c in range(1, 7):
        src = ROOT / "data" / "scenarios" / f"mri-000{c}.json"
        (tmp_path / src.name).write_bytes(src.read_bytes())
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    index = tmp_path / "index"
    index.mkdir()
    for name in ("curated.txt", "patients.jsonl", "payers.jsonl"):
        src = ROOT / "data" / "synthea" / "index" / name
        if not src.exists():
            pytest.skip("needs the local Synthea index (gitignored)")
        (index / name).write_bytes(src.read_bytes())
    pool_dir = ROOT / "data" / "synthea" / "pool"
    assert sel.main([*map(str, sorted(tmp_path.glob("*.json"))), "--write",
                     "--index-dir", str(index), "--pool-dir", str(pool_dir),
                     "--scenarios-dir", str(tmp_path)]) == 0
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before


def test_copied_spec_keeping_its_sources_patient_is_reported():
    pool = [patient("p0"), patient("p1")]
    original = assigned(spec("mri-0001"), pool[0], "2026-08-05")
    copy_ = copy.deepcopy(original) | {"case_id": "mri-1001"}  # copied without resetting
    chosen, failures, _ = sel.select([original, copy_], pool)
    assert chosen["mri-0001"][0]["file"] == "p0"
    assert "mri-1001" not in chosen
    assert "already locked by mri-0001" in failures["mri-1001"]
    assert "--reassign mri-1001" in failures["mri-1001"]


def test_cli_reserves_patients_of_specs_not_being_written(tmp_path):
    """Running the selector on one new spec must not hand it a patient another spec has locked."""
    name = "Solo1_Patient1_x.json"
    index, pool_dir, scen = tmp_path / "index", tmp_path / "pool", tmp_path / "scenarios"
    for d in (index, pool_dir, scen):
        d.mkdir()
    (pool_dir / name).write_bytes((FIXTURES / "Alan10_Clean20_aaaa.json").read_bytes())
    (index / "curated.txt").write_text(
        "# test\ncategory\tfile\tage_at_reference\tgender\tsize_bytes\tmax_clinical_date\tflags\n"
        f"clean\t{name}\t30\tmale\t1\t2026-05-10\t-\n", encoding="utf-8")
    (index / "patients.jsonl").write_text(json.dumps(
        {"file": name, "gender": "male", "birth_date": "1996-03-01",
         "max_clinical_date": "2026-05-10"}) + "\n", encoding="utf-8")
    (index / "payers.jsonl").write_text(json.dumps({"file": name, "claims": []}) + "\n",
                                        encoding="utf-8")
    split = sel.split_of(name)
    base = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    locked = copy.deepcopy(base) | {"split": split, "mri_request_date": "2026-05-15"}
    locked["base_patient"] |= {"age_range": {"min": 30, "max": 30}, "age_at_request": 30,
                               "patient_file": name}
    new = copy.deepcopy(locked) | {"case_id": "mri-1001", "mri_request_date": None}
    new["base_patient"] |= {"age_at_request": None, "patient_file": None}
    for s in (locked, new):
        (scen / f"{s['case_id']}.json").write_text(json.dumps(s), encoding="utf-8")

    code = sel.main([str(scen / "mri-1001.json"), "--write", "--index-dir", str(index),
                     "--pool-dir", str(pool_dir), "--scenarios-dir", str(scen)])
    assert code == 1  # the only patient is locked by mri-0001, so mri-1001 cannot be assigned
    assert json.loads((scen / "mri-1001.json").read_text())["base_patient"]["patient_file"] is None


def test_episode_encounters_counts_window():
    counts = sel.episode_encounters(FIXTURES / "Alan10_Clean20_aaaa.json",
                                    date(2026, 2, 1), date(2026, 4, 30))
    assert sum(counts.values()) == 3  # Feb, Mar, Apr visits


def test_assignment_does_not_change_ground_truth():
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    unassigned = copy.deepcopy(s)
    unassigned["mri_request_date"] = unassigned["base_patient"]["patient_file"] = None
    assert compute_expected(s) == compute_expected(unassigned)


def test_schema_requires_age_once_patient_assigned():
    schema = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    assert not list(Draft202012Validator(schema).iter_errors(s))
    s["base_patient"]["age_at_request"] = None
    assert list(Draft202012Validator(schema).iter_errors(s))
    s["base_patient"]["patient_file"] = s["mri_request_date"] = None  # fully unassigned is valid
    assert not list(Draft202012Validator(schema).iter_errors(s))


# --- invariants on the committed specs -----------------------------------------------------------

def _curated() -> dict[str, dict]:
    lines = [ln for ln in (ROOT / "data" / "synthea" / "index" / "curated.txt")
             .read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    return {r["file"]: r for r in csv.DictReader(lines, delimiter="\t")}


def test_committed_assignments_follow_the_rules():
    curated = _curated()
    specs = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted((ROOT / "data" / "scenarios").glob("mri-*.json"))]
    # Unassigned specs (merged from authors' PRs, awaiting P1's selector run) carry no assignment at all.
    for s in specs:
        bp = s["base_patient"]
        if not bp["patient_file"]:
            assert bp["age_at_request"] is None and s["mri_request_date"] is None, s["case_id"]
    specs = [s for s in specs if s["base_patient"]["patient_file"]]
    files = [s["base_patient"]["patient_file"] for s in specs]
    assert len(files) == len(set(files)), "a patient is used by two specs"
    for s in specs:
        bp = s["base_patient"]
        assert bp["age_range"]["min"] <= bp["age_at_request"] <= bp["age_range"]["max"]
        row = curated[bp["patient_file"]]
        req = date.fromisoformat(s["mri_request_date"])
        floor = date.fromisoformat(row["max_clinical_date"])
        assert floor <= req <= floor + timedelta(days=sel.REQUEST_WINDOW_DAYS), s["case_id"]
        assert sel.split_of(row["file"]) == s["split"], s["case_id"]
        assert (row["category"] == "clean") == (not s["base_patient"]["allowed_confounders"])
        if s["split"] == "dev":
            assert row["flags"] == "-", s["case_id"]
        if s["base_patient"]["sex"] != "any":
            assert row["gender"] == s["base_patient"]["sex"]


@pytest.mark.skipif(not (ROOT / "data" / "synthea" / "index" / "patients.jsonl").exists(),
                    reason="needs the local Synthea index (gitignored)")
def test_committed_assignments_match_age():
    births = {}
    with (ROOT / "data" / "synthea" / "index" / "patients.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            births[r["file"]] = r["birth_date"]
    for p in sorted((ROOT / "data" / "scenarios").glob("mri-*.json")):
        s = json.loads(p.read_text(encoding="utf-8"))
        if s["base_patient"]["patient_file"]:
            age = age_on(births[s["base_patient"]["patient_file"]],
                         date.fromisoformat(s["mri_request_date"]))
            assert age == s["base_patient"]["age_at_request"], s["case_id"]


# --- payer rule ----------------------------------------------------------------------------------

def test_patient_with_public_payer_in_window_is_skipped():
    medicare = patient("p-medicare") | {"claims": [("2026-07-01", "Medicare")]}
    private = patient("p-private") | {"claims": [("2026-07-01", "Humana")]}
    chosen, failures, _ = sel.select([spec("a")], [medicare, private])
    assert chosen["a"][0]["file"] == "p-private" and not failures


def test_no_patient_with_single_private_insurer_is_reported():
    mixed = patient("p") | {"claims": [("2026-03-01", "Aetna"), ("2026-07-01", "Humana")]}
    _, failures, _ = sel.select([spec("a")], [mixed])
    assert "single private insurer" in failures["a"]


def test_locked_patient_failing_payer_rule_reported():
    p = patient("p0") | {"claims": [("2026-07-01", "Medicaid")]}
    s = assigned(spec("a"), p, "2026-08-05")
    _, failures, _ = sel.select([s], [p])
    assert "fails the payer rule" in failures["a"] and "--reassign a" in failures["a"]
