import hashlib
import io
import json
import pathlib
import zipfile

import pytest

from scripts import load_icd10cm as icd

SAMPLE = (pathlib.Path(__file__).resolve().parent / "fixtures" / "icd10cm" / "order_sample.txt")


@pytest.fixture
def rows() -> list[dict]:
    return icd.parse_order_file(SAMPLE.read_text(encoding="ascii"))


def test_parses_real_cms_lines(rows):
    by_code = {r["code"]: r for r in rows}
    assert by_code["M545"] == {"code": "M545", "code_dotted": "M54.5", "billable": False,
                               "short_desc": "Low back pain", "long_desc": "Low back pain"}
    assert by_code["M5450"]["billable"] and by_code["M5450"]["long_desc"] == "Low back pain, unspecified"
    assert by_code["M5416"]["code_dotted"] == "M54.16" and by_code["M5416"]["billable"]
    assert not by_code["A00"]["billable"] and by_code["A000"]["billable"]


def test_long_description_kept_whole(rows):
    longest = max(rows, key=lambda r: len(r["long_desc"]))
    assert longest["code"] == "S06816D" and len(longest["long_desc"]) > 200
    assert len(longest["short_desc"]) <= 60


@pytest.mark.parametrize("code, expected", [
    ("A00", "A00"), ("M545", "M54.5"), ("M5450", "M54.50"), ("S72001A", "S72.001A")])
def test_dotted(code, expected):
    assert icd.dotted(code) == expected


GOOD = "20087 M5450   1 Low back pain, unspecified                                   Low back pain, unspecified"


@pytest.mark.parametrize("line", [
    GOOD[:20],                                   # truncated
    " " + GOOD,                                  # shifted one column
    GOOD[:14] + "2" + GOOD[15:],                 # billable flag not 0/1
    GOOD[:6] + "m5450  " + GOOD[13:],            # lowercase code
    GOOD[:16] + " " * 60 + GOOD[76:],            # empty short description
    "2008A" + GOOD[5:],                          # order number not numeric
])
def test_malformed_lines_rejected(line):
    assert len(GOOD) > 78 and icd.parse_order_line(GOOD)["code"] == "M5450"
    with pytest.raises(icd.OrderFileError):
        icd.parse_order_line(line, 1)


def test_duplicate_codes_rejected():
    with pytest.raises(icd.OrderFileError, match="duplicate"):
        icd.parse_order_file(GOOD + "\n" + GOOD + "\n")


def _zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in members.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_order_member_chosen_not_addenda():
    data = _zip({"icd10cm_order_2026.txt": GOOD, "icd10cm_order_addenda_2026.txt": "x",
                 "icd10cm_codes_2026.txt": "y"})
    assert icd.order_text(data) == ("icd10cm_order_2026.txt", GOOD)
    with pytest.raises(icd.OrderFileError, match="expected one"):
        icd.order_text(_zip({"icd10cm_codes_2026.txt": "y"}))


def test_sanity_on_parsed_rows(rows):
    checks = icd.sanity(rows)
    assert checks[0].startswith("total codes: 21 ")
    assert all(c.startswith("OK") for c in checks[1:])
    assert icd.sanity([r for r in rows if r["code"] != "M5416"])[3].startswith("MISSING")


def test_checksum_recorded_then_enforced(tmp_path, monkeypatch):
    raw, sums = tmp_path / "raw", tmp_path / "checksums.json"
    monkeypatch.setattr(icd, "RAW_DIR", raw)
    monkeypatch.setattr(icd, "CHECKSUMS", sums)
    monkeypatch.setattr(icd, "ROOT", tmp_path)
    raw.mkdir()
    zipped = _zip({"icd10cm_order_2026.txt": GOOD})
    (raw / icd.RELEASES["fy2026"].rsplit("/", 1)[1]).write_bytes(zipped)  # cached: no network

    assert icd.fetch("fy2026", accept_new=False) == zipped
    assert json.loads(sums.read_text())["fy2026"]["sha256"] == hashlib.sha256(zipped).hexdigest()

    (raw / icd.RELEASES["fy2026"].rsplit("/", 1)[1]).write_bytes(zipped + b"changed")
    with pytest.raises(SystemExit, match="does not match recorded"):
        icd.fetch("fy2026", accept_new=False)
    icd.fetch("fy2026", accept_new=True)  # explicit acceptance re-records it


def test_committed_checksum_present():
    sums = json.loads(icd.CHECKSUMS.read_text(encoding="utf-8"))
    assert sums["fy2026"]["url"] == icd.RELEASES["fy2026"]
    assert len(sums["fy2026"]["sha256"]) == 64


def test_verify_codes_checks_icd_billable_flags(tmp_path, monkeypatch):
    from data.generators import verify_codes as vc
    zipped = _zip({"icd10cm_order_2026.txt": SAMPLE.read_text(encoding="ascii")})
    monkeypatch.setattr(icd, "RAW_DIR", tmp_path)
    (tmp_path / icd.RELEASES["fy2026"].rsplit("/", 1)[1]).write_bytes(zipped)
    table = {"icd10cm": {"retired": {"code": "M54.5", "billable": False},
                         "lbp": {"code": "M54.50", "billable": True}}}
    assert vc.check_icd_billable(table) == []
    table["icd10cm"]["retired"]["billable"] = True
    assert vc.check_icd_billable(table) == ["icd10cm retired (M54.5): CMS says billable=False"]
    table["icd10cm"]["missing"] = {"code": "Z99.99", "billable": True}
    assert any("not in the CMS fy2026 order file" in p for p in vc.check_icd_billable(table))


def test_committed_icd_billable_flags_match_cms_sample():
    from data.generators import verify_codes as vc
    rows = {r["code_dotted"]: r for r in icd.parse_order_file(SAMPLE.read_text(encoding="ascii"))}
    table = json.loads(vc.TABLE.read_text(encoding="utf-8"))
    for entry in table["icd10cm"].values():
        assert rows[entry["code"]]["billable"] == entry["billable"], entry["code"]
