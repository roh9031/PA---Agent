import ast
import base64
import json
import pathlib
import re
from datetime import date

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from agent.extraction import notes as note_llm
from agent.extraction import structured
from agent.extraction.chart import load_chart, sanitize
from agent.extraction.extract import check_path, extract_chart
from agent.llm.client import FakeProvider, LLMClient
from agent.verification.deterministic.spans import verify_span
from data.generators import fhir_builder as fb
from eval.extraction import cases, run
from eval.extraction.match import gold_kind, score

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "synthea" / "fhir"
SCHEMAS = {p.name: json.loads(p.read_text(encoding="utf-8"))
           for p in (ROOT / "schemas").glob("*.schema.json")}
REGISTRY = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in SCHEMAS.values())


def note_entry(rid: str, day: str, text: str, tags=True) -> dict:
    meta = {"tag": [{"system": "urn:pa-agent:tag", "code": "injected"},
                    {"system": "urn:pa-agent:case-id", "code": "mri-9001"}]} if tags else {}
    return {"fullUrl": f"urn:uuid:{rid}", "resource": {
        "resourceType": "DocumentReference", "id": rid, "meta": meta,
        "identifier": [{"system": "urn:pa-agent:note-slot", "value": "mri-9001:note-0"},
                       {"system": "http://example.org/doc", "value": "keep-me"}],
        "date": f"{day}T12:00:00+00:00", "description": "PCP progress note",
        "type": {"text": "Progress note"},
        "content": [{"attachment": {"contentType": "text/plain",
                                    "data": base64.b64encode(text.encode()).decode()}}]}}


def small_bundle() -> dict:
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": "urn:uuid:p1", "resource": {"resourceType": "Patient", "id": "p1",
                                                "birthDate": "1980-01-01", "gender": "female"}},
        {"fullUrl": "urn:uuid:sr", "resource": {
            "resourceType": "ServiceRequest", "id": "sr", "authoredOn": "2026-03-01T09:00:00+00:00",
            "code": {"coding": [{"system": "http://www.ama-assn.org/go/cpt", "code": "72148"}]}}},
        note_entry("zz-late", "2026-02-20", "Pt denies saddle anesthesia. PT x6 visits, no relief. "
                   "PT x6 visits."),
        note_entry("aa-early", "2026-01-05", "LBP since 12/01/25, 6/10."),
        note_entry("old", "2024-01-05", "Annual exam, no complaints.", tags=False),
    ]}


# --- independence from the answer key --------------------------------------------------------

def _code_strings_and_imports(path: pathlib.Path) -> tuple[list[str], list[str]]:
    """String constants (docstrings excluded) and imported module names of one source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                  and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
               and isinstance(n.value, str) and id(n) not in docstrings]
    imports = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    imports += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    return strings, imports


def test_extractor_never_reads_the_answer_key():
    from agent.extraction.extract import FORBIDDEN_PARTS
    allowed = [part for pair in FORBIDDEN_PARTS for part in pair if part != "data"]
    for py in (ROOT / "agent" / "extraction").glob("*.py"):
        strings, imports = _code_strings_and_imports(py)
        if py.name == "extract.py":  # the refusal list itself names the two folders once each
            for part in allowed:
                strings.remove(part)
        # a path written with slashes, a bare folder name (ROOT / "data" / "scenarios"), or the
        # note writer's evidence maps
        assert not [s for s in strings if re.search(r"(scenarios|notes)[/\\]|evidence\.json", s)
                    or s.strip().lower() in ("scenarios", "notes")], py
        assert not [m for m in imports if m.startswith(("eval", "data.generators.ground_truth",
                                                        "data.generators.note_facts",
                                                        "data.generators.auto_check"))], py
    with pytest.raises(SystemExit, match="never reads data/scenarios"):
        check_path(ROOT / "data" / "scenarios" / "mri-0001.json")
    with pytest.raises(SystemExit, match="never reads data/notes"):
        check_path(ROOT / "data" / "notes" / "mri-0001" / "note-0.txt")


def test_chart_strips_local_tags_and_identifiers_and_hides_bundle_order():
    chart = load_chart(small_bundle())
    for r in chart.resources.values():
        assert "urn:pa-agent" not in json.dumps(r)
    doc = chart.resources["DocumentReference/zz-late"]
    assert doc["identifier"] == [{"system": "http://example.org/doc", "value": "keep-me"}]
    assert "meta" not in doc
    # opaque ids follow note dates, not the bundle (injected notes come last there)
    assert [(n.id, n.ref) for n in chart.notes] == [
        ("N1", "DocumentReference/old"), ("N2", "DocumentReference/aa-early"),
        ("N3", "DocumentReference/zz-late")]
    assert chart.order_date.isoformat() == "2026-03-01"
    assert [chart.in_window(n.date) for n in chart.notes] == [False, True, True]
    assert sanitize({"meta": {"tag": [{"system": "urn:pa-agent:tag"}]}}) == {}


# --- the note path: quotes located by code, never trusted offsets ------------------------------

def fact(kind, quote, **kw):
    base = {k: None for k in note_llm.VALUE_FIELDS}
    return {**base, "kind": kind, "quote": quote, "text": kind, **kw}


def test_note_facts_are_located_and_span_checked():
    chart = load_chart(small_bundle())
    note = chart.notes[2]
    reply = {"facts": [fact("red_flag", "denies saddle anesthesia", present=False),
                       fact("rehab_course", "PT x6 visits", count=6),
                       fact("rehab_course", "PT x6 visits", count=6),  # 2nd occurrence
                       fact("rehab_course", "PT x 6 visits", count=6)]}  # not verbatim
    client = LLMClient("extractor", FakeProvider([reply]), "fake")
    facts, rejected, _ = note_llm.extract_note(client, note)
    spans = [(f["source"]["char_start"], f["source"]["char_end"]) for f in facts]
    assert [note.text[a:b] for a, b in spans] == ["denies saddle anesthesia", "PT x6 visits",
                                                  "PT x6 visits"]
    assert spans[1] != spans[2]  # the repeated quote took its next occurrence
    assert facts[0]["value"]["present"] is False and facts[0]["source"]["doc_id"] == note.ref
    assert [r["quote"] for r in rejected] == ["PT x 6 visits"]
    # the model is shown the opaque id only, never the real id or any local tag
    _, prompt = client.provider.prompts[0]
    assert "N3" in prompt and "zz-late" not in prompt and "pa-agent" not in prompt


def test_extract_chart_reads_only_the_window_and_reports_not_found():
    replies = [{"facts": [fact("symptom_onset", "LBP since 12/01/25")]},
               {"facts": [fact("rehab_course", "PT x6 visits", count=6)]}]
    client = LLMClient("extractor", FakeProvider(replies), "fake")
    result = extract_chart(load_chart(small_bundle()), client)
    assert result["run"]["notes_read"] == 2 and result["run"]["notes_skipped"] == 1
    assert [f["fact_id"] for f in result["facts"]] == [f"F{i}" for i in range(1, len(result["facts"]) + 1)]
    cov = {c["kind"]: c["status"] for c in result["coverage"]}
    assert cov["symptom_onset"] == "found" and cov["rehab_course"] == "found"
    assert cov["rehab_discharge_summary"] == "not_found" and cov["medication_response"] == "not_found"
    errors = list(Draft202012Validator(SCHEMAS["extraction_result.schema.json"],
                                       registry=REGISTRY).iter_errors(result))
    assert not errors, errors[0].message


def test_a_planned_course_is_not_coverage():
    replies = [{"facts": [fact("symptom_onset", "LBP since 12/01/25")]},
               {"facts": [fact("rehab_course", "PT x6 visits", temporality="planned")]}]
    result = extract_chart(load_chart(small_bundle()),
                           LLMClient("extractor", FakeProvider(replies), "fake"))
    cov = {c["kind"]: c for c in result["coverage"]}
    planned = [f["fact_id"] for f in result["facts"] if f["value"].get("temporality") == "planned"]
    assert planned and not set(planned) & set(cov["rehab_course"]["fact_ids"])


# --- the structured path on a real built case -------------------------------------------------

def test_structured_facts_from_a_built_case():
    spec = json.loads((ROOT / "data" / "scenarios" / "mri-0104.json").read_text(encoding="utf-8"))
    spec["base_patient"] |= {"patient_file": "Alan10_Clean20_aaaa.json", "age_at_request": 30}
    spec["mri_request_date"] = "2026-06-01"
    chart = load_chart(fb.build_case(spec, FIXTURES, fb.load_codes()))
    facts = structured.extract(chart)
    quotes = {f["type"]: [] for f in facts}
    for f in facts:
        quotes[f["type"]].append(f["quote"])
        assert structured.verify_resource_fact(chart, f)
    assert any(q.startswith("ESR 72 mm/h (High)") for q in quotes["lab"])
    assert any(q.startswith("temperature 38.7") for q in quotes["vital"])
    assert any("Intravenous drug user" in q for q in quotes["history"])
    assert any("ibuprofen 400" in q for q in quotes["medication_trial"])
    # the order's diagnoses come from the Conditions it links (reasonReference)
    (order,) = quotes["order"]
    assert re.fullmatch(r"order CPT 72148 on 2026-05-30 by Dr\. \S+ \S+ \(DO, Emergency medicine\) "
                        r"\[Practitioner/[0-9a-f-]+\]; diagnoses M54\.50; SNOMED 279039007", order), order
    # a resource fact whose value was changed no longer verifies
    lab = next(f for f in facts if f["type"] == "lab")
    assert not structured.verify_resource_fact(chart, {**lab, "value": {**lab["value"], "number": 7}})


# --- evaluation: dev only, matching, caching and budget ---------------------------------------

def test_eval_refuses_test_split_cases(tmp_path):
    (tmp_path / "mri-9001.json").write_text(json.dumps({"split": "test"}), encoding="utf-8")
    (tmp_path / "mri-9002.json").write_text(json.dumps({"split": "dev"}), encoding="utf-8")
    for reader in (cases.require_dev, cases.gold_notes, cases.fhir_findings, cases.bundle):
        with pytest.raises(cases.NotDevError):
            reader("mri-9001", tmp_path)
    cases.require_dev("mri-9002", tmp_path)
    notes = tmp_path / "notes"
    (notes / "mri-9001").mkdir(parents=True)
    (notes / "mri-9002").mkdir()
    assert cases.dev_cases(tmp_path, notes) == ["mri-9002"]


def test_gold_kinds_and_scoring():
    assert gold_kind("medication:0:outcome") == "medication:outcome"
    assert gold_kind("rehab:0:visit:2026-01-12") == "rehab:visit"
    assert gold_kind("pain_score:2026-02-09") == "pain_score"
    assert gold_kind("evaluation:2026-02-09:pcp") == "evaluation"
    assert gold_kind("conflict:0:1") == "conflict"
    doc = "DocumentReference/d1"
    gold = [{"doc_id": doc, "slot": "x", "briefed": ["finding:0", "onset"],
             "gold": [{"doc_id": doc, "kind": "finding:0", "quote": "saddle anesthesia",
                       "start": 10, "end": 27},
                      {"doc_id": doc, "kind": "onset", "quote": "since 12/01", "start": 40,
                       "end": 51}]}]

    def nf(fid, kind, a, b, **value):
        return {"fact_id": fid, "type": kind, "value": value, "quote": "q",
                "source": {"kind": "note", "doc_id": doc, "char_start": a, "char_end": b}}
    result = {"facts": [nf("F1", "red_flag", 8, 27, present=False),   # matched, but polarity wrong
                        nf("F2", "rehab_discharge_summary", 60, 70),  # never briefed: made up
                        nf("F3", "pain_score", 40, 51, number=6)],    # wrong type for 'onset'
              "rejected": [{"doc_id": doc, "quote": "x", "reason": "r"}]}
    s = score(gold, result, [])
    assert (s["matched"], s["gold_quotes"]) == (1, 2)
    assert (s["fact_recall"], s["facts_never_found"]) == ("1/2", ["onset"])
    assert [c["why"] for c in s["contradictions"]] == ["extracted as absent, the chart has it"]
    assert [m["fact_id"] for m in s["made_up"]] == ["F2"]
    assert s["quote_validity"] == 0.75


def test_one_line_can_evidence_two_gold_facts():
    doc = "DocumentReference/d1"
    line = "Naproxen 500 mg BID taken 09/02/26 thru 09/15/26 - partial relief only"
    gold = [{"doc_id": doc, "slot": "x", "briefed": ["medication:0", "medication:0:outcome"],
             "gold": [{"doc_id": doc, "kind": "medication:0", "quote": line[:48], "start": 0,
                       "end": 48},
                      {"doc_id": doc, "kind": "medication:0:outcome", "quote": line, "start": 0,
                       "end": len(line)}]}]
    fact = {"fact_id": "F1", "type": "medication_trial", "value": {}, "quote": line,
            "source": {"kind": "note", "doc_id": doc, "char_start": 0, "char_end": len(line)}}
    s = score(gold, {"facts": [fact]}, [])
    assert (s["matched"], s["fact_recall"]) == (2, "2/2")


def test_planned_treatment_is_not_a_claim():
    doc = "DocumentReference/d1"
    gold = [{"doc_id": doc, "slot": "x", "briefed": ["rehab:0:visits"],
             "gold": [{"doc_id": doc, "kind": "rehab:0:visits", "quote": "completed 6 PT visits",
                       "start": 0, "end": 21}]}]

    def nf(fid, kind, a, b, **value):
        return {"fact_id": fid, "type": kind, "value": value, "quote": "q",
                "source": {"kind": "note", "doc_id": doc, "char_start": a, "char_end": b}}
    # a referral in a note never briefed with that course is a plan, not a made-up course
    plan = nf("F2", "rehab_course", 40, 70, temporality="planned")
    s = score(gold, {"facts": [nf("F1", "rehab_course", 0, 21), plan]}, [])
    assert s["made_up"] == [] and s["unmatched_claims_for_review"] == []
    # the same course, completed in the chart, marked planned is a contradiction
    s = score(gold, {"facts": [nf("F1", "rehab_course", 0, 21, temporality="planned")]}, [])
    assert [c["why"] for c in s["contradictions"]] == ["completed treatment marked planned"]
    assert "planned" in note_llm.SCHEMA["properties"]["facts"]["items"]["properties"][
        "temporality"]["enum"]
    assert "planned" in note_llm.SYSTEM


def test_cache_and_budget(tmp_path):
    inner = FakeProvider([{"facts": []}, {"facts": [1]}])
    cp = run.CachingProvider(inner, tmp_path, max_calls=1)
    c = LLMClient("extractor", cp, "m")
    c.generate_json("s", "p", {"type": "object"})
    c.generate_json("s", "p", {"type": "object"})  # same request: served from the cache
    assert (cp.real_calls, cp.cache_hits) == (1, 1)
    with pytest.raises(run.BudgetExceeded):
        c.generate_json("s", "another prompt", {"type": "object"})


def test_prompt_quotes_no_example_wording():
    """Prompt fixes are general rules (design doc s10): the system prompt quotes only field names
    and enum values, never example note wording that could match a dev note."""
    allowed = set(note_llm.SCHEMA["properties"]["facts"]["items"]["properties"])
    for f in ("subject", "temporality", "response", "side"):
        allowed |= {v for v in note_llm.SCHEMA["properties"]["facts"]["items"]["properties"][f]
                    ["enum"] if v}
    quoted = re.findall(r'"([^"]{2,})"', note_llm.SYSTEM)
    assert set(quoted) <= allowed, set(quoted) - allowed


EXTRACTION_FIXTURES = ROOT / "tests" / "fixtures" / "extraction"


def test_extraction_fixtures_are_valid_dev_output():
    """Saved real extractor output for P3 / P6 to build against: schema-valid, dev cases only."""
    files = sorted(EXTRACTION_FIXTURES.glob("mri-*.json"))
    assert files, "no extraction fixtures"
    validator = Draft202012Validator(SCHEMAS["extraction_result.schema.json"], registry=REGISTRY)
    for p in files:
        assert cases.split_of(p.stem) == "dev", p.name
        result = json.loads(p.read_text(encoding="utf-8"))
        errors = [e.message for e in validator.iter_errors(result)]
        assert not errors, (p.name, errors[:3])


def test_budgeted_run_saves_progress_after_every_call(tmp_path):
    """A run stopped part-way (budget, memory, Ctrl-C) still shows what it spent."""
    from agent.llm.client import OverloadedError
    inner = FakeProvider([OverloadedError("529"), {"facts": []}])
    progress = tmp_path / "run" / "progress.json"
    cp = run.CachingProvider(inner, tmp_path / "cache", max_calls=5, progress=progress)
    LLMClient("extractor", cp, "m", sleep=lambda s: None).generate_json("s", "p",
                                                                        {"type": "object"})
    saved = json.loads(progress.read_text(encoding="utf-8"))
    assert saved["real_calls"] == 2 and saved["failed_calls"] == 1 and saved["max_calls"] == 5
    assert "OverloadedError" in saved["errors"][0]


@pytest.mark.skipif(not (cases.BUILT / "mri-0001.json").exists(),
                    reason="needs the built bundle (gitignored local data)")
def test_dry_run_writes_the_report_per_case(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "RUNS", tmp_path)
    assert run.main(["mri-0001", "--dry-run"]) == 0
    (report,) = tmp_path.glob("*/report.json")
    assert [r["case"] for r in json.loads(report.read_text(encoding="utf-8"))] == ["mri-0001"]


# --- review fixes (PR #28): verified values, malformed replies, coverage, window, documents ---

def test_value_fields_must_be_backed_by_their_quote():
    chart = load_chart(small_bundle())
    note = chart.notes[2]  # "Pt denies saddle anesthesia. PT x6 visits, no relief. PT x6 visits."
    reply = {"facts": [
        fact("rehab_course", "PT x6 visits", count=2),            # count not in the quote
        fact("rehab_course", "PT x6 visits", count=6),            # backed
        fact("medication_response", "no relief", response="relief", drug="naproxen"),
        fact("red_flag", "denies saddle anesthesia", present=False, side="left",
             date="2025-07-04"),                                 # side and date not backed
    ]}
    facts, rejected, dropped = note_llm.extract_note(
        LLMClient("extractor", FakeProvider([reply]), "fake"), note)
    assert not rejected
    assert "count" not in facts[0]["value"] and facts[1]["value"]["count"] == 6
    assert "response" not in facts[2]["value"] and "drug" not in facts[2]["value"]
    assert "side" not in facts[3]["value"] and "date" not in facts[3]["value"]
    assert {(d["field"], d["value"]) for d in dropped} == {
        ("count", 2), ("response", "relief"), ("drug", "naproxen"), ("side", "left"),
        ("date", "2025-07-04")}


def test_value_checks_accept_what_the_quote_says():
    from agent.extraction import values
    from agent.extraction.chart import Note
    note = Note("N1", "DocumentReference/x", date(2026, 5, 20), "", "", "Ann Lee", "MD",
                "Orthopedic surgery", "Orthopedics", "")
    q = "Meloxicam 03/22/26-05/16/26, no relief, stopped. L leg weakness, six visits"
    v, dropped = values.check("medication_trial", {
        "drug": "meloxicam 15 mg", "response": "no_relief", "date": "03/22/26", "side": "left",
        "count": 6, "specialty": "orthopedics"}, q, note)
    assert not dropped, dropped
    assert v["date"] == "2026-03-22" and v["quote_dates"] == ["2026-03-22", "2026-05-16"]
    # a date with no year takes the note's year, or the year before when that is in the future
    assert values.dates_in("seen 12/30 and 5/1", note.date) == [date(2025, 12, 30),
                                                                date(2026, 5, 1)]
    assert values.dates_in("13/45/26 is no date", note.date) == []


@pytest.mark.parametrize("items", [["saddle anesthesia"], [{"quote": "PT x6 visits"}],
                                   [{"kind": "telepathy", "quote": "PT x6 visits"}],
                                   [{"kind": "rehab_course", "quote": 6}]])
def test_malformed_items_are_rejected_not_fatal(items):
    note = load_chart(small_bundle()).notes[2]
    facts, rejected, _ = note_llm.extract_note(
        LLMClient("extractor", FakeProvider([{"facts": items}]), "fake"), note)
    assert facts == [] and len(rejected) == 1 and rejected[0]["reason"]


def test_a_reply_without_a_facts_list_fails_only_that_note():
    replies = [{"facts": "none"}, {"facts": [fact("rehab_course", "PT x6 visits", count=6)]}]
    result = extract_chart(load_chart(small_bundle()),
                           LLMClient("extractor", FakeProvider(replies), "fake"))
    assert len(result["run"]["notes_failed"]) == 1 and result["run"]["notes_read"] == 1


def test_unread_notes_make_absence_incomplete_and_family_is_not_coverage():
    replies = [{"facts": [fact("red_flag", "PT x6 visits", subject="family")]}]
    result = extract_chart(load_chart(small_bundle()),
                           LLMClient("extractor", FakeProvider(replies), "fake"), max_notes=1)
    cov = {c["kind"]: c for c in result["coverage"]}
    assert cov["red_flag"]["status"] == "incomplete"  # the family fact does not count
    assert cov["rehab_discharge_summary"]["unread"] == ["DocumentReference/aa-early"]
    assert result["run"]["notes_unread"] == ["DocumentReference/aa-early"]
    with pytest.raises(ValueError):
        extract_chart(load_chart(small_bundle()), LLMClient("extractor", FakeProvider([]), "f"),
                      max_notes=0)
    errors = list(Draft202012Validator(SCHEMAS["extraction_result.schema.json"],
                                       registry=REGISTRY).iter_errors(result))
    assert not errors, errors[0].message


def test_documents_index_names_every_note_and_hashes_its_text():
    import hashlib
    chart = load_chart(small_bundle())
    docs = {d["doc_id"]: d for d in extract_chart(
        chart, LLMClient("extractor", FakeProvider([{"facts": []}, {"facts": []}]), "fake"))[
        "documents"]}
    late = next(n for n in chart.notes if n.ref == "DocumentReference/zz-late")
    assert docs[late.ref]["text_sha256"] == hashlib.sha256(late.text.encode()).hexdigest()
    assert docs[late.ref]["read"] and not docs["DocumentReference/old"]["read"]


def test_window_ends_at_the_submission_date_not_the_order():
    bundle = small_bundle()
    bundle["entry"].append({"fullUrl": "urn:uuid:ps", "resource": {
        "resourceType": "Observation", "id": "ps", "effectiveDateTime": "2026-03-08",
        "code": {"coding": [{"system": "http://loinc.org",
                             "code": structured.codes.code("loinc", "pain_score")}]},
        "valueQuantity": {"value": 7, "unit": "{score}"}}})
    chart = load_chart(bundle)  # order 2026-03-01, a follow-up pain score a week later
    assert chart.window_end.isoformat() == "2026-03-08"
    assert any(f["type"] == "pain_score" for f in structured.extract(chart))
    assert load_chart(bundle, as_of=date(2026, 3, 2)).window_end == date(2026, 3, 2)


def test_conditions_by_code_medication_references_and_labs_without_values():
    t = structured.codes.table()
    bundle = small_bundle()
    bundle["entry"] += [
        {"resource": {"resourceType": "Condition", "id": "pg", "onsetDateTime": "2020-01-01",
                      "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm",
                                           "code": t["icd10cm"]["pagets_disease"]["code"],
                                           "display": "Osteitis deformans of vertebrae"}]}}},
        {"resource": {"resourceType": "Medication", "id": "med",
                      "code": {"text": "naproxen 500 MG Oral Tablet"}}},
        {"resource": {"resourceType": "MedicationRequest", "id": "mr", "status": "active",
                      "authoredOn": "2026-02-01",
                      "medicationReference": {"reference": "Medication/med"}}},
        {"resource": {"resourceType": "Observation", "id": "esr", "effectiveDateTime": "2026-02-01",
                      "code": {"coding": [{"code": structured.codes.code("loinc", "esr")}]},
                      "valueString": "pending"}},
    ]
    facts = structured.extract(load_chart(bundle))
    assert any(f["type"] == "history" and "Osteitis deformans" in f["quote"] for f in facts)
    assert any(f["type"] == "medication_trial" and f["value"]["drug"].startswith("naproxen")
               for f in facts)
    assert any(f["type"] == "lab" and "no value" in f["quote"] for f in facts)


def test_a_bad_reply_is_not_cached(tmp_path):
    from agent.llm.client import Response

    class Truncated(FakeProvider):
        def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
            return Response('{"facts": [', 1, 1, None, "m")
    cp = run.CachingProvider(Truncated([]), tmp_path, max_calls=3)
    cp.complete("m", "s", "p", {}, temperature=0, max_tokens=10)
    assert not list(tmp_path.glob("*.json"))


def test_a_response_may_take_its_drug_from_the_text_just_before_it():
    from agent.extraction import values
    from agent.extraction.chart import Note
    text = "Naproxen 500 mg BID x3 wks: no relief. Unrelated line."
    note = Note("N1", "DocumentReference/x", date(2026, 5, 20), "", "", "", "", "", "", text)
    start = text.index("no relief")
    v, dropped = values.check("medication_response", {"drug": "naproxen", "response": "no_relief"},
                              "no relief", note, start)
    assert not dropped and v["drug_in"] == "context"
    v, dropped = values.check("medication_response", {"drug": "gabapentin"}, "no relief", note,
                              start)
    assert [d[0] for d in dropped] == ["drug"]


# --- reading a chart from HAPI / the EHR MCP (PR #27 review) ----------------------------------

def test_local_codings_are_stripped_and_their_text_kept():
    r = sanitize({"resourceType": "Practitioner", "id": "p", "qualification": [{"code": {
        "coding": [{"system": "urn:pa-agent:credential", "code": "PT"}], "text": "PT"}}],
        "partOf": {"identifier": {"system": "urn:pa-agent:case-id", "value": "mri-0001"}}})
    assert "urn:pa-agent" not in json.dumps(r)
    assert r["qualification"][0]["code"] == {"text": "PT"}
    assert r["partOf"] == {}


def test_hapi_reference_forms_and_identifier_only_roles():
    from agent.extraction.chart import _ref_id, practitioner
    assert _ref_id("Encounter/enc-9") == "enc-9"
    assert _ref_id("http://hapi:8080/fhir/Encounter/enc-9/_history/1") == "enc-9"
    assert _ref_id("urn:uuid:abc") == "abc" and _ref_id("") == ""
    bundle = small_bundle()
    bundle["entry"] += [
        {"resource": {"resourceType": "Practitioner", "id": "dr", "name": [{"family": "Lee"}],
                      "qualification": [{"code": {"text": "MD"}}]}},
        # a Synthea role points at its practitioner by NPI only: it must be skipped, not crash
        {"resource": {"resourceType": "PractitionerRole", "id": "syn", "practitioner": {
            "identifier": {"system": "http://hl7.org/fhir/sid/us-npi", "value": "1"}},
            "specialty": [{"text": "General Practice"}]}},
        {"resource": {"resourceType": "PractitionerRole", "id": "ours",
                      "practitioner": {"reference": "Practitioner/dr"},
                      "specialty": [{"text": "Orthopedics"}]}},
    ]
    chart = load_chart(bundle)
    assert practitioner(chart, {"reference": "Practitioner/dr"}) == ("Lee", "MD", "Orthopedics")
    assert practitioner(chart, {"identifier": {"value": "1"}}) == ("", "", "")


# --- extractor 0.3: initial-evaluation visits, PMH history, prefilter, de-identification -------

def _note(text, credential="PT", specialty="Physical therapy", ntype="Physical therapy note"):
    from agent.extraction.chart import Note
    return Note("N1", "DocumentReference/n1", date(2026, 3, 1), ntype, "", "Ann Lee", credential,
                specialty, specialty, text)


def test_a_rehab_initial_evaluation_is_also_the_first_visit():
    text = "PHYSICAL THERAPY INITIAL EVAL\nLBP x3 wks."
    reply = {"facts": [fact("evaluation", "PHYSICAL THERAPY INITIAL EVAL")]}
    facts, _, _ = note_llm.extract_note(LLMClient("extractor", FakeProvider([reply]), "f"),
                                        _note(text))
    visits = [f for f in facts if f["type"] == "rehab_visit"]
    assert len(visits) == 1 and visits[0]["value"]["derived"] == "initial_evaluation"
    assert verify_span(text, visits[0])
    # not in a physician's note, and not twice when the model already gave the visit
    doc = _note(text, credential="MD", specialty="Orthopedics", ntype="Consult note")
    facts, _, _ = note_llm.extract_note(LLMClient("extractor", FakeProvider([reply]), "f"), doc)
    assert not [f for f in facts if f["type"] == "rehab_visit"]
    both = {"facts": [fact("evaluation", "PHYSICAL THERAPY INITIAL EVAL"),
                      fact("rehab_visit", "PHYSICAL THERAPY INITIAL EVAL")]}
    facts, _, _ = note_llm.extract_note(LLMClient("extractor", FakeProvider([both]), "f"),
                                        _note(text))
    assert len([f for f in facts if f["type"] == "rehab_visit"]) == 1


def test_history_on_a_pmh_line_is_marked_and_not_a_made_up_candidate():
    text = "S: LBP x3 wks.\nPMH: prediabetes\nPain 6/10."
    reply = {"facts": [fact("history", "PMH: prediabetes")]}
    facts, _, _ = note_llm.extract_note(LLMClient("extractor", FakeProvider([reply]), "f"),
                                        _note(text, credential="MD", specialty="Primary care"))
    assert facts[0]["value"]["section"] == "pmh"
    f = {"fact_id": "F1", **facts[0]}
    s = score([{"doc_id": "DocumentReference/n1", "gold": [], "briefed": []}],
              {"facts": [f], "rejected": []}, [])
    assert not s["made_up"] and [b["quote"] for b in s["background_history"]] == ["PMH: prediabetes"]


def test_the_prefilter_skips_notes_without_back_pain_content_and_records_them():
    bundle = small_bundle()
    bundle["entry"].append(note_entry("zz-flu", "2026-02-25", "Flu sx x2 days, cough. Rest, fluids."))
    replies = [{"facts": []}, {"facts": []}]
    result = extract_chart(load_chart(bundle), LLMClient("extractor", FakeProvider(replies), "f"))
    assert result["run"]["notes_filtered"] == ["DocumentReference/zz-flu"]
    assert result["run"]["notes_read"] == 2 and not result["run"]["notes_unread"]
    assert {c["status"] for c in result["coverage"]} <= {"found", "not_found"}  # not incomplete
    off = extract_chart(load_chart(bundle), LLMClient("extractor", FakeProvider(
        [{"facts": []}] * 3), "f"), prefilter=False)
    assert off["run"]["notes_read"] == 3 and not off["run"]["notes_filtered"]


def test_prompts_go_through_the_deid_gateway():
    bundle = small_bundle()
    bundle["entry"][0]["resource"]["name"] = [{"given": ["Alanna"], "family": "Quixby"}]
    bundle["entry"].append(note_entry("zz-named", "2026-02-26",
                                      "Alanna Quixby here for LBP f/u, PT x6 visits."))
    provider = FakeProvider([{"facts": []}] * 3)
    result = extract_chart(load_chart(bundle), LLMClient("extractor", provider, "f"))
    assert result["run"]["deid"] is True
    sent = " ".join(p for _, p in provider.prompts)
    assert "Quixby" not in sent and "Alanna" not in sent and "[PATIENT_NAME" in sent


# --- PR #43 review: prefilter keeps background-condition notes, one derived visit per note ------

def test_the_prefilter_keeps_notes_naming_background_conditions_without_back_words():
    # what C3 / C4 / C6 rest on can sit in a background note that never mentions the back
    kept = ["Patient has a history of malignant neoplasm of breast (disorder).",
            "Hx HIV, on ART.", "Pt on methotrexate for rheumatoid arthritis.",
            "Fever 38.9 C x2 days.", "Unintentional weight loss, lost 12 lb since spring.",
            "s/p kidney transplant, tacrolimus.", "Multiple sclerosis follow-up.",
            "Fell from a ladder last week.", "Urinary incontinence since Tuesday.",
            "History of IV drug use.", "Prior laminectomy and fusion."]
    for text in kept:
        assert note_llm.relevant(_note(text, credential="MD", specialty="Primary care")), text
    skipped = ["Flu sx x2 days, cough. Rest, fluids.",
               "Ms. Lee here for a medication review. No complaints. Dental cleaning advised."]
    for text in skipped:
        assert not note_llm.relevant(_note(text, credential="MD", specialty="Primary care")), text


def test_a_filtered_background_note_with_a_red_flag_word_is_sent_to_the_model():
    bundle = small_bundle()
    bundle["entry"].append(note_entry("zz-onc", "2026-02-25",
                                      "Oncology f/u: metastatic carcinoma, on chemotherapy."))
    result = extract_chart(load_chart(bundle), LLMClient("extractor", FakeProvider(
        [{"facts": []}] * 3), "f"))
    assert not result["run"]["notes_filtered"] and result["run"]["notes_read"] == 3


def _visits(reply, text):
    facts, _, _ = note_llm.extract_note(LLMClient("extractor", FakeProvider([reply]), "f"),
                                        _note(text))
    return [f for f in facts if f["type"] == "rehab_visit"]


def test_no_derived_visit_when_the_model_gave_the_visit_from_another_line_of_the_note():
    text = "PT INITIAL EVALUATION\nDOS 03/01/26  Visit 1\nLBP x3 wks."
    reply = {"facts": [fact("evaluation", "PT INITIAL EVALUATION"),
                       fact("rehab_visit", "DOS 03/01/26  Visit 1")]}
    visits = _visits(reply, text)
    assert len(visits) == 1 and "derived" not in visits[0]["value"]
    # two initial-evaluation quotes in one note are still one visit
    two = {"facts": [fact("evaluation", "PT INITIAL EVALUATION"),
                     fact("evaluation", "PT IE today")]}
    assert len(_visits(two, "PT INITIAL EVALUATION\nPT IE today, LBP.")) == 1


def test_only_an_initial_evaluation_implies_the_first_visit():
    for title in ("PT INITIAL EVALUATION", "Chiropractic initial examination", "PT IE - A. Lee, PT",
                  "NEW PATIENT EXAM", "Evaluation and plan of care"):
        visits = _visits({"facts": [fact("evaluation", title)]}, title + "\nLBP x3 wks.")
        assert len(visits) == 1 and visits[0]["value"]["derived"] == "initial_evaluation", title
    for title in ("PT re-eval", "Re-examination, visit 8", "Discharge exam", "PT evaluation note",
                  "Exam: lumbar ROM limited", "Lumbar exam today"):
        assert not _visits({"facts": [fact("evaluation", title)]}, title + "\nLBP."), title


def test_mention_gold_scores_family_and_resolved_history():
    gold = [{"doc_id": "DocumentReference/n", "kind": "family_history:0", "quote": "FHx: mother w/ ca",
             "start": 0, "end": 17},
            {"doc_id": "DocumentReference/n", "kind": "resolved_history:1", "quote": "CES 2015",
             "start": 20, "end": 28}]
    facts = [{"fact_id": "F1", "type": "history", "quote": "FHx: mother w/ ca",
              "value": {"subject": "patient", "temporality": "current"},
              "source": {"kind": "note", "doc_id": "DocumentReference/n", "char_start": 0,
                         "char_end": 17}},
             {"fact_id": "F2", "type": "history", "quote": "CES 2015",
              "value": {"subject": "patient", "temporality": "current"},
              "source": {"kind": "note", "doc_id": "DocumentReference/n", "char_start": 20,
                         "char_end": 28}}]
    s = score([{"doc_id": "DocumentReference/n", "gold": gold, "briefed": []}],
              {"facts": facts, "rejected": []}, [])
    assert s["matched"] == 2
    assert sorted(c["why"] for c in s["contradictions"]) == [
        "a family member's condition extracted as the patient's",
        "a resolved past problem extracted as current"]


def test_order_diagnoses_are_icd10_with_snomed_apart_and_the_orderer_is_named():
    spec = json.loads((ROOT / "data" / "scenarios" / "mri-0104.json").read_text(encoding="utf-8"))
    spec["base_patient"] |= {"patient_file": "Alan10_Clean20_aaaa.json", "age_at_request": 30}
    spec["mri_request_date"] = "2026-06-01"
    chart = load_chart(fb.build_case(spec, FIXTURES, fb.load_codes()))
    (order,) = [f for f in structured.extract(chart) if f["type"] == "order"]
    v = order["value"]
    assert v["diagnosis_codes"] == ["M54.50"] and v["diagnosis_snomed"] == ["279039007"]
    assert v["practitioner"] and v["practitioner_id"].startswith("Practitioner/")
    assert v["practitioner_id"] in chart.resources


def test_every_order_field_is_verified_and_the_orderer_id_must_resolve():
    spec = json.loads((ROOT / "data" / "scenarios" / "mri-0104.json").read_text(encoding="utf-8"))
    spec["base_patient"] |= {"patient_file": "Alan10_Clean20_aaaa.json", "age_at_request": 30}
    spec["mri_request_date"] = "2026-06-01"
    bundle = fb.build_case(spec, FIXTURES, fb.load_codes())
    chart = load_chart(bundle)
    (order,) = [f for f in structured.extract(chart) if f["type"] == "order"]
    assert structured.verify_resource_fact(chart, order)
    for field, wrong in (("practitioner", "Dr. Somebody Else"), ("practitioner_id", "Practitioner/x"),
                         ("diagnosis_snomed", ["1234"]), ("diagnosis_codes", ["M54.16"])):
        assert not structured.verify_resource_fact(
            chart, {**order, "value": {**order["value"], field: wrong}}), field
    # a requester that is not a Practitioner in this chart gets no practitioner_id
    sr = next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "ServiceRequest")
    for ref in ("Practitioner?identifier=http://hl7.org/fhir/sid/us-npi|999", "PractitionerRole/x",
                "Practitioner/not-in-chart"):
        sr["requester"] = {"reference": ref}
        (o,) = [f for f in structured.extract(load_chart(bundle)) if f["type"] == "order"]
        assert o["value"]["practitioner_id"] is None, ref


def test_the_heldout_run_keeps_numbers_only_and_reads_test_cases_only():
    from eval.extraction import heldout
    with pytest.raises(ValueError):
        heldout.gold_notes("mri-0001")  # a dev case
    s = {"fact_recall": "3/4", "fhir_recall": "1/1", "gold_quotes": 9, "matched": 8,
         "quote_validity": 1.0, "rejected_quotes": 0,
         "made_up": [{"quote": "secret note text"}], "contradictions": [],
         "background_history": [{"quote": "PMH: secret"}]}
    row = heldout.numbers("mri-9999", s, {"notes_read": 3, "notes_failed": [],
                                          "notes_filtered": ["DocumentReference/x"]})
    assert "secret" not in json.dumps(row)
    assert all(isinstance(v, (int, float)) for k, v in row.items() if k != "case")
    assert heldout.totals([row, row])["facts_found"] == 6
    assert all(cases.split_of(c) == "test" for c in heldout.test_cases())
