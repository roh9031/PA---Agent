"""The drafter (agent/drafting/): plan from the engine result, LLM sentences, code conclusions,
verification and redrafts. The LLM is a FakeProvider; the case is the verifier tests' C9 approval,
with an engine result and policy in the shapes agent/criteria produces and reads."""

from __future__ import annotations

import copy
import json

import pytest

from agent.drafting.drafter import SYSTEM, assemble, draft_letter, prompt
from agent.drafting.plan import make_plan
from agent.llm.client import FakeProvider, LLMClient, LLMError
from agent.verification.deterministic.verify import verify_letter
from tests.test_deterministic_verifier import DOCS, FACTS

ORDER = {"fact_id": "F12", "type": "order",
         "value": {"date": "2026-05-05", "cpt": "72148", "credential": "MD",
                   "specialty": "Orthopedics"},
         "source": {"kind": "resource", "resource_id": "ServiceRequest/mri", "path": "code"},
         "quote": "order CPT 72148 on 2026-05-05 by MD, Orthopedics"}
FACTS_ALL = [*FACTS, ORDER]

POLICY = {
    "gates": [{"id": "G2_orderer", "rule": {"id": "G2.credential", "evidence": "mri_order"},
               "on_fail": {"reason": "administrative_orderer_not_eligible"}}],
    "criteria": [
        {"id": "C1", "rule": {"id": "C1.all", "all": [
            {"id": "C1.duration", "evidence": "symptom_onset",
             "description": "Pain beyond 6 weeks."},
            {"id": "C1.c.response", "evidence": "medication_response",
             "description": "A documented response to the trial."},
            {"id": "C1.a.strict.discharge_summary", "evidence": "rehab_discharge_summary",
             "description": "A discharge summary."}]}},
        {"id": "C9", "rule": {"id": "C9.all", "all": [
            {"id": "C9.imaging.report", "evidence": "radiologic_spinal_stenosis",
             "description": "In an imaging report."},
            {"id": "C9.claudication", "evidence": "neurogenic_claudication",
             "description": "Neurogenic claudication."},
            {"id": "C9.support", "any": [
                {"id": "C9.standing_extension", "evidence": "pain_worse_standing_or_extension",
                 "description": "Pain worse with standing and extension."},
                {"id": "C9.gait_romberg", "evidence": "wide_based_gait_or_abnormal_romberg",
                 "description": "Wide-based gait or abnormal Romberg."}]}]}},
    ],
}


def engine(decision="APPROVED", c1="NOT_MET", c9="MET", gate="MET", c1_nodes=None):
    nodes = {
        "G2.credential": {"result": gate, "deciding_facts": ["F12"]},
        "C1.duration": {"result": "MET", "deciding_facts": ["F1"]},
        "C1.c.response": {"result": "MET", "deciding_facts": ["F3"]},
        "C1.a.strict.discharge_summary": {"result": "NOT_MET", "deciding_facts": []},
        "C1.all": {"result": c1, "facts": []},
        "C9.imaging.report": {"result": "MET", "deciding_facts": ["F10"]},
        "C9.claudication": {"result": "MET", "deciding_facts": ["F5"]},
        "C9.standing_extension": {"result": "MET", "deciding_facts": ["F6"]},
        "C9.gait_romberg": {"result": "NOT_MET", "deciding_facts": []},
        "C9.all": {"result": c9, "facts": ["F10", "F5", "F6"]},
    }
    nodes.update(c1_nodes or {})
    return {"decision": decision, "denial_reason": None, "gates": {"G2_orderer": gate},
            "criteria": {"C1": c1, "C9": c9}, "nodes": nodes}


GOOD = {"sentences": [
    {"text": "CT on 04/26/26 shows moderate-to-severe central canal stenosis at L3-L4 and L4-L5.",
     "facts": ["F10"]},
    {"text": "The patient walks half a block, then has to sit.", "facts": ["F5"]},
    {"text": "On exam, pain is worse with standing and lumbar extension.", "facts": ["F6"]},
]}


# a letter the drafter would write from GOOD on the C9 approval (passes verification)
LETTER_C9 = assemble(make_plan(engine(), POLICY, FACTS_ALL), GOOD["sentences"])


def client(*replies):
    return LLMClient("drafter", FakeProvider(list(replies)), "fake-model")


def run(*replies, eng=None, coverage=None, **kw):
    c = client(*replies)
    d = draft_letter(c, FACTS_ALL, eng or engine(), POLICY, DOCS, coverage=coverage, **kw)
    return d, c


# --- the plan -----------------------------------------------------------------------------------

def test_plan_for_an_approval_argues_the_met_leaves_only():
    plan = make_plan(engine(), POLICY, FACTS_ALL)
    assert list(plan.argued) == ["C9"]
    assert [p.node_id for p in plan.argued["C9"]] == ["C9.imaging.report", "C9.claudication",
                                                      "C9.standing_extension"]
    assert plan.order["fact_id"] == "F12"
    assert plan.allowed_fact_ids() == {"F5", "F6", "F10"}


def test_plan_for_needs_info_lists_documented_and_missing():
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.a.strict.discharge_summary": {"result": "INSUFFICIENT_EVIDENCE", "deciding_facts": []}})
    plan = make_plan(eng, POLICY, FACTS_ALL)
    assert [p.node_id for p in plan.documented["C1"]] == ["C1.duration", "C1.c.response"]
    assert [p.phrase for p in plan.missing] == ["a PT or chiropractic discharge summary"]


def test_plan_for_a_failed_gate():
    plan = make_plan(engine("DENIED", c9="MET", gate="NOT_MET"), POLICY, FACTS_ALL)
    assert plan.failed_gate.node_id == "G2.credential" and not plan.argued


def test_prompt_shows_quotes_marks_and_no_conclusions():
    facts = copy.deepcopy(FACTS_ALL)
    facts[4]["value"]["present"] = False  # F5 as a denial
    text = prompt(make_plan(engine(), POLICY, facts))
    assert '"Walks half a block, then has to sit"' in text and "F5 (2026-05-05" in text
    assert "[DENIED]" in text
    assert "criterion" not in text.lower()
    assert "Do not name the policy's criteria" in SYSTEM


# --- drafting -----------------------------------------------------------------------------------

def test_a_good_draft_passes_first_time():
    d, c = run(GOOD)
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]
    assert d.attempts == 1 and len(c.calls) == 1
    lines = d.letter.splitlines()
    assert lines[0] == "Request: MRI lumbar spine, without contrast (CPT 72148)."
    assert lines[1] == ("CT on 04/26/26 shows moderate-to-severe central canal stenosis at L3-L4 "
                        "and L4-L5 [F10].")
    assert lines[-1] == "These findings meet criterion 9 [F10][F5][F6]."


def test_a_bad_sentence_is_sent_back_and_fixed():
    bad = copy.deepcopy(GOOD)
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    d, c = run(bad, GOOD)
    assert d.verification.passed and d.attempts == 2
    second_prompt = c.provider.prompts[1][1]
    assert "sentence 2: 2 not in the cited quote" in second_prompt
    assert "The patient walks 2 blocks" in second_prompt  # its own draft comes back with it


def test_citing_outside_the_list_is_a_problem():
    bad = copy.deepcopy(GOOD)
    bad["sentences"][1]["facts"] = ["F2"]  # a real fact, but not one the plan offered
    d, c = run(bad, GOOD)
    assert d.attempts == 2 and d.verification.passed
    assert "it cites F2, which are not in the list" in c.provider.prompts[1][1]
    assert "left out" in c.provider.prompts[1][1]


def test_tags_in_the_text_are_removed_and_reported():
    bad = copy.deepcopy(GOOD)
    bad["sentences"][0]["text"] += " [F10]"
    d, c = run(bad, GOOD)
    assert "[F10] [F10]" not in d.letter and d.verification.passed
    assert "has [F#] tags in its text" in c.provider.prompts[1][1]


def test_gives_up_after_max_attempts_and_keeps_the_best():
    worse = copy.deepcopy(GOOD)  # two wrong sentences
    worse["sentences"][1]["text"] = "The patient walks 3 blocks, then has to sit."
    worse["sentences"][0]["text"] = "CT on 04/20/26 shows stenosis."
    bad = copy.deepcopy(GOOD)    # one wrong sentence
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    d, _ = run(worse, bad, worse, max_attempts=3)
    assert not d.verification.passed and d.attempts == 3
    assert "walks 2 blocks, then has to sit [F5]." in d.letter  # the attempt with fewest problems
    assert len(d.history) == 3


def test_llm_errors_are_recorded_and_retried():
    d, _ = run(LLMError("HTTP 500"), GOOD)
    assert d.verification.passed and d.history[0]["error"] == "HTTP 500"


def test_every_call_failing_still_returns_a_checked_letter():
    d, _ = run(LLMError("down"), LLMError("down"), max_attempts=2)
    assert d.letter.startswith("Request:") and len(d.history) == 2


def test_needs_info_letter_states_what_is_missing():
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.a.strict.discharge_summary": {"result": "INSUFFICIENT_EVIDENCE", "deciding_facts": []}})
    reply = {"sentences": [
        {"text": "Low back pain radiating to both legs began on 03/31/26.", "facts": ["F1"]},
        {"text": "Meloxicam for 2 weeks gave no relief.", "facts": ["F3"]}]}
    d, _ = run(reply, eng=eng)
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]
    assert d.letter.splitlines()[-1] == ("Criterion 1 cannot be confirmed: a PT or chiropractic "
                                         "discharge summary is not documented.")


def test_a_wrong_missing_line_from_upstream_is_flagged_not_redrafted():
    # the engine says the medication response is missing, but the extractor found one: the
    # conclusion is code-written, so a redraft cannot fix it; it is flagged for the nurse
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.c.response": {"result": "INSUFFICIENT_EVIDENCE", "deciding_facts": []}})
    coverage = [{"kind": "medication_response", "status": "found", "fact_ids": ["F3"]}]
    reply = {"sentences": [{"text": "Low back pain radiating to both legs began on 03/31/26.",
                            "facts": ["F1"]}]}
    d, c = run(reply, eng=eng, coverage=coverage)
    assert [p.check for p in d.verification.problems] == ["absences"]
    assert len(c.calls) == 1  # not sent back to the LLM


def test_a_conflict_is_not_written_as_not_documented():
    # mri-0008-style: the engine is INSUFFICIENT_EVIDENCE because values conflict, and coverage
    # found the evidence: the line must say "conflicting", cite the facts, and pass the
    # absences check
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.c.response": {"result": "INSUFFICIENT_EVIDENCE", "reason": "conflicting values",
                          "deciding_facts": ["F3"]}})
    coverage = [{"kind": "medication_response", "status": "found", "fact_ids": ["F3"]}]
    reply = {"sentences": [{"text": "Low back pain radiating to both legs began on 03/31/26.",
                            "facts": ["F1"]}]}
    d, _ = run(reply, eng=eng, coverage=coverage)
    assert d.letter.splitlines()[-1] == ("Criterion 1 cannot be confirmed: the chart gives "
                                         "conflicting values for the response to a medication "
                                         "trial [F3].")
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]


def test_two_sentences_in_one_item_are_split_and_reported():
    reply = {"sentences": [
        {"text": "CT on 04/26/26 shows moderate-to-severe central canal stenosis at L3-L4 and\n"
                 "L4-L5. The patient walks half a block, then has to sit.", "facts": ["F10", "F5"]},
        {"text": "On exam, pain is worse with standing and lumbar extension.", "facts": ["F6"]}]}
    d, _ = run(reply, GOOD)
    assert "item 1 held 2 sentences" in " ".join(d.history[0]["reply_problems"])
    assert d.verification.passed and d.attempts == 2


def test_denied_by_gate_letter_passes_verification():
    reply = {"sentences": [{"text": "The order is from an MD in orthopedics.", "facts": ["F12"]}]}
    eng = engine("DENIED", c9="MET", gate="NOT_MET")
    eng["denial_reason"] = "administrative_orderer_not_eligible"
    d, _ = run(reply, eng=eng)
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]


# --- second review ------------------------------------------------------------------------------

def test_a_part_an_alternative_already_satisfied_is_not_missing():
    # C9 is NEEDS_INFO on claudication; "worse standing" already satisfies the any(), so the
    # gait leaf beside it must not be listed as missing
    eng = engine("NEEDS_INFO", c1="NOT_MET", c9="INSUFFICIENT_EVIDENCE")
    eng["nodes"]["C9.claudication"] = {"result": "INSUFFICIENT_EVIDENCE", "deciding_facts": []}
    eng["nodes"]["C9.gait_romberg"] = {"result": "INSUFFICIENT_EVIDENCE", "deciding_facts": []}
    plan = make_plan(eng, POLICY, FACTS_ALL)
    assert [p.node_id for p in plan.missing] == ["C9.claudication"]


def test_a_failed_gate_names_the_part_that_failed():
    policy = {**POLICY, "gates": [{"id": "G2_orderer", "rule": {"id": "G2.all", "all": [
        {"id": "G2.credential", "evidence": "mri_order"},
        {"id": "G2.managing", "evidence": "managing_clinician"}]}}]}
    eng = engine("DENIED", gate="NOT_MET")
    eng["nodes"]["G2.credential"]["result"] = "MET"
    eng["nodes"]["G2.managing"] = {"result": "NOT_MET", "deciding_facts": []}
    assert make_plan(eng, policy, FACTS_ALL).failed_gate.node_id == "G2.managing"


def test_a_missing_detail_of_a_found_item_passes_the_absences_check():
    # the PT course is found, its visit count is not: the code line must not read as "PT is not
    # documented" against coverage that found it
    policy = {**POLICY, "criteria": [{"id": "C1", "rule": {"id": "C1.all", "all": [
        {"id": "C1.duration", "evidence": "symptom_onset"},
        {"id": "C1.a.visits", "evidence": "rehab_visit_count"}]}}, POLICY["criteria"][1]]}
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.a.visits": {"result": "INSUFFICIENT_EVIDENCE", "reason": "no qualifying fact",
                        "deciding_facts": []}})
    coverage = [{"kind": "rehab_course", "status": "found", "fact_ids": ["F9"]},
                {"kind": "evaluation", "status": "found", "fact_ids": ["F12"]}]
    reply = {"sentences": [{"text": "Low back pain radiating to both legs began on 03/31/26.",
                            "facts": ["F1"]}]}
    c = client(reply)
    d = draft_letter(c, FACTS_ALL, eng, policy, DOCS, coverage=coverage)
    assert "the number of visits in the therapy course is not documented" in d.letter
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]


def test_a_conflict_with_no_facts_still_passes():
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.duration": {"result": "INSUFFICIENT_EVIDENCE", "reason": "conflicting values",
                        "deciding_facts": []}})
    reply = {"sentences": [{"text": "Meloxicam for 2 weeks gave no relief.", "facts": ["F3"]}]}
    d, _ = run(reply, eng=eng)
    assert ("Criterion 1 cannot be confirmed because of conflicting documentation of the date "
            "the symptoms began.") in d.letter
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]


def test_note_facts_are_offered_before_resource_facts():
    eng = engine()
    eng["nodes"]["C9.imaging.report"]["deciding_facts"] = ["F10", "F1"]  # resource, then note
    plan = make_plan(eng, POLICY, FACTS_ALL)
    picked = plan.argued["C9"][0].facts
    assert [f["source"]["kind"] for f in picked] == ["note", "resource"]


# --- PR #30 / #31 review: gates with missing evidence, incomplete coverage ----------------------

def test_a_gate_with_missing_evidence_gives_a_passing_needs_info_letter():
    eng = engine("NEEDS_INFO", c9="MET", gate="INSUFFICIENT_EVIDENCE")
    eng["nodes"]["G2.credential"] = {"result": "INSUFFICIENT_EVIDENCE", "deciding_facts": []}
    d, _ = run(GOOD, eng=eng)
    assert d.letter.splitlines()[-1] == ("The policy's requirement on the ordering clinician's "
                                         "credential cannot be confirmed: it is not documented.")
    assert "meet criterion" not in d.letter
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]


def test_incomplete_coverage_is_never_written_as_not_documented():
    eng = engine("NEEDS_INFO", c1="INSUFFICIENT_EVIDENCE", c9="NOT_MET", c1_nodes={
        "C1.a.strict.discharge_summary": {"result": "INSUFFICIENT_EVIDENCE",
                                          "reason": "no qualifying fact", "deciding_facts": []}})
    coverage = [{"kind": "rehab_discharge_summary", "status": "incomplete", "fact_ids": []}]
    reply = {"sentences": [{"text": "Low back pain radiating to both legs began on 03/31/26.",
                            "facts": ["F1"]}]}
    d, _ = run(reply, eng=eng, coverage=coverage)
    assert ("Criterion 1 cannot be confirmed because some notes that could document a PT or "
            "chiropractic discharge summary were not read.") in d.letter
    assert d.verification.passed, [p.as_dict() for p in d.verification.problems]
    # the verifier itself refuses a "not documented" claim over incomplete coverage
    letter = d.letter.replace("because some notes that could document a PT or chiropractic "
                              "discharge summary were not read",
                              ": a PT or chiropractic discharge summary is not documented")
    r = verify_letter(letter, FACTS_ALL, DOCS, coverage=coverage)
    assert "absences" in {p.check for p in r.problems}


def test_a_changed_note_fails_through_the_drafter():
    import hashlib
    index = [{"doc_id": k, "text_sha256": hashlib.sha256(v.encode()).hexdigest()}
             for k, v in DOCS.items()]
    good = draft_letter(client(GOOD), FACTS_ALL, engine(), POLICY, DOCS, document_index=index)
    assert good.verification.passed
    changed = {**DOCS, "DocumentReference/ortho": DOCS["DocumentReference/ortho"] + " x"}
    bad = draft_letter(client(GOOD, GOOD, GOOD), FACTS_ALL, engine(), POLICY, changed,
                       document_index=index)
    assert "spans" in {p.check for p in bad.verification.problems}


# --- PR #31 review ------------------------------------------------------------------------------

@pytest.mark.parametrize("item", [
    {"text": "Bladder or bowel dysfunction is not documented.", "facts": []},
    {"text": "Bladder or bowel dysfunction is not documented.", "facts": ["F99"]},
    {"text": "The patient has severe stenosis.", "facts": []},
    {"text": "No fracture is documented.", "facts": ["F10"]},
    {"text": "A PT discharge summary was not found in the chart.", "facts": ["F5"]},
])
def test_model_sentences_without_a_listed_fact_or_only_an_absence_are_left_out(item):
    reply = json.loads(json.dumps(GOOD))
    reply["sentences"].append(item)
    d, _ = run(reply, GOOD)
    assert item["text"].rstrip(".") not in d.letter
    assert d.verification.passed and d.ready


@pytest.mark.parametrize("coverage, ok", [
    ([{"kind": "rehab_course", "status": "not_found", "fact_ids": []}], True),
    ([{"kind": "rehab_course", "status": "found", "fact_ids": ["F9"]}], False),
    ([{"kind": "rehab_course", "status": "incomplete", "fact_ids": []}], False),
    ([], False),
])
def test_an_absence_passes_only_on_not_found(coverage, ok):
    letter = LETTER_C9 + "Physical therapy is not documented.\n"
    r = verify_letter(letter, FACTS_ALL, DOCS, coverage=coverage)
    assert r.passed is ok, [p.as_dict() for p in r.problems]


def test_an_unmappable_absence_passes_only_on_a_code_line():
    letter = LETTER_C9 + "The widget count is not documented.\n"
    n = len(letter.splitlines())
    assert verify_letter(letter, FACTS_ALL, DOCS, coverage=[], code_lines={1, n}).passed
    assert not verify_letter(letter, FACTS_ALL, DOCS, coverage=[], code_lines={1}).passed


def test_a_line_without_tags_has_no_space_before_its_period():
    from agent.drafting.drafter import render
    assert render({"text": "Plain sentence.", "facts": []}) == "Plain sentence."
    assert render({"text": "Tagged.", "facts": ["F1"]}) == "Tagged [F1]."


def test_every_call_failing_is_not_ready():
    d, _ = run(LLMError("a"), LLMError("b"), LLMError("c"))
    assert d.narrative_missing and not d.ready
    good, _ = run(GOOD)
    assert good.ready and not good.narrative_missing


def test_a_failing_best_draft_is_not_ready():
    bad = json.loads(json.dumps(GOOD))
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    d, _ = run(bad, bad, bad)
    assert not d.verification.passed and not d.ready


def test_denied_by_gate():
    reply = {"sentences": [{"text": "The order is from an MD in orthopedics.", "facts": ["F12"]}]}
    d, _ = run(reply, eng=engine("DENIED", c9="MET", gate="NOT_MET"))
    assert d.letter.splitlines()[-1] == ("Recommendation: refer to a physician reviewer; the "
                                         "ordering clinician's credential does not meet the "
                                         "policy's requirement [F12].")


def test_assembled_letter_round_trips_through_the_verifier():
    plan = make_plan(engine(), POLICY, FACTS_ALL)
    letter = assemble(plan, GOOD["sentences"])
    assert verify_letter(letter, FACTS_ALL, DOCS).passed


# --- third review --------------------------------------------------------------------------------

@pytest.mark.parametrize("text, want", [
    ("a score of 7/10", set()), ("pain increased to 7/10", set()), ("down by 3/5", set()),
    ("seen on 7/10", {(7, 10)}), ("worse since 3/5", {(3, 5)}), ("note dated 7/10", {(7, 10)}),
])
def test_only_date_words_turn_a_score_into_a_date(text, want):
    from agent.verification.deterministic import values
    assert values.month_days(text) == want


def test_a_malformed_fact_does_not_crash_the_drafter():
    facts = [*copy.deepcopy(FACTS_ALL), {"type": "x", "quote": None}, {"fact_id": "F99"}]
    c = LLMClient("drafter", FakeProvider([GOOD, GOOD, GOOD]), "fake")
    d = draft_letter(c, facts, engine(), POLICY, DOCS)
    assert d.letter and not d.ready  # the verifier reports the bad facts
    assert "facts" in {p.check for p in d.verification.problems}


@pytest.mark.parametrize("claim", [
    "These findings meet C9 and C1.", "C1 (conservative care) is met.",
    "The request qualifies under policy item C1."])
def test_a_model_sentence_saying_an_unmet_criterion_is_met_is_never_ready(claim):
    # PR #30 review: C1 is NOT_MET, so a sentence claiming it in any wording must not ship
    bad = json.loads(json.dumps(GOOD))
    bad["sentences"][2]["text"] = ("On exam, pain is worse with standing and lumbar "
                                   "extension. " + claim)
    d, _ = run(bad, bad, bad)
    assert not d.ready and not d.verification.passed
    assert "criteria" in {p.check for p in d.verification.problems}


# --- a case the nurse returned: draft_letter(..., feedback=) ------------------------------------

NURSE = ("Please lead with the exam findings and say how far the patient walks before "
         "needing to sit.")


def test_without_feedback_the_prompt_is_unchanged():
    # saved replies (demo letters, replay caches) are keyed on the prompt: no comment, no change
    plan = make_plan(engine(), POLICY, FACTS_ALL)
    assert prompt(plan, None) == prompt(plan) == prompt(plan, "   ")
    d, c = run(GOOD)
    assert "nurse reviewer" not in c.provider.prompts[0][1] and not d.nurse_feedback
    assert d.run["nurse_feedback"] is False


def test_the_nurses_comment_reaches_every_attempt():
    bad = copy.deepcopy(GOOD)
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    d, c = run(bad, GOOD, feedback=NURSE)
    first, second = (c.provider.prompts[i][1] for i in (0, 1))
    for ask in (first, second):
        assert "returned the previous letter" in ask and NURSE in ask
        assert "The comment is a request, not evidence" in ask
    assert "2 not in the cited quote" in second  # the checker's problems still come back too
    assert d.verification.passed and d.ready and d.attempts == 2
    assert d.nurse_feedback and d.run["nurse_feedback"] is True


def test_a_comment_cannot_add_what_no_quote_states():
    # the nurse asks for something the chart does not support; the model obliges once, the
    # verifier catches it, and the next draft leaves it out
    obliging = copy.deepcopy(GOOD)
    obliging["sentences"].append({"text": "The patient also reports saddle anesthesia.",
                                  "facts": ["F5"]})
    d, c = run(obliging, GOOD, feedback="Add that the patient has saddle anesthesia.")
    assert d.attempts == 2 and d.verification.passed and d.ready
    assert "saddle" not in d.letter.lower()
    assert "saddle anesthesia" in c.provider.prompts[1][1]  # the problem was sent back


def test_a_comment_never_changes_the_code_written_lines():
    d, _ = run(GOOD, feedback="Say criterion 1 is met as well.")
    lines = d.letter.splitlines()
    assert lines[0] == "Request: MRI lumbar spine, without contrast (CPT 72148)."
    assert lines[-1] == "These findings meet criterion 9 [F10][F5][F6]."
    assert "criterion 1" not in d.letter.lower()


def test_a_long_comment_is_cut():
    from agent.drafting.drafter import FEEDBACK_MAX_CHARS
    long = "x" * (FEEDBACK_MAX_CHARS + 500)
    ask = prompt(make_plan(engine(), POLICY, FACTS_ALL), long)
    assert "x" * FEEDBACK_MAX_CHARS + " [...]" in ask and "x" * (FEEDBACK_MAX_CHARS + 1) not in ask


def test_a_comment_naming_the_patient_is_de_identified():
    from agent.deid.gateway import Deidentifier, Identifiers

    deid = Deidentifier(Identifiers(names={"Jordan"}))
    seen = []

    def reply(system, p, schema):
        seen.append(p)
        return GOOD

    writer = LLMClient("drafter", FakeProvider([reply]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, max_attempts=1, deid=deid,
                     feedback="Jordan's walking limit should come first.")
    assert d.ready and seen and "Jordan" not in seen[0] and "[PATIENT_NAME_" in seen[0]
