import base64
import json
import pathlib
import re
from datetime import date

import pytest

from agent.llm.client import FakeProvider, LLMClient, LLMError
from data.generators import auto_check as ac
from data.generators import fhir_builder as fb
from data.generators import note_facts as nf
from data.generators import note_writer as nw
from data.generators import select_base_patients as sel
from scripts import run_batch as rb

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "synthea" / "fhir"
PATIENT = "Alan10_Clean20_aaaa.json"
FACT_LINE = re.compile(r"^- (\S+) \| (MUST|MAY) \| (.+)$", re.MULTILINE)


@pytest.fixture
def case(tmp_path) -> dict:
    """mri-0001's story built on the fixture patient (case mri-1001)."""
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
    s = json.loads((ROOT / "data" / "scenarios" / "mri-0001.json").read_text(encoding="utf-8"))
    s = {k: v for k, v in s.items() if k != "expected"} | {
        "case_id": "mri-1001", "split": sel.split_of(PATIENT), "mri_request_date": None}
    s["base_patient"] |= {"age_range": {"min": 25, "max": 35}, "age_at_request": None,
                          "patient_file": None}
    (scen / "mri-1001.json").write_text(json.dumps(s), encoding="utf-8")
    r = rb.run(scen, index, pool, out)
    assert not (r["build_failures"] or r["unassigned"])
    return {"scen": scen, "built": out, "notes": tmp_path / "notes"}


def chart(text: str) -> str:
    """The briefing text with its non-clinical wording dropped, as a writer must."""
    return ac.BRIEFING.sub("", text.replace(" -> ", ": "))


def echo_note(system: str, prompt: str, schema: dict) -> dict:
    """A fake LLM that charts each MUST fact as one line and quotes it."""
    must = [(fid, chart(text)) for fid, kind, text in FACT_LINE.findall(prompt) if kind == "MUST"]
    lines = [f"{text}." for _, text in must]
    author = re.search(r"^Author: (?:Dr\. )?(.+?),", prompt, re.MULTILINE).group(1)
    return {"note_text": f"Note - {author}\n" + "\n".join(lines) + "\nROS: denies fever, chills.\n"
                         "pt hx w/ LBP, f/u prn, bilat LE ok.\n",
            "evidence": [{"fact": fid, "quote": text} for fid, text in must]}


def run(case: dict, provider: FakeProvider, **kw):
    client = LLMClient("note_writer", provider, "fake-model")
    return nw.run_case("mri-1001", force=kw.get("force", False), max_attempts=3, dry_run=False,
                       scenarios=case["scen"], built_dir=case["built"], notes_dir=case["notes"],
                       client=client, log=lambda *a: None), client


def test_writes_checks_saves_and_embeds(case):
    r, _ = run(case, FakeProvider(echo_note))
    assert r["written"] == r["embedded"] == r["slots"] == 5
    case_dir = case["notes"] / "mri-1001"
    notes = ac.load_notes(case_dir)
    assert len(notes) == 5
    for n in notes:
        meta = n["meta"]
        for ev in meta["evidence"]:
            assert n["text"][ev["start"]:ev["end"]] == ev["quote"]
        gen = meta["generation"]
        assert gen["provider"] == "fake" and gen["model"] == "fake-model"
        assert gen["prompt_version"] == nw.PROMPT_VERSION and len(gen["prompt_sha256"]) == 64
        assert gen["usage"][0]["input_tokens"]
    spec = json.loads((case["scen"] / "mri-1001.json").read_text(encoding="utf-8"))
    assert ac.check_case(spec, notes)["errors"] == 0
    bundle = json.loads((case["built"] / "mri-1001.json").read_text(encoding="utf-8"))
    assert fb.empty_note_slots(bundle) == []
    assert fb.validate(bundle, "mri-1001", date.fromisoformat(spec["mri_request_date"])) == []
    docs = [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] ==
            "DocumentReference" and fb.TAG_SYSTEM in json.dumps(e["resource"]["meta"])]
    texts = {base64.b64decode(d["content"][0]["attachment"]["data"]).decode() for d in docs}
    assert texts == {n["text"] for n in notes}
    # the orderer's note was given the full history and the MRI order
    order = next(n for n in notes if n["meta"]["slot"]["order_visit"])
    assert {"mri_order", "medication:0:outcome", "rehab:0:visits", "rehab:0:discharge_summary",
            "evaluation:" + notes[0]["meta"]["slot"]["date"] + ":pcp"} <= {
        e["fact"] for e in order["meta"]["evidence"]}


def test_existing_notes_are_not_regenerated_without_force(case):
    run(case, FakeProvider(echo_note))
    before = {p.name: p.read_text(encoding="utf-8")
              for p in (case["notes"] / "mri-1001").iterdir()}
    # a rebuild empties the slots; rerunning only re-embeds (the fake has no replies to give)
    spec = json.loads((case["scen"] / "mri-1001.json").read_text(encoding="utf-8"))
    built = fb.build_case(spec, case["scen"].parent / "pool", fb.load_codes())
    (case["built"] / "mri-1001.json").write_text(json.dumps(built), encoding="utf-8")
    r, client = run(case, FakeProvider([]))
    assert (r["written"], r["embedded"], client.calls) == (0, 5, [])
    after = {p.name: p.read_text(encoding="utf-8") for p in (case["notes"] / "mri-1001").iterdir()}
    assert before == after
    r, _ = run(case, FakeProvider(echo_note), force=True)
    assert r["written"] == 5


def test_a_rejected_draft_is_retried_with_feedback(case):
    calls = []

    def first_bad(system, prompt, schema):
        calls.append(prompt)
        note = echo_note(system, prompt, schema)
        if len(calls) == 1:
            note["note_text"] += "Pt had a fall last week; BP 130/85.\n"
        return note
    run(case, FakeProvider(first_bad))
    assert "YOUR PREVIOUS DRAFT WAS REJECTED" in calls[1] and "'fall'" in calls[1]
    meta = ac.load_notes(case["notes"] / "mri-1001")[0]["meta"]
    assert meta["generation"]["attempts"] == 2 and len(meta["generation"]["usage"]) == 2
    rejected = list((case["notes"] / ".rejected").iterdir())
    assert len(rejected) == 1 and "BP 130/85" in rejected[0].read_text(encoding="utf-8")


def test_gives_up_after_max_attempts(case):
    def always_bad(system, prompt, schema):
        return {"note_text": "pain 9/10", "evidence": []}
    with pytest.raises(LLMError, match="no draft passed auto_check in 3 attempts"):
        run(case, FakeProvider(always_bad))
    assert not (case["notes"] / "mri-1001").exists()


def test_saved_note_for_a_different_slot_is_refused(case):
    run(case, FakeProvider(echo_note))
    meta_path = case["notes"] / "mri-1001" / "note-0.evidence.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["slot"]["date"] = "2020-01-01"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(LLMError, match="different slot"):
        run(case, FakeProvider([]))


def test_locate_maps_whitespace_variants_onto_the_note():
    text = "Pain  7/10\ntoday, worse w/ sitting"
    assert nw.locate(text, "Pain 7/10 today") == ("Pain  7/10\ntoday", 0, 16)
    assert nw.locate(text, "not there") is None


def test_patient_context_drops_criterion_topics_and_employment():
    bundle = {"entry": [
        {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "gender": "male",
                                                "birthDate": "1980-10-12"}},
        *[{"fullUrl": f"urn:uuid:c{i}", "resource": {
            "resourceType": "Condition", "onsetDateTime": "2020-01-01T00:00:00Z",
            "code": {"text": t}}} for i, t in enumerate([
                "Hypertension (disorder)", "Acute bronchitis (disorder)", "Stress (finding)",
                "Full-time employment (finding)", "Gingivitis (disorder)"])],
        {"fullUrl": "urn:uuid:m", "resource": {
            "resourceType": "MedicationRequest", "status": "active", "authoredOn": "2021-01-01",
            "medicationCodeableConcept": {"text": "lisinopril 10 MG Oral Tablet"}}},
    ]}
    ctx = nw.patient_context({}, bundle, date(2026, 1, 1))
    assert ctx["age"] == 45 and ctx["problems"] == ["Hypertension"]
    assert ctx["social_history"] == ["Stress"] and ctx["omitted"] == ["Acute bronchitis"]
    assert ctx["medications"] == ["lisinopril 10 MG Oral Tablet"]


def test_a_from_base_condition_stays_in_the_patient_context_even_if_synthea_abated_it():
    bundle = {"entry": [
        {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "gender": "female",
                                               "birthDate": "1970-01-01"}},
        {"fullUrl": "urn:uuid:c", "resource": {
            "resourceType": "Condition", "onsetDateTime": "2020-06-22T00:00:00Z",
            "abatementDateTime": "2024-01-19T00:00:00Z",
            "code": {"text": "Rheumatoid arthritis (disorder)"}}}]}
    spec = {"chart_data": {"history": [{"from_base": "rheumatoid_arthritis"}]}}
    assert nw.patient_context(spec, bundle, date(2026, 9, 2))["problems"] == ["Rheumatoid arthritis"]
    assert nw.patient_context({}, bundle, date(2026, 9, 2))["problems"] == []
    assert "inflammatory" in nf.permitted_topics(spec_of("mri-0102"),
                                                 nf.day(spec_of("mri-0102"), 20))


# --- auto_check ----------------------------------------------------------------------------------

def spec_of(case_id: str) -> dict:
    return json.loads((ROOT / "data" / "scenarios" / f"{case_id}.json").read_text(encoding="utf-8"))


def slot(spec: dict, days_before: int, **kw) -> dict:
    d = nf.day(spec, days_before).isoformat()
    s = {"index": 0, "slot_id": f"{spec['case_id']}:note-0", "date": d, "label": "PCP progress note",
         "kind": "provider", "source": "pcp_note", "order_visit": False,
         "author": {"name": "Dr. A", "credential": "MD", "specialty": "Primary care"},
         "encounter": {"service": "Primary care", "start": "09:00", "end": "09:30"},
         "related": None, "related_key": None, "first_note": False, "first_after": {}}
    return s | kw


CTX = {"age": 45, "sex": "male", "birth_date": "1980-10-12", "problems": [], "medications": []}


def problems(spec: dict, s: dict, text: str, ctx: dict = CTX) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for p in ac.check_note(spec, {"text": text, "meta": {"slot": s, "patient": ctx,
                                                         "evidence": []}}):
        if p["check"] not in ("required_fact", "author"):
            out.setdefault(p["check"], []).append(p["message"])
    return out


def test_auto_check_catches_invented_facts():
    spec = spec_of("mri-0001")
    s = slot(spec, 95)
    text = ("46 yo M, fell last week. BP 128/82. Tried ibuprofen 800 mg. Pain 8/10 on 12/01/2025 "
            "shooting into R leg. Some numbness L foot. Lumbar xrays neg. Symptoms x 2 years. "
            "PT x 4 done. Wt 210 lbs. ODI 40.")
    got = problems(spec, s, text)
    assert set(got) == {"age", "invented_measurement", "medication", "dose", "pain_score", "date",
                        "laterality", "forbidden_content", "duration", "visit_count"}
    assert any("'fell'" in m for m in got["forbidden_content"])
    assert any("xrays" in m for m in got["forbidden_content"])  # a negative result is still a test


def test_auto_check_accepts_templated_negatives_and_spec_facts():
    spec = spec_of("mri-0001")
    text = ("45 yo M w/ LBP x 3 days, onset 11/24/2025, radiating down L leg. Pain 7/10. "
            "Started naproxen 500 mg PO BID.\nROS: denies fever, chills, wt loss, B/B changes, "
            "saddle anesthesia. No numbness/tingling. Fever: neg.\nNo prior imaging.\n"
            "Strength 5/5 bilat, DTRs 2+ symmetric, sensation intact. F/u in 4 wks.")
    assert problems(spec, slot(spec, 95), text) == {}


def test_auto_check_flags_pasted_briefing_and_machine_clean_notes():
    spec = spec_of("mri-0001")
    got = problems(spec, slot(spec, 95), "Back pain onset 11/24/2025, 3 days before this note.")
    assert "pasted_briefing" in got
    clean = ("The patient reports low back pain radiating down the left leg. " * 12).strip()
    assert "too_clean" in problems(spec, slot(spec, 95), clean)
    messy = clean + " pt w/ LBP, hx neg, f/u prn."
    assert "too_clean" not in problems(spec, slot(spec, 95), messy)


def test_auto_check_discharge_summary_only_if_spec_has_one():
    spec = spec_of("mri-0001")
    assert "discharge_summary" not in problems(spec, slot(spec, 7), "PT discharge summary reviewed.")
    spec["rehab_courses"][0]["discharge_summary"] = False
    assert "discharge_summary" in problems(spec, slot(spec, 7), "PT discharge summary reviewed.")


def test_auto_check_fhir_only_findings_and_negated_findings():
    spec = spec_of("mri-0104")  # elevated ESR is documented only in FHIR
    fhir_only = [f["finding"] for f in nf.fhir_only_findings(spec)]
    assert fhir_only == ["elevated_esr"]
    got = problems(spec, slot(spec, 0), "ESR pending.")
    assert "fhir_only_in_note" in got
    spec = spec_of("mri-0107")  # neurogenic claudication documented in notes
    got = problems(spec, slot(spec, 0), "Pt denies claudication.")
    assert "negates_spec_finding" in got


def test_facts_follow_documentation_conflicts():
    spec = spec_of("mri-0007")  # onset 56 d per the PCP note, 28 d per the PT note
    pcp = {f["id"]: f for f in nf.facts_for(spec, slot(spec, 20), CTX)}
    pt = {f["id"]: f for f in nf.facts_for(spec, slot(spec, 20, source="pt_note",
                                                     kind="rehab_progress"), CTX)}
    assert pcp["conflict:0:0"]["check"]["onset"] == nf.day(spec, 56).isoformat()
    assert pt["conflict:0:1"]["check"]["onset"] == nf.day(spec, 28).isoformat()
    assert "onset" not in pcp and "onset" not in pt


def test_facts_never_state_future_outcomes():
    spec = spec_of("mri-0001")
    early = {f["id"] for f in nf.facts_for(spec, slot(spec, 60), CTX)}
    assert "medication:0:outcome" not in early  # naproxen ends 50 days before the request
    late = {f["id"]: f for f in nf.facts_for(spec, slot(spec, 7, order_visit=True), CTX)}
    assert late["medication:0:outcome"]["required"] and late["mri_order"]["required"]


def test_finished_background_med_is_briefed_as_past():
    spec = spec_of("mri-0001")
    spec["chart_data"] = {"background_meds": [{"name": "prednisone 20 mg PO daily",
                                               "start_days_before_request": 900,
                                               "end_days_before_request": 880}]}
    (fact,) = [f for f in nf.facts_for(spec, slot(spec, 7), CTX)
               if f["id"] == "chart:background_meds:0"]
    assert fact["text"].startswith("Past medication") and "NOT taken now" in fact["text"]
    spec["chart_data"]["background_meds"][0]["end_days_before_request"] = None
    (fact,) = [f for f in nf.facts_for(spec, slot(spec, 7), CTX)
               if f["id"] == "chart:background_meds:0"]
    assert fact["text"].startswith("Ongoing medication")


def test_explained_weight_loss_note_must_state_the_cause():
    spec = spec_of("mri-0001")
    spec["findings"] = [{"finding": "weight_loss_explained", "days_before_request": 7,
                         "detail": "intentional_diet", "documented_in": ["note"]}]
    (fact,) = [f for f in nf.facts_for(spec, slot(spec, 7), CTX) if f["id"] == "finding:0"]
    assert fact["required"] and "intentional" in fact["text"]
    assert ac._states(fact, "Lost 15 lb since Jan on a low-carb diet, weight loss intentional") is None
    assert ac._states(fact, "Reports weight loss of 15 lb") is not None
    # the topic is permitted: a note may mention the weight loss
    assert "weight_loss" in nf.permitted_topics(spec, nf.day(spec, 7))


def test_a_urinary_tract_infection_is_not_a_bladder_symptom():
    topics = {h[0] for h in nf.topic_hits("Treated for a urinary tract infection 3 wks ago; "
                                          "urine culture grew E. coli.")}
    assert "infection" in topics and "bladder_bowel" not in topics
    for symptom in ("urinary retention", "urinary frequency", "urine leakage", "bladder urgency"):
        assert "bladder_bowel" in {h[0] for h in nf.topic_hits(symptom)}, symptom
    # a spec whose only infection source is a UTI (P5 #9): naming the UTI is allowed in a note
    spec = spec_of("mri-0001")
    spec["chart_data"] = {"history": [{"condition": "urinary_tract_infection",
                                       "onset_days_before_request": 24,
                                       "resolved_days_before_request": 17}]}
    spec["findings"] = [{"finding": "iv_drug_use_or_other_infection_source",
                         "days_before_request": 24, "detail": "other_infection_source",
                         "documented_in": ["fhir", "note"]}]
    got = problems(spec, slot(spec, 7), "Dr. A. Seen 3 wks ago for a urinary tract infection, "
                                        "treated, resolved.")
    assert "forbidden_content" not in got, got


NOTES_DIR = ROOT / "data" / "notes"


@pytest.mark.parametrize("case_dir", sorted(p for p in NOTES_DIR.glob("mri-*") if p.is_dir()),
                         ids=lambda p: p.name)
def test_committed_notes_pass_auto_check(case_dir):
    spec = spec_of(case_dir.name)
    report = ac.check_case(spec, ac.load_notes(case_dir))
    assert report["errors"] == 0, ac.render(report)


# --- notes written in a Claude Code session (--drafts-dir) ---------------------------------------

def session_run(case: dict, drafts: pathlib.Path, **kw):
    return nw.run_case("mri-1001", force=kw.get("force", True), max_attempts=3, dry_run=False,
                       scenarios=case["scen"], built_dir=case["built"], notes_dir=case["notes"],
                       client=nw.SessionDrafts(drafts, "claude-test-model"), log=lambda *a: None)


def prompt_of(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8").split("=== USER ===\n", 1)[1].removesuffix("\n")


def test_session_drafts_share_the_api_pipeline(case, tmp_path):
    drafts = tmp_path / "drafts"
    for i in range(5):  # each run stops at the first slot without a draft and writes its prompt
        with pytest.raises(nw.DraftNeeded) as e:
            session_run(case, drafts)
        assert e.value.path == drafts / f"note-{i}.json"
        draft = echo_note("", prompt_of(e.value.prompt_path), {})
        e.value.path.write_text(json.dumps(draft | {"typos": []}), encoding="utf-8")
    r = session_run(case, drafts)
    assert r["written"] == r["embedded"] == 5
    notes = ac.load_notes(case["notes"] / "mri-1001")
    gen = notes[0]["meta"]["generation"]
    assert (gen["provider"], gen["model"], gen["attempts"]) == (
        "claude-code-session", "claude-test-model", 1)
    assert gen["prompt_version"] == nw.PROMPT_VERSION and len(gen["prompt_sha256"]) == 64
    # the prompt a draft was written from is exactly what the API would have been sent
    assert gen["prompt_sha256"] == nw.sha256(nw.SYSTEM + "\n\n" + prompt_of(drafts /
                                                                          "note-0.prompt.txt"))
    bundle = json.loads((case["built"] / "mri-1001.json").read_text(encoding="utf-8"))
    assert fb.empty_note_slots(bundle) == []


def test_a_failed_session_draft_asks_for_the_next_attempt_with_feedback(case, tmp_path):
    drafts = tmp_path / "drafts"
    with pytest.raises(nw.DraftNeeded) as e:
        session_run(case, drafts)
    bad = echo_note("", prompt_of(e.value.prompt_path), {})
    bad["note_text"] += "Pt fell last week.\n"
    (drafts / "note-0.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(nw.DraftNeeded) as e:
        session_run(case, drafts)
    assert e.value.path == drafts / "note-0.2.json"
    retry = prompt_of(e.value.prompt_path)
    assert "YOUR PREVIOUS DRAFT WAS REJECTED" in retry and "'fell'" in retry
    good = echo_note("", prompt_of(drafts / "note-0.prompt.txt"), {})
    (drafts / "note-0.2.json").write_text(json.dumps(good), encoding="utf-8")
    with pytest.raises(nw.DraftNeeded) as e:
        session_run(case, drafts)
    assert e.value.path == drafts / "note-1.json"
    meta = ac.load_notes(case["notes"] / "mri-1001")[0]["meta"]
    assert meta["generation"]["attempts"] == 2


def test_cli_drafts_dir_exits_3_and_prints_prompts(case, tmp_path, capsys):
    drafts = tmp_path / "drafts"
    code = nw.main(["mri-1001", "--force", "--drafts-dir", str(drafts), "--print-prompts",
                    "--scenarios-dir", str(case["scen"]), "--built-dir", str(case["built"]),
                    "--notes-dir", str(case["notes"])])
    out = capsys.readouterr().out
    assert code == 3 and "=== SYSTEM ===" in out and "NOTE TO WRITE: PCP progress note" in out
    assert (drafts / "mri-1001" / "note-0.prompt.txt").exists()


def test_auto_check_review_rules():
    spec = spec_of("mri-0001")
    s = slot(spec, 7)
    for artifact in ("LBP onset 11/24/25, ~13 wks ago (91 days).", "on it since 01/01/26.",
                     "sx despite tx unchanged.", "MRI L-spine (CPT 72148).",
                     "PT 12/08/25, 12/15/25, 12/22/25, 12/29/25.", "ADLs: difficulty lifting.",
                     "ibuprofen -> no relief.", "Meds: background meds none."):
        assert "pasted_briefing" in problems(spec, s, artifact), artifact
    assert "pasted_briefing" not in problems(spec, s, "MRI L-spine w/o contrast, PT x6.")
    long = "pt w/ LBP, hx neg, f/u prn. " + "Pateint tolerates sitting poorly at work. " * 25

    def typo_problems(typos):
        meta = {"slot": s, "patient": CTX, "evidence": [], "typos": typos}
        return [p for p in ac.check_note(spec, {"text": long, "meta": meta})
                if p["check"] == "typo"]
    assert [p["severity"] for p in typo_problems([])] == ["warning"]
    assert typo_problems([{"typo": "Pateint", "correct": "Patient"}]) == []
    assert typo_problems([{"typo": "Pateint", "correct": "naproxen"}])[0]["severity"] == "error"
    assert typo_problems([{"typo": "zzz", "correct": "z"}])[0]["severity"] == "error"


def test_shared_sentences_warn_unless_copy_forward():
    a = {"text": 'Pt reports he cannot tolerate sitting through a full shift at the office. "my back '
                 'is killing me at work every single day"', "meta": {"slot": {"slot_id": "n0"}}}
    b = {"text": 'Pt reports he cannot tolerate sitting through a full shift at the office. Also '
                 '"my back is killing me at work every single day"', "meta": {"slot": {"slot_id": "n1"}}}
    got = ac.shared_sentences([a, b])
    assert len(got) == 1 and got[0]["severity"] == "warning" and got[0]["note"] == "n1"


def test_slots_rewrites_only_the_named_notes(case):
    run(case, FakeProvider(echo_note))
    case_dir = case["notes"] / "mri-1001"
    for i in (0, 3):  # mark two saved notes: only the rewritten one loses its mark
        with (case_dir / f"note-{i}.txt").open("a", encoding="utf-8") as f:
            f.write("MARK\n")
    client = LLMClient("note_writer", FakeProvider(echo_note), "fake-model")
    r = nw.run_case("mri-1001", force=True, max_attempts=3, dry_run=False, scenarios=case["scen"],
                    built_dir=case["built"], notes_dir=case["notes"], client=client,
                    log=lambda *a: None, only={3})
    assert (r["written"], r["embedded"], len(client.calls)) == (1, 5, 1)
    marked = {p.name for p in case_dir.glob("note-*.txt")
              if "MARK" in p.read_text(encoding="utf-8")}
    assert marked == {"note-0.txt"}


def test_auto_check_flags_texture_that_changes_a_response_or_the_course():
    spec = spec_of("mri-0001")  # naproxen partial, cyclobenzaprine and PT no relief, unchanged
    s = slot(spec, 7)
    for drift in ("Cyclobenzaprine 10 mg PO qHS since 01/01/26, sleeping a little better.",
                  "Feels a bit better since starting PT.",
                  "Naproxen 500 mg PO BID, pain resolved on it.",
                  "Pain is slowly improving."):
        assert "response_drift" in problems(spec, s, drift), drift
    for fine in ("Naproxen helped partially; cyclobenzaprine gave no relief.",
                 "PT didn't help, no relief w/ cyclobenzaprine.", "Pain better with lying down.",
                 "Would benefit from skilled PT to improve sitting tolerance.",
                 "f/u in 2-3 wks if not better."):
        assert "response_drift" not in problems(spec, s, fine), fine


def test_inability_to_void_reports_retention_not_a_denial():
    spec = spec_of("mri-0004")  # urinary retention documented in notes
    s = slot(spec, 0, kind="ed", source="ed_note")
    for text in ("Has not been able to void since arrival.", "Unable to fully void this am.",
                 "Cannot empty her bladder."):
        assert "negates_spec_finding" not in problems(spec, s, text), text
    assert "negates_spec_finding" in problems(spec, s, "Denies urinary retention.")


def test_a_conflicting_onset_after_the_start_of_care_is_a_charted_field_not_a_duration():
    spec = spec_of("mri-0007")  # the PT value (28 d) is later than the PT start (48 d)
    pt = slot(spec, 13, source="pt_note", kind="rehab_discharge")
    fact = {f["id"]: f for f in nf.facts_for(spec, pt, CTX)}["conflict:0:1"]
    assert fact["required"] and "onset date field" in fact["text"] and "ago" not in fact["text"]
    ie = slot(spec, 48, source="pt_note", kind="rehab_initial")
    assert not any(f["id"].startswith("conflict:") for f in nf.facts_for(spec, ie, CTX))


def test_durations_written_without_a_space_are_checked():
    spec = spec_of("mri-0002")  # onset 21 d before the request; first visit 18 d before
    s = slot(spec, 18)
    assert "duration" in problems(spec, s, "LBP x9 days, midline.")
    assert "duration" not in problems(spec, s, "LBP x3 days, midline.")
    assert "duration" not in problems(spec, s, "ibuprofen 600 mg PO TID w/ food x2 wks")


def test_a_notes_source_conflict_puts_the_other_count_in_every_note():
    spec = spec_of("mri-0008")  # FHIR: 6 PT visits; every note: 2
    pt = slot(spec, 35, source="pt_note", kind="rehab_discharge")
    facts = {f["id"]: f for f in nf.facts_for(spec, pt, CTX)}
    assert facts["conflict:0:1"]["check"] == {"number": 2}
    assert not any(k.startswith("rehab:0:visit:") for k in facts)  # never "visit #6"
    pcp = slot(spec, 6, order_visit=True)
    assert "conflict:0:1" in {f["id"] for f in nf.facts_for(spec, pcp, CTX)}
    assert "visit_count" in problems(spec, pcp, "PT x6 visits, no relief.")
    assert "visit_count" not in problems(spec, pcp, "PT x2 visits, no relief.")



def test_a_note_must_name_its_author():
    spec = spec_of("mri-0002")
    s = slot(spec, 18) | {"author": {"name": "Rosa Iglesias", "credential": "RN",
                                     "specialty": "Outpatient nursing"}}
    note = {"meta": {"slot": s, "patient": CTX, "evidence": []}}
    checks = {p["check"] for p in ac.check_note(spec, note | {"text": "Pain 6/10. D. Okafor RN"})}
    assert "author" in checks
    checks = {p["check"] for p in ac.check_note(spec, note | {"text": "Pain 6/10. R. Iglesias RN"})}
    assert "author" not in checks


def test_checker_false_positives_found_writing_the_exemplar_notes():
    def hits(text):
        return {(t, neg) for t, _, _, neg in nf.topic_hits(text)}
    # the study name negates nothing; a bullet on the next line is not a trailing "-"
    assert ("lesion", False) in hits("MRI L-spine w/o contrast ordered to characterize the L2 lesion")
    assert ("stenosis", False) in hits("severe L4-L5 central stenosis\n- naproxen 500 mg PO BID")
    assert ("lesion", True) in hits("no lesion seen")
    # an epidural abscess is an infection, the anesthetic is not sensory loss
    assert {t for t, _ in hits("concern for epidural abscess")} == {"infection"}
    assert hits("Anesthesia: general endotracheal. Placed under general anesthesia.") == set()
    assert ("sensory_loss", True) in hits("saddle anesthesia: neg")
    # the C9 sign in its usual phrasings
    for s in ("pain worse w/ standing", "worse with prolonged standing",
              "lumbar extension reproduces her leg pain"):
        assert "extension_pain" in {t for t, _ in hits(s)}, s
    # lab concentrations are not drug doses
    assert [m.group(0) for m in ac.MG_RX.finditer("CRP 14 mg/L, naproxen 500 mg")] == ["500 mg"]


def test_a_note_dated_before_the_episode_knows_nothing_about_it():
    spec = spec_of("mri-0105")  # laminectomy 250 d before the request, onset 18 d
    op = slot(spec, 250, kind="procedure", source="spine_surgery_note")
    ids = {f["id"] for f in nf.facts_for(spec, op, CTX)}
    assert not ids & {"pain_character", "symptom_course", "adl:0", "activity_modification:0"}



# --- note pipeline: impressions, mentions, misspelled findings (P4 mri-4005, P7 #3 / #5) ------

def test_an_imaging_impression_permits_what_it_states_from_the_report_date():
    spec = spec_of("mri-0001")
    spec["chart_data"] = {"imaging": [{"study": "xray_lumbar", "days_before_request": 12,
                                       "shows": [], "impression": "L2 lucent lesion, neoplasm not "
                                       "excluded. No fracture."}]}
    on = nf.permitted_topics(spec, nf.day(spec, 12))
    assert "cancer" in on and "trauma" not in on  # "No fracture" is negated: not permitted
    assert "cancer" not in nf.permitted_topics(spec, nf.day(spec, 13))  # not before the report


def test_a_family_history_mention_is_briefed_and_allowed_only_with_its_cue():
    spec = spec_of("mri-0001")
    spec["documentation"]["mentions"] = [{"mention": "family_history", "topic": "cancer",
                                          "detail": "mother, breast cancer at 58"}]
    s = slot(spec, 7)
    (fact,) = [f for f in nf.facts_for(spec, s, CTX) if f["id"] == "family_history:0"]
    assert fact["required"] and "NOT the patient's own" in fact["text"]
    assert ac._states(fact, "FHx: mother w/ breast cancer") is None
    assert ac._states(fact, "hx breast cancer") is not None  # no relative named
    ok = problems(spec, s, "Dr. A.\nFHx: mother - breast cancer at 58.")
    assert "forbidden_content" not in ok, ok
    bad = problems(spec, s, "Dr. A.\nPMH: breast cancer.")
    assert "forbidden_content" in bad
    ctx = CTX | {"social_history": [], "allergies": []}
    assert "except the family / past history fact" in nw.build_prompt(spec, s, ctx, [fact], [])


def test_a_resolved_history_mention_needs_a_past_cue():
    spec = spec_of("mri-0001")
    spec["documentation"]["mentions"] = [{"mention": "resolved_history", "topic": "cauda_equina",
                                          "detail": "cauda equina syndrome 2015, decompressed, "
                                                    "fully resolved"}]
    s = slot(spec, 7)
    assert "forbidden_content" not in problems(
        spec, s, "Dr. A.\nPMH: cauda equina syndrome 2015, s/p decompression, resolved.")
    assert "forbidden_content" in problems(spec, s, "Dr. A.\nConcern for cauda equina.")


def test_misspelled_findings_are_matched_through_their_declared_typos():
    spec = spec_of("mri-0001")
    spec["findings"] = [{"finding": "asymmetric_reflexes", "days_before_request": 7,
                         "detail": "achilles_hyporeflexia", "documented_in": ["note"]}]
    spec["documentation"]["doc_style"] = ["abbreviated", "misspelled_findings"]
    s = slot(spec, 7)
    text = "Dr. A.\nasymetric reflx, L achilles."
    facts = nf.facts_for(spec, s, CTX)
    (f,) = [x for x in facts if x["id"] == "finding:0"]
    q = "asymetric reflx, L achilles"
    assert ac._states(f, q) is not None  # the misspellings alone hide the topic
    note = {"text": text, "meta": {"slot": s, "patient": CTX, "typos": [
        {"typo": "asymetric", "correct": "asymmetric"}, {"typo": "reflx", "correct": "reflex"}],
        "evidence": [{"fact": "finding:0", "quote": q, "start": text.index(q),
                      "end": text.index(q) + len(q)}]}}
    checks = {p["check"] for p in ac.check_note(spec, note)}
    assert "evidence_states_fact" not in checks and "misspelling" not in checks
    note["meta"]["typos"] = []
    note["text"] = text.replace("asymetric reflx", "asymmetric reflex")
    q2 = q.replace("asymetric reflx", "asymmetric reflex")
    note["meta"]["evidence"] = [{"fact": "finding:0", "quote": q2, "start": note["text"].index(q2),
                                 "end": note["text"].index(q2) + len(q2)}]
    assert "misspelling" in {p["check"] for p in ac.check_note(spec, note)}


def test_mention_topics_in_the_schema_match_the_lexicon():
    schema = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    topics = schema["properties"]["documentation"]["properties"]["mentions"]["items"][
        "properties"]["topic"]["enum"]
    assert sorted(topics) == sorted(nf.TOPICS)


def test_a_note_may_repeat_its_spec_impression_even_when_it_negates_a_topic():
    spec = spec_of("mri-0001")
    spec["findings"] = [{"finding": "lumbar_trauma", "days_before_request": 30,
                         "documented_in": ["note"]}]
    imp = "No acute fracture or malalignment of the lumbar spine."
    spec["chart_data"] = {"imaging": [{"study": "xray_lumbar", "days_before_request": 30,
                                       "shows": [], "impression": imp}]}
    s = slot(spec, 30, kind="radiology")
    assert "negates_spec_finding" not in problems(spec, s, f"Dr. A.\nImpression: {imp}")
    # outside the verbatim impression a negated trauma word is still a contradiction
    assert "negates_spec_finding" in problems(spec, s, "Dr. A.\nNo injury, no fall reported.")


def test_the_prompt_forbids_charting_finding_category_names():
    assert "Never write the category name itself" in nw.SYSTEM
    assert "suspected malignancy" in nw.SYSTEM and "concern for metastatic disease" in nw.SYSTEM


@pytest.mark.parametrize("finding,phrase", [
    ("suspected_malignancy", "concern for metastatic disease"),
    ("suspected_spinal_infection", "r/o discitis"),
    ("suspected_inflammatory_process", "concern for inflammatory back pain"),
    ("suspected_demyelinating_process", "query demyelinating disease"),
    ("pain_worse_standing_or_extension", "back pain worse w/ prolonged standing and on extension"),
    ("neurogenic_claudication", "neurogenic claudication"),  # ordinary charting, not banned
])
def test_every_suggested_phrasing_satisfies_its_findings_check(finding, phrase):
    """Prompt 6 bans the category names: each phrasing it suggests instead must still pass the
    finding's evidence check, or the finding could never be charted."""
    assert phrase in nw.SYSTEM
    fact = {"id": "finding:0", "text": "", "required": True,
            "check": {"topics": sorted(nf.finding_topics(finding))}}
    assert ac._states(fact, phrase) is None, phrase
    banned = finding.replace("_", " ")
    if finding != "neurogenic_claudication":
        assert banned in nw.SYSTEM and f'"{banned}"' in nw.SYSTEM.split("Clinical terms")[0]


def test_a_mention_cue_only_excuses_its_own_clause_and_must_say_the_problem_is_over():
    spec = spec_of("mri-0001")
    spec["documentation"]["mentions"] = [{"mention": "resolved_history", "topic": "cauda_equina",
                                          "detail": "cauda equina syndrome 2015, resolved"}]
    s = slot(spec, 7)
    assert "forbidden_content" not in problems(spec, s, "Dr. A.\nPMH: CES in 2015, resolved.")
    # same line, other clause: the cue does not reach across the semicolon
    assert "forbidden_content" in problems(spec, s, "Dr. A.\nPMH: htn, resolved; now cauda equina.")
    # "prior", "treated" and a bare year are not enough
    for line in ("prior cauda equina.", "cauda equina 2015, treated."):
        assert "forbidden_content" in problems(spec, s, f"Dr. A.\nPMH: {line}"), line


# --- PR #39 review: resolved_history topics, category names, misspellings in the finding ---------

@pytest.mark.parametrize("topic", ["cancer", "spine_surgery", "inflammatory", "demyelinating",
                                   "immunosuppression", "lesion", "trauma", "iv_drug_use"])
def test_resolved_history_refuses_a_topic_the_policy_counts_however_old(topic):
    """ground_truth ignores mentions, so a "resolved breast cancer" (C3 counts any cancer history)
    or "s/p laminectomy" (C7: any prior lumbar surgery) as a mention would give a wrong key."""
    spec = spec_of("mri-0001")
    spec["documentation"]["mentions"] = [{"mention": "resolved_history", "topic": topic,
                                          "detail": "years ago, resolved"}]
    (msg,) = nf.mention_problems(spec)
    assert topic in msg and "encode it as a finding" in msg
    with pytest.raises(ValueError, match="resolved_history"):
        nf.mentions(spec)
    schema = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    from jsonschema import Draft202012Validator
    assert any("is not one of" in e.message for e in Draft202012Validator(schema).iter_errors(spec))
    # a relative's condition satisfies no criterion: family_history takes any topic
    spec["documentation"]["mentions"][0]["mention"] = "family_history"
    assert not nf.mention_problems(spec) and nf.mentions(spec)


def test_resolved_history_topics_in_the_schema_match_note_facts():
    schema = json.loads((ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    item = schema["properties"]["documentation"]["properties"]["mentions"]["items"]
    assert item["if"]["properties"]["mention"]["const"] == "resolved_history"
    assert set(item["then"]["properties"]["topic"]["enum"]) == nf.RESOLVED_HISTORY_TOPICS
    assert nf.RESOLVED_HISTORY_TOPICS <= set(nf.TOPICS)
    # every allowed topic is a current-state sign: none permits a C3-C10 history finding
    history = {"cancer_history", "prior_lumbar_surgery", "immunosuppression",
               "suspected_inflammatory_process", "suspected_demyelinating_process", "pagets_disease",
               "iv_drug_use_or_other_infection_source", "lumbar_trauma"}
    assert not any(nf.TOPICS[t][1] & history for t in nf.RESOLVED_HISTORY_TOPICS)


def test_the_prompt_bans_exactly_the_category_names_auto_check_fails():
    banned = nw.SYSTEM.split("Never write the category name itself (")[1].split(")")[0]
    assert re.findall(r'"([^"]+)"', banned) == list(nf.CATEGORY_NAMES)
    assert "neurogenic claudication" not in nf.CATEGORY_NAMES


@pytest.mark.parametrize("text", ["Dr. A.\nA/P: suspected malignancy, MRI ordered.",
                                  "Dr. A.\nDx: Suspected_Spinal_Infection",
                                  "Dr. A.\npain worse standing-or extension"])
def test_a_note_naming_a_finding_category_fails(text):
    spec = spec_of("mri-0001")
    s = slot(spec, 7)
    assert "category_name" in problems(spec, s, text)
    # clinical wording, and a clinical term that is also a finding name, pass
    for ok in ("Dr. A.\nconcern for metastatic disease", "Dr. A.\nneurogenic claudication"):
        assert "category_name" not in problems(spec, s, ok)


def test_the_category_name_rule_applies_from_prompt_6():
    spec = spec_of("mri-0001")
    s = slot(spec, 7)
    meta = {"slot": s, "patient": CTX, "evidence": []}
    text = "Dr. A.\nA/P: suspected malignancy."
    for version, fails in (("note-writer-5", False), ("note-writer-6", True),
                           ("note-writer-7", True)):
        note = {"text": text, "meta": meta | {"generation": {"prompt_version": version}}}
        got = "category_name" in {p["check"] for p in ac.check_note(spec, note)}
        assert got is fails, version


def test_a_misspelling_must_be_in_the_findings_own_words():
    spec = spec_of("mri-0001")
    spec["findings"] = [{"finding": "asymmetric_reflexes", "days_before_request": 7,
                         "detail": "achilles_hyporeflexia", "documented_in": ["note"]}]
    spec["documentation"]["doc_style"] = ["abbreviated", "misspelled_findings"]
    s = slot(spec, 7)
    (f,) = [x for x in nf.facts_for(spec, s, CTX) if x["id"] == "finding:0"]
    q = "asymmetric reflexes, pt anxous"
    assert not ac._misspells_finding(f, q, [("anxous", "anxious")])
    assert ac._misspells_finding(f, "asymetric reflexes, pt anxious", [("asymetric", "asymmetric")])
    text = f"Dr. A.\n{q}."
    note = {"text": text, "meta": {"slot": s, "patient": CTX,
                                   "typos": [{"typo": "anxous", "correct": "anxious"}],
                                   "evidence": [{"fact": "finding:0", "quote": q,
                                                 "start": text.index(q),
                                                 "end": text.index(q) + len(q)}]}}
    assert "misspelling" in {p["check"] for p in ac.check_note(spec, note)}
