import json
import pathlib
import zipfile

import pytest

from data.generators import fhir_builder as fb
from scripts import package_release as pr
from scripts import unpack_release as ur

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"
PATIENT = "Alan10_Clean20_aaaa.json"


@pytest.fixture
def repo(tmp_path) -> pathlib.Path:
    """A minimal checkout: one curated patient, index files, one built bundle and its spec."""
    root = tmp_path / "repo"
    synthea = root / "data" / "synthea"
    for d in ("index", "pool", "built"):
        (synthea / d).mkdir(parents=True)
    (root / "data" / "scenarios").mkdir(parents=True)
    (synthea / "pool" / PATIENT).write_bytes((FIXTURES / PATIENT).read_bytes())
    (synthea / "index" / "curated.txt").write_text(
        "# test\ncategory\tfile\tage_at_reference\tgender\tsize_bytes\tmax_clinical_date\tflags\n"
        f"clean\t{PATIENT}\t30\tmale\t1\t2026-05-10\t-\n", encoding="utf-8",
        newline="\n")  # LF on every platform: Windows would write CRLF
    (synthea / "index" / "patients.jsonl").write_text('{"file": "x"}\n', encoding="utf-8")
    (synthea / "index" / "payers.jsonl").write_text('{"file": "x", "claims": []}\n',
                                                    encoding="utf-8")
    spec = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    spec["base_patient"]["patient_file"] = PATIENT
    spec["mri_request_date"] = "2026-06-01"
    (root / "data" / "scenarios" / "mri-0001.json").write_text(json.dumps(spec), encoding="utf-8")
    built = fb.build_case(spec, synthea / "pool", fb.load_codes())
    (synthea / "built" / "mri-0001.json").write_text(json.dumps(built), encoding="utf-8")
    return root


def _files(root: pathlib.Path) -> dict[str, str]:
    base = root / "data" / "synthea"
    return {p.relative_to(root).as_posix(): pr.sha256(p) for p in base.rglob("*") if p.is_file()}


def test_round_trip(repo, tmp_path):
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")
    target = tmp_path / "clone"
    man = ur.unpack(zip_path, target)
    assert _files(target) == _files(repo)
    assert man["counts"] == {"index": 3, "pool": 1, "built": 1}
    assert man["built"]["mri-0001"] == {"validation_problems": 0, "empty_note_slots": 5}
    assert man["specs"][0]["case_id"] == "mri-0001"
    assert (tmp_path / "out" / "data-v1.zip.sha256").read_text().split()[0] == pr.sha256(zip_path)


def test_releases_are_immutable(repo, tmp_path):
    pr.package(repo, "data-v1", tmp_path / "out")
    with pytest.raises(pr.ReleaseError, match="immutable"):
        pr.package(repo, "data-v1", tmp_path / "out")


def test_missing_curated_patient_refused(repo, tmp_path):
    (repo / "data" / "synthea" / "pool" / PATIENT).unlink()
    with pytest.raises(pr.ReleaseError, match="curated patients missing"):
        pr.package(repo, "data-v1", tmp_path / "out")


def test_built_bundle_without_spec_refused(repo, tmp_path):
    (repo / "data" / "scenarios" / "mri-0001.json").unlink()
    with pytest.raises(pr.ReleaseError, match="has no spec"):
        pr.package(repo, "data-v1", tmp_path / "out")


def _rewrite(zip_path: pathlib.Path, change) -> None:
    """Rewrite the zip in place, letting `change(name, data)` alter or drop members."""
    with zipfile.ZipFile(zip_path) as z:
        items = [(n, z.read(n)) for n in z.namelist()]
    with zipfile.ZipFile(zip_path, "w") as z:
        for name, data in items:
            result = change(name, data)
            for n, d in (result if isinstance(result, list) else [(name, result)]):
                z.writestr(n, d)
    zip_path.with_name(zip_path.name + ".sha256").unlink()  # test the inner checks


def test_tampered_file_refused(repo, tmp_path):
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")
    _rewrite(zip_path, lambda n, d: d + b" " if n.endswith(PATIENT) else d)
    with pytest.raises(pr.ReleaseError, match="does not match its manifest checksum"):
        ur.unpack(zip_path, tmp_path / "clone")
    assert not (tmp_path / "clone" / "data").exists()  # nothing was moved into place


def test_unlisted_member_refused(repo, tmp_path):
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")
    _rewrite(zip_path, lambda n, d: [(n, d), ("data/synthea/pool/extra.json", b"{}")]
             if n.endswith(PATIENT) else d)
    with pytest.raises(pr.ReleaseError, match="not in its manifest"):
        ur.unpack(zip_path, tmp_path / "clone")


def test_path_outside_release_folders_refused(repo, tmp_path):
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")

    def evil(name, data):
        if name == pr.MANIFEST_NAME:
            man = json.loads(data)
            man["files"].append({"path": "../../escape.txt", "bytes": 1, "sha256": "0" * 64})
            return json.dumps(man).encode()
        return [(name, data), ("../../escape.txt", b"x")] if name.endswith(PATIENT) else data
    _rewrite(zip_path, evil)
    with pytest.raises(pr.ReleaseError, match="outside the release folders"):
        ur.unpack(zip_path, tmp_path / "clone")
    assert not (tmp_path / "escape.txt").exists()


def test_zip_checksum_sidecar_enforced(repo, tmp_path):
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")
    sidecar = zip_path.with_name(zip_path.name + ".sha256")
    sidecar.write_text("0" * 64 + "  data-v1.zip\n", encoding="utf-8")
    with pytest.raises(pr.ReleaseError, match="does not match data-v1.zip.sha256"):
        ur.unpack(zip_path, tmp_path / "clone")


def test_local_differences_need_force(repo, tmp_path):
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")
    target = tmp_path / "clone"
    ur.unpack(zip_path, target)
    local = target / "data" / "synthea" / "index" / "curated.txt"
    local.write_text("changed", encoding="utf-8")
    with pytest.raises(pr.ReleaseError, match="differ from the release"):
        ur.unpack(zip_path, target)
    ur.unpack(zip_path, target, force=True)
    assert pr.sha256(local) == _files(repo)["data/synthea/index/curated.txt"]
    ur.unpack(zip_path, target)  # identical files are fine without --force


def test_line_ending_only_differences_are_kept_not_clashes(repo, tmp_path, capsys):
    # the committed index files are tracked text: a Windows checkout has them with CRLF, macOS with LF
    zip_path = pr.package(repo, "data-v1", tmp_path / "out")
    target = tmp_path / "clone"
    local = target / "data" / "synthea" / "index" / "curated.txt"
    local.parent.mkdir(parents=True)
    released = (repo / "data" / "synthea" / "index" / "curated.txt").read_bytes()
    assert b"\r\n" not in released
    crlf = released.replace(b"\n", b"\r\n")
    local.write_bytes(crlf)
    man = ur.unpack(zip_path, target)  # no --force needed
    assert man["kept_local"] == ["data/synthea/index/curated.txt"]
    assert local.read_bytes() == crlf  # left exactly as it was
    assert (target / "data" / "synthea" / "pool" / PATIENT).exists()  # everything else arrived
    assert ur.unpack(zip_path, target, force=True)["kept_local"] == [
        "data/synthea/index/curated.txt"]
    assert local.read_bytes() == crlf  # --force replaces real differences, not line endings
    assert ur.main([str(zip_path), "--root", str(target)]) == 0
    assert "kept 1 local files that differ from the release only in line endings" in (
        capsys.readouterr().out)
    local.write_bytes(crlf.replace(b"clean", b"cancer"))  # a real difference is still a clash
    with pytest.raises(pr.ReleaseError, match="1 local files differ"):
        ur.unpack(zip_path, target)


def test_line_endings_only(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for x, y, same in [(b"p\tq\nr\n", b"p\tq\r\nr\r\n", True), (b"p\n", b"p\n", False),
                       (b"p\n", b"q\r\n", False), (b"p\n", b"p\n\n", False)]:
        a.write_bytes(x)
        b.write_bytes(y)
        assert ur._line_endings_only(a, b) is same and ur._line_endings_only(b, a) is same


def test_cli(repo, tmp_path, capsys):
    assert pr.main(["data-v1", "--root", str(repo), "--out", str(tmp_path / "out")]) == 0
    assert "empty note slots" in capsys.readouterr().out
    assert ur.main([str(tmp_path / "out" / "data-v1.zip"), "--root", str(tmp_path / "c")]) == 0
    assert pr.main(["data-v1", "--root", str(repo), "--out", str(tmp_path / "out")]) == 1
