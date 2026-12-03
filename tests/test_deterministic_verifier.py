"""The deterministic letter verifier (agent/verification/deterministic/verify.py).

A small hand-made case in the extractor's fact format (a C9 approval like mri-6005): two notes, note
facts located in them, two resource facts, a letter that passes, then one planted error per check.
"""

from __future__ import annotations

import copy
from datetime import date

import pytest

from agent.verification.deterministic import values
from agent.verification.deterministic.letter import split_sentences, tags_in
from agent.verification.deterministic.verify import (
    CHECKS,
    criteria_from_engine,
    verify_letter,
)

PCP = ("PCP visit 04/22/26. 64M with low back pain radiating to both legs since 03/31/26. "
       "Pain 6/10. Start meloxicam 15 mg daily. Denies bladder or bowel changes. "
       "Mother had lumbar stenosis.\n")
ORTHO = ("Ortho consult 05/05/26, A. Patel, MD. Meloxicam x2 wks, no relief. Pain 7/10. Walks half "
         "a block, then has to sit; relieved by leaning forward. Exam: pain worse with "
         "standing and "
         "lumbar extension. Plan: PT referral. MRI L-spine ordered.\n")
DOCS = {"DocumentReference/pcp": PCP, "DocumentReference/ortho": ORTHO}


def note_fact(fid, ftype, doc_id, quote, **value):
    start = DOCS[doc_id].index(quote)
    date_of_note = "2026-04-22" if doc_id.endswith("pcp") else "2026-05-05"
    return {"fact_id": fid, "type": ftype,
            "value": {"present": True, "subject": "patient", "temporality": "current",
                      "date_of_note": date_of_note, **value},
            "source": {"kind": "note", "doc_id": doc_id, "char_start": start,
                       "char_end": start + len(quote)},
            "quote": quote}


def resource_fact(fid, ftype, rid, quote, **value):
    return {"fact_id": fid, "type": ftype, "value": value,
            "source": {"kind": "resource", "resource_id": rid, "path": "conclusion"},
            "quote": quote}


FACTS = [
    note_fact("F1", "symptom_onset", "DocumentReference/pcp",
              "low back pain radiating to both legs since 03/31/26"),
    note_fact("F2", "medication_trial", "DocumentReference/pcp", "Start meloxicam 15 mg daily",
              drug="meloxicam"),
    note_fact("F3", "medication_response", "DocumentReference/ortho", "Meloxicam x2 wks, no relief",
              drug="meloxicam", response="no_relief"),
    note_fact("F4", "pain_score", "DocumentReference/ortho", "Pain 7/10", number=7),
    note_fact("F5", "red_flag", "DocumentReference/ortho", "Walks half a block, then has to sit"),
    note_fact("F6", "red_flag", "DocumentReference/ortho",
              "pain worse with standing and lumbar extension"),
    note_fact("F7", "red_flag", "DocumentReference/pcp", "Denies bladder or bowel changes",
              present=False),
    note_fact("F8", "history", "DocumentReference/pcp", "Mother had lumbar stenosis",
              subject="family"),
    note_fact("F9", "rehab_course", "DocumentReference/ortho", "Plan: PT referral",
              temporality="planned"),
    resource_fact("F10", "imaging", "DiagnosticReport/ct",
                  "CT lumbar spine on 2026-04-26: Moderate-to-severe central canal stenosis at "
                  "L3-L4 and L4-L5.", date="2026-04-26"),
    resource_fact("F11", "pain_score", "Observation/pain1", "pain score 6 /10 on 2026-04-22",
                  date="2026-04-22", number=6),
]

LETTER = (
    "Request: MRI lumbar spine without contrast (CPT 72148).\n"
    "Low back pain radiating to both legs began on 03/31/26 [F1].\n"
    "CT on 04/26/26 shows moderate-to-severe central canal stenosis at L3-L4 and L4-L5 "
    "[F10].\n"
    "The patient walks half a block, then has to sit [F5], and pain is worse with "
    "standing and lumbar extension on exam [F6].\n"
    "Meloxicam 15 mg was started [F2] and gave no relief [F3]; pain was 6/10 on 04/22/26 "
    "[F11] and is 7/10 now [F4].\n"
    "The patient denies bladder or bowel changes [F7].\n"
    "These findings meet criterion 9 [F10][F5][F6].\n"
    "Criterion 1 is not met [F1].\n"
)

CRITERIA = {f"C{n}": {"result": "NOT_MET", "facts": []} for n in range(1, 11)}
CRITERIA["C9"] = {"result": "MET", "facts": ["F5", "F6", "F10"]}


def run(letter=LETTER, facts=FACTS, docs=DOCS, criteria=CRITERIA, decision="APPROVED"):
    return verify_letter(letter, facts, docs, criteria=criteria, decision=decision)


def only(result, check):
    """The result failed exactly this check (one planted error, one finding)."""
    assert not result.passed
    assert {p.check for p in result.problems} == {check}, [p.as_dict() for p in result.problems]
    return result.failed(check)


# --- a correct letter passes --------------------------------------------------------------------

def test_a_correct_letter_passes():
    r = run()
    assert r.passed, [p.as_dict() for p in r.problems]
    packet = r.to_packet()
    assert packet["passed"] is True
    assert [c["name"] for c in packet["checks"]] == list(CHECKS)
    assert all(c["passed"] for c in packet["checks"])


def test_documents_can_be_the_packet_list():
    docs = [{"doc_id": k, "title": "", "text": v} for k, v in DOCS.items()]
    assert run(docs=docs).passed


def test_resource_facts_are_not_span_checked_but_noted():
    r = run()
    assert any("[F10] is a resource fact" in n for n in r.notes)


# --- one planted error per check ----------------------------------------------------------------

def test_unknown_tag():
    bad = only(run(LETTER.replace("[F3]", "[F99]")), "tags")
    assert "[F99]" in bad[0].message


def test_uncited_claim():
    bad = only(run(LETTER + "The patient has severe stenosis.\n"), "cited")
    assert bad[0].sentence == "The patient has severe stenosis."


def test_quote_not_in_the_note():
    facts = copy.deepcopy(FACTS)
    facts[2]["quote"] = "Meloxicam x2 wks, partial relief"
    letter = LETTER.replace("gave no relief [F3]", "gave partial relief [F3]")
    bad = only(run(letter, facts), "spans")
    assert "[F3]" in bad[0].message


def test_cited_note_missing_from_documents():
    docs = {"DocumentReference/pcp": PCP}
    bad = only(run(docs=docs), "spans")
    assert {p.message.split("]")[0] + "]" for p in bad} == {"[F3]", "[F4]", "[F5]", "[F6]"}


def test_number_not_in_the_quote():
    bad = only(run(LETTER.replace("is 7/10 now [F4]", "is 8/10 now [F4]")), "numbers")
    assert bad[0].message.startswith("8 ")


def test_number_from_the_model_value_is_not_support():
    # F4's value says 9, but its quote says 7/10: the value is model output, the quote is the chart
    facts = copy.deepcopy(FACTS)
    facts[3]["value"]["number"] = 9
    only(run(LETTER.replace("is 7/10 now [F4]", "is 9/10 now [F4]"), facts), "numbers")


def test_date_not_in_the_cited_fact():
    bad = only(run(LETTER.replace("began on 03/31/26", "began on 03/21/26")), "dates")
    assert "2026-03-21" in bad[0].message


def test_date_without_a_year_matches_a_cited_date():
    # mri-0001's real draft: "visits documented on 01/05" citing a record dated 2026-01-05
    assert run(LETTER.replace("CT on 04/26/26 shows", "CT on 04/26 shows")).passed
    bad = only(run(LETTER.replace("CT on 04/26/26 shows", "CT on 04/20 shows")), "dates")
    assert "04/20" in bad[0].message


def test_a_date_that_looks_like_a_score_is_still_a_date():
    assert values.month_days("MRI ordered 12/10") == {(12, 10)}   # 12/10 cannot be a score
    assert values.month_days("pain 7/10") == set()                 # a score
    assert values.month_days("seen on 7/10") == {(7, 10)}           # a date word first


def test_scores_are_not_dates():
    assert values.month_days("pain 7/10, weakness 3/5, seen 01/05 and 1/12") == {(1, 5), (1, 12)}
    assert values.numbers("seen 01/05, pain 7/10") == {7.0}


def test_resource_fact_date_counts_as_support():
    letter = LETTER.replace("CT on 04/26/26 shows", "On April 26, 2026, CT shows")
    assert run(letter).passed


def test_drug_not_in_the_cited_fact():
    bad = only(run(LETTER.replace("Meloxicam 15 mg was started [F2]",
                                  "Ibuprofen 15 mg was started [F2]")), "drugs")
    assert "ibuprofen" in bad[0].message


def test_key_finding_not_in_the_cited_quote():
    # the claim that decides mri-0003-style cases: a discharge summary the quote never mentions
    bad = only(run(LETTER + "A PT discharge summary was received [F3].\n"), "terms")
    assert "discharge summary" in bad[0].message


def test_key_finding_in_the_cited_quote_passes():
    assert run(LETTER + "Moderate-to-severe stenosis is reported on CT [F10].\n").passed


def test_absence_of_a_key_finding_needs_no_quote():
    assert run(LETTER + "No fracture is documented.\n").passed


def test_dosing_shorthand_matches_words():
    facts = [*FACTS, note_fact("F12", "medication_trial", "DocumentReference/pcp",
                               "Start meloxicam 15 mg daily")]
    facts[-1]["quote"] = "Start meloxicam 15 mg daily"
    assert values.numbers("gabapentin 300 mg TID") == values.numbers("gabapentin 300 mg three "
                                                                     "times daily")
    assert run(LETTER, facts).passed


def test_denied_finding_stated_as_present():
    bad = only(run(LETTER.replace("The patient denies bladder or bowel changes [F7].",
                                  "The patient has bladder or bowel changes [F7].")), "polarity")
    assert "denied" in bad[0].message


def test_family_history_stated_as_the_patients():
    bad = only(run(LETTER + "The patient has lumbar stenosis [F8].\n"), "polarity")
    assert "family" in bad[0].message


def test_family_history_said_as_family_passes():
    assert run(LETTER + "Family history includes lumbar stenosis in the mother [F8].\n").passed


def test_plan_stated_as_done():
    bad = only(run(LETTER + "The patient completed physical therapy [F9].\n"), "polarity")
    assert "plan" in bad[0].message


def test_plan_said_as_a_plan_passes():
    assert run(LETTER + "Physical therapy has been referred [F9].\n").passed


# --- criteria -----------------------------------------------------------------------------------

def test_met_criterion_not_argued():
    letter = LETTER.replace("These findings meet criterion 9 [F10][F5][F6].\n", "")
    bad = only(run(letter), "criteria")
    assert "C9 is met but the letter does not argue it" in bad[0].message


def test_met_criterion_argued_without_its_deciding_facts():
    bad = only(run(LETTER.replace("criterion 9 [F10][F5][F6]", "criterion 9 [F2]")), "criteria")
    assert "without citing any fact that decided it" in bad[0].message


def test_argues_a_criterion_the_engine_did_not_meet():
    bad = only(run(LETTER + "Criterion 1 is also met [F3].\n"), "criteria")
    assert "argues C1" in bad[0].message


def test_says_a_met_criterion_is_not_met():
    letter = LETTER.replace("These findings meet criterion 9", "Criterion 9 is not met")
    problems = run(letter).failed("criteria")
    assert any("says C9 is not met" in p.message for p in problems)


def test_reasons_with_not_are_still_an_argument():
    letter = LETTER.replace("These findings meet criterion 9 [F10][F5][F6].",
                            "Pain is not improving, so criterion 9 applies [F10][F5][F6].")
    assert run(letter).passed


def test_decision_and_criteria_disagree():
    bad = only(run(decision="NEEDS_INFO"), "criteria")
    assert "NEEDS_INFO" in bad[0].message


def test_needs_info_letter_passes():
    criteria = {f"C{n}": {"result": "NOT_MET", "facts": []} for n in range(1, 11)}
    criteria["C1"] = {"result": "INSUFFICIENT_EVIDENCE", "facts": ["F1"]}
    letter = ("Request: MRI lumbar spine without contrast (CPT 72148).\n"
              "Low back pain radiating to both legs began on 03/31/26 [F1].\n"
              "Criterion 1 cannot be confirmed: a PT discharge summary is not documented.\n")
    r = run(letter, criteria=criteria, decision="NEEDS_INFO")
    assert r.passed, [p.as_dict() for p in r.problems]


def test_a_referral_cited_for_a_missing_summary_is_caught():
    # an absence needs no citation, but citing a plan in it still reads the plan as done
    letter = ("Criterion 1 cannot be confirmed: a PT discharge summary is not documented [F9].\n")
    criteria = {"C1": {"result": "INSUFFICIENT_EVIDENCE", "facts": []}}
    only(run(letter, criteria=criteria, decision="NEEDS_INFO"), "polarity")


def test_absence_contradicting_coverage():
    criteria = {"C1": {"result": "INSUFFICIENT_EVIDENCE", "facts": []}}
    coverage = [{"kind": "medication_response", "status": "found", "fact_ids": ["F3"]},
                {"kind": "rehab_discharge_summary", "status": "not_found", "fact_ids": []}]
    ok = "Criterion 1 cannot be confirmed: a PT discharge summary is not documented.\n"
    assert run(ok, criteria=criteria, decision="NEEDS_INFO").passed
    assert verify_letter(ok, FACTS, DOCS, criteria=criteria, decision="NEEDS_INFO",
                         coverage=coverage).passed
    bad = "Criterion 1 cannot be confirmed: the response to a medication trial is not documented.\n"
    r = verify_letter(bad, FACTS, DOCS, criteria=criteria, decision="NEEDS_INFO",
                      coverage=coverage)
    assert [p.check for p in r.problems] == ["absences"]
    assert "(F3)" in r.problems[0].message


# --- found in the cross-branch review -------------------------------------------------------------

def test_a_failed_gate_outranks_met_criteria():
    # orderer gate failed: C9 is still MET in the engine's result, the decision is DENIED, and the
    # letter need not argue C9 (ADR 0005)
    letter = ("Request: MRI lumbar spine without contrast (CPT 72148).\n"
              "CT on 04/26/26 shows moderate-to-severe central canal stenosis at L3-L4 and L4-L5 "
              "[F10].\n")
    r = run(letter, decision="DENIED")
    assert r.passed is False  # without the reason, DENIED + met C9 is inconsistent
    r = verify_letter(letter, FACTS, DOCS, criteria=CRITERIA, decision="DENIED",
                      denial_reason="administrative_orderer_not_eligible")
    assert r.passed, [p.as_dict() for p in r.problems]
    r = verify_letter(letter + "Criterion 1 is met [F1].\n", FACTS, DOCS, criteria=CRITERIA,
                      decision="DENIED", denial_reason="administrative_orderer_not_eligible")
    assert {p.check for p in r.problems} == {"criteria"}  # still no arguing an unmet criterion


def test_an_absence_clause_does_not_hide_a_claim():
    bad = only(run(LETTER + "She has cauda equina syndrome; a discharge summary is not "
                            "documented.\n"), "cited")
    assert "cauda equina" in bad[0].sentence
    bad = only(run(LETTER + "Saddle anesthesia is present; no imaging is documented [F4].\n"),
               "terms")
    assert "saddle anesthesia" in bad[0].message


def test_each_criterion_is_judged_by_its_own_clause():
    criteria = {**CRITERIA, "C2": {"result": "NOT_MET", "facts": []}}
    r = run(LETTER.replace("These findings meet criterion 9 [F10][F5][F6].",
                           "These findings meet criterion 9 [F10][F5][F6], and criterion 2 is not "
                           "met."), criteria=criteria)
    assert r.passed, [p.as_dict() for p in r.problems]
    r = run(LETTER + "Criterion 2 is met while criterion 9 is not met [F10].\n", criteria=criteria)
    messages = " ".join(p.message for p in r.failed("criteria"))
    assert "argues C2" in messages and "says C9 is not met" in messages


def test_a_list_with_an_oxford_comma_names_every_criterion():
    r = run(LETTER + "Criteria 2, 3, and 1 are met [F1].\n")
    assert "argues C1" in " ".join(p.message for p in r.failed("criteria"))


def test_a_denial_needs_its_negation_in_its_own_clause():
    bad = only(run(LETTER + "The patient has bladder or bowel changes and got no relief "
                            "[F7][F3].\n"), "polarity")
    assert "[F7]" in bad[0].message
    assert run(LETTER + "Meloxicam gave no relief, and bladder or bowel changes are denied "
                        "[F3][F7].\n").passed


def test_a_list_negation_carries_over_and():
    assert run(LETTER + "The patient denies numbness and bladder or bowel changes [F7].\n").passed
    bad = only(run(LETTER + "The patient denies numbness and has bladder or bowel changes "
                            "[F7].\n"), "polarity")
    assert "[F7]" in bad[0].message


def test_criteria_in_separate_clauses():
    from agent.verification.deterministic.verify import _criteria_mentioned
    one = split_sentences("Criterion 1 is not met, but these findings meet criterion 9 [F10].")[0]
    assert _criteria_mentioned(one) == {"C1": True, "C9": False}
    two = split_sentences("Criterion 9 is met and criterion 1 is not met.")[0]
    assert _criteria_mentioned(two) == {"C9": False, "C1": True}
    both = split_sentences("Criteria 1 and 2 are not met.")[0]
    assert _criteria_mentioned(both) == {"C1": True, "C2": True}
    assert run(LETTER.replace("These findings meet criterion 9 [F10][F5][F6].",
                              "Criterion 1 is not met, but these findings meet criterion 9 "
                              "[F10][F5][F6].")).passed


def test_an_absence_with_values_is_a_claim():
    bad = only(run(LETTER + "No relief was documented on 01/02/26 with gabapentin 300 mg.\n"),
               "cited")
    assert "gabapentin" in bad[0].sentence


# --- PR #30 review ------------------------------------------------------------------------------

def test_a_gate_with_missing_evidence_outranks_met_criteria():
    letter = ("Request: MRI lumbar spine without contrast (CPT 72148).\n"
              "Pain is 7/10 [F4].\n")
    assert not run(letter, decision="NEEDS_INFO").passed
    r = verify_letter(letter, FACTS, DOCS, criteria=CRITERIA, decision="NEEDS_INFO",
                      gates={"G1_age": "MET", "G2_orderer": "INSUFFICIENT_EVIDENCE"})
    assert r.passed, [p.as_dict() for p in r.problems]


def test_a_claim_in_an_absence_clause_needs_a_citation():
    only(run(LETTER + "The patient reports saddle anesthesia which is not documented on exam.\n"),
         "cited")
    assert run(LETTER + "No fracture is documented.\n").passed


def test_prefixed_lines_and_headings_are_checked():
    # without code_lines, a prefix does not hide a finding or a value
    only(run(LETTER + "Patient: has cauda equina syndrome.\n"), "cited")
    only(run(LETTER + "Patient: fever of 39 C:\n"), "cited")
    # with code_lines, only the lines the drafter wrote are fixed lines
    letter = LETTER + "Patient: has cauda equina syndrome.\n"
    r = verify_letter(letter, FACTS, DOCS, code_lines={1})
    assert {p.check for p in r.problems} == {"cited"}
    assert verify_letter(LETTER, FACTS, DOCS, code_lines={1, 7, 8}).passed


def test_a_dosed_drug_missing_from_the_list_is_still_checked():
    bad = only(run(LETTER.replace("Meloxicam 15 mg was started [F2]",
                                  "Zebrafenac 15 mg was started [F2]")), "drugs")
    assert "zebrafenac" in bad[0].message
    only(run(LETTER.replace("Meloxicam 15 mg", "Hydromorphone 15 mg")), "drugs")


def test_a_bare_criterion_code_counts_where_a_criterion_is_meant():
    only(run(LETTER + "The patient also meets C1 [F3].\n"), "criteria")
    only(run(LETTER + "C1 is met [F3].\n"), "criteria")
    assert run(LETTER + "Prior imaging noted C5-C6 disc changes [F10].\n").failed("criteria") == []


def test_malformed_input_is_reported_not_raised():
    for breaking in (lambda f: f[0].pop("fact_id"),
                     lambda f: f[1]["source"].pop("char_start"),
                     lambda f: f[2].update(quote=None),
                     lambda f: f[3].update(source="nope"),
                     lambda f: f.append(dict(f[0]))):  # a duplicate fact_id
        facts = copy.deepcopy(FACTS)
        breaking(facts)
        r = verify_letter(LETTER, facts, DOCS, criteria=CRITERIA, decision="APPROVED")
        assert not r.passed and "facts" in {p.check for p in r.problems}
    r = verify_letter(LETTER, FACTS, [{"doc_id": None}, "junk", {"doc_id": "x", "text": None}])
    assert not r.passed  # no crash; the spans fail


def test_a_note_whose_text_changed_fails_its_fingerprint():
    import hashlib
    index = [{"doc_id": k, "text_sha256": hashlib.sha256(v.encode()).hexdigest()}
             for k, v in DOCS.items()]
    assert verify_letter(LETTER, FACTS, DOCS, document_index=index).passed
    changed = {**DOCS, "DocumentReference/ortho": DOCS["DocumentReference/ortho"] + " addendum"}
    r = verify_letter(LETTER, FACTS, changed, document_index=index)
    assert {p.check for p in r.problems} == {"spans"}
    assert "text_sha256 differs" in r.problems[0].message


def test_real_extractor_fingerprints_match_the_committed_notes():
    import glob
    import hashlib
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    fx = json.loads((root / "tests/fixtures/extraction/mri-0003.json").read_text(encoding="utf-8"))
    index = {d["doc_id"]: d["text_sha256"] for d in fx.get("documents", [])}
    checked = 0
    for ev in glob.glob(str(root / "data/notes/mri-0003/note-*.evidence.json")):
        m = json.loads(Path(ev).read_text(encoding="utf-8"))
        doc = "DocumentReference/" + m["slot"]["docref"].rsplit(":", 1)[-1]
        text = Path(ev.replace(".evidence.json", ".txt")).read_text(encoding="utf-8")
        if doc in index:
            assert hashlib.sha256(text.encode("utf-8")).hexdigest() == index[doc], doc
            checked += 1
    assert checked >= 3


# --- PR #30 review: variations of each point, so close relatives cannot slip through ------------

@pytest.mark.parametrize("sentence", [
    "The patient reports saddle anesthesia which is not documented on exam.",
    "There is cauda equina syndrome, which is not documented on imaging.",
    "Saddle anesthesia is present but not documented on exam.",
    "Fever is positive though not documented in vitals.",
    "Cauda equina syndrome was diagnosed; imaging is not documented.",
])
def test_variant_claims_worded_as_absences(sentence):
    only(run(LETTER + sentence + "\n"), "cited")


@pytest.mark.parametrize("sentence", [
    "No fracture is documented.", "A PT discharge summary is not documented.",
    "Criterion 1 cannot be confirmed: a PT discharge summary is not documented.",
    ("The policy's requirement on the ordering clinician's credential cannot be confirmed: it is "
     "not documented."),
])
def test_variant_real_absences_still_pass(sentence):
    assert run(LETTER + sentence + "\n").passed


@pytest.mark.parametrize("phrase", [
    "Zebrafenac 15 mg", "Zebrafenac 15mg", "Zebrafenac (15 mg)", "Zebrafenac, 15 mg,",
    "Zebrafenac at 15 mg", "Morphine 15 mg", "Hydromorphone"])
def test_variant_drugs_outside_the_quote(phrase):
    only(run(LETTER.replace("Meloxicam 15 mg was started [F2]", f"{phrase} was started [F2]")),
         "drugs")


@pytest.mark.parametrize("sentence", [
    "The patient also meets C1 [F3].", "C1 is met [F3].", "C1 met [F3].", "C1: met [F3].",
    "Criteria C1 and C2 are met [F3].", "Criterion C1 is satisfied [F3].",
    "This satisfies C1 [F3]."])
def test_variant_bare_criterion_codes(sentence):
    only(run(LETTER + sentence + "\n"), "criteria")


@pytest.mark.parametrize("sentence", [
    "These findings meet C9 and C1 [F3].", "These findings meet C9, C1 [F3].",
    "C1 (conservative care) is met [F3].", "The request qualifies under policy item C1 [F3].",
    "Per requirement C1 the request qualifies [F3].", "It meets criterion 9 and C1 [F3]."])
def test_review_bare_codes_in_lists_parentheses_and_policy_items(sentence):
    only(run(LETTER + sentence + "\n"), "criteria")


@pytest.mark.parametrize("sentence", [
    "There are no cervical findings at C5-C6.", "No cervical findings at C5-C6 were seen.",
    "C5-C6 is normal.", "C5/6 is normal.", "Disc bulge at C6 is unchanged.",
    "C6 radiculopathy is not documented."])
def test_review_a_spine_level_is_never_a_criterion(sentence):
    assert run(LETTER + sentence + "\n").failed("criteria") == []


@pytest.mark.parametrize("kwargs", [
    {"letter": None}, {"facts": None}, {"facts": "junk"},
    {"criteria": {"C9": "MET"}, "decision": "APPROVED"}, {"criteria": ["C9"]},
    {"gates": ["G2"], "criteria": CRITERIA, "decision": "APPROVED"},
    {"document_index": ["x", {"doc_id": 3}]}, {"document_index": "junk"},
    {"documents": None}])
def test_variant_bad_input_is_reported_not_raised(kwargs):
    args = {"letter": LETTER, "facts": FACTS, "documents": DOCS, **kwargs}
    letter, facts, docs = args.pop("letter"), args.pop("facts"), args.pop("documents")
    verify_letter(letter, facts, docs, **args)  # must not raise


@pytest.mark.parametrize("coverage", [["junk", {"status": "found"}], "junk",
                                      [{"kind": "rehab_course", "status": "found",
                                        "fact_ids": None}]])
def test_variant_bad_coverage_is_not_raised(coverage):
    verify_letter(LETTER + "Physical therapy is not documented.\n", FACTS, DOCS,
                  coverage=coverage)


def test_variant_gates():
    short = "Request: MRI lumbar spine without contrast (CPT 72148).\nPain is 7/10 [F4].\n"
    for gates, decision in (({"G2": "INSUFFICIENT_EVIDENCE"}, "NEEDS_INFO"),
                            ({"G2": "NOT_MET"}, "DENIED"), ({"G2": None}, "NEEDS_INFO")):
        assert verify_letter(short, FACTS, DOCS, criteria=CRITERIA, decision=decision,
                             gates=gates).passed, gates
    r = verify_letter(short, FACTS, DOCS, criteria=CRITERIA, decision="NEEDS_INFO",
                      gates={"G1": "MET"})
    assert {p.check for p in r.problems} == {"criteria"}


def test_number_words_count_only_as_counts():
    assert values.numbers("One of her symptoms is pain once again") == set()
    assert values.numbers("five visits, two weeks, twice daily, gabapentin TID") == {5, 2, 3}


def test_clinical_shorthand_ends_a_sentence():
    s = split_sentences("She completed 6 visits of PT. [F2] Naproxen 500 mg gave no relief [F3].")
    assert [x.tags for x in s] == [["F2"], ["F3"]]


def test_packet_detail_names_the_line():
    packet = run(LETTER.replace("is 7/10 now [F4]", "is 8/10 now [F4]")).to_packet()
    numbers = next(c for c in packet["checks"] if c["name"] == "numbers")
    assert packet["passed"] is False and numbers["passed"] is False
    assert numbers["detail"].startswith("line 5: 8 ")


def test_criteria_from_engine():
    policy = {"criteria": [{"id": "C1", "rule": {"id": "C1.all"}},
                           {"id": "C9", "rule": {"id": "C9.all"}}]}
    engine = {"criteria": {"C1": "NOT_MET", "C9": "MET"},
              "nodes": {"C1.all": {"result": "NOT_MET", "facts": []},
                        "C9.all": {"result": "MET", "facts": ["F5", "F6", "F10"]}}}
    assert criteria_from_engine(engine, policy) == {
        "C1": {"result": "NOT_MET", "facts": []},
        "C9": {"result": "MET", "facts": ["F5", "F6", "F10"]}}


# --- reading the letter -------------------------------------------------------------------------

def test_sentences_and_tags():
    s = split_sentences("Dr. Patel saw the patient [F4]. Pain is 7/10 [F4].\n\n"
                        "Dx M54.50 noted [F1]. No relief. [F3][F2]\nSeen by J. Smith [F5, F6].")
    assert [x.plain for x in s] == ["Dr. Patel saw the patient .", "Pain is 7/10 .",
                                    "Dx M54.50 noted .", "No relief.", "Seen by J. Smith ."]
    assert [x.tags for x in s] == [["F4"], ["F4"], ["F1"], ["F3", "F2"], ["F5", "F6"]]
    assert [x.line for x in s] == [1, 1, 3, 3, 4]
    assert tags_in("a [F1, F2] b [F3]") == ["F1", "F2", "F3"]


@pytest.mark.parametrize("text, expected", [
    ("Pain 7/10, PT x6 visits, naproxen 500 mg, L4-L5", {7, 6, 500}),
    ("weakness 3/5 on 04/22/26 per criterion 9, CPT 72148, M54.50", {3}),
    ("ESR 64 mm/h, temp 38.3, two visits", {64, 38.3, 2}),
    ("6wk of pain", {6}),
])
def test_numbers(text, expected):
    assert values.numbers(text) == {float(n) for n in expected}


def test_dates():
    assert values.dates("04/22/26, 2026-04-26, April 5, 2026 and 4/5/2026") == {
        date(2026, 4, 22), date(2026, 4, 26), date(2026, 4, 5)}
    assert values.dates("13/45/26") == set()


def test_drugs():
    assert values.drugs("Mobic and Flexeril, then naproxen") == {"meloxicam", "cyclobenzaprine",
                                                                 "naproxen"}


# --- PR #31 review: the extractor's document index is not the note texts ------------------------

def test_the_extractor_index_passed_as_documents_is_named_as_such():
    index = [{"doc_id": k, "text_sha256": "0" * 64, "read": True} for k in DOCS]
    r = verify_letter(LETTER, FACTS, index)
    assert {p.check for p in r.problems} == {"spans"}
    assert all("only text_sha256" in p.message for p in r.problems)
    # texts plus the index: passes
    import hashlib
    real = [{"doc_id": k, "text_sha256": hashlib.sha256(v.encode()).hexdigest()}
            for k, v in DOCS.items()]
    packet_docs = [{"doc_id": k, "title": "", "text": v} for k, v in DOCS.items()]
    assert verify_letter(LETTER, FACTS, packet_docs, document_index=real).passed


# --- third review --------------------------------------------------------------------------------

def _with_quote(fid, quote):
    """A note fact (in the PCP note text below) whose quote is `quote`."""
    text = PCP + quote + "\n"
    return {"fact_id": fid, "type": "x", "value": {"present": True, "subject": "patient",
                                                   "date_of_note": "2026-04-22"},
            "source": {"kind": "note", "doc_id": "DocumentReference/extra",
                       "char_start": text.index(quote), "char_end": text.index(quote) + len(quote)},
            "quote": quote}, {"DocumentReference/extra": text}


@pytest.mark.parametrize("claim, quote", [
    ("The patient has urinary incontinence", "avoids lifting at work"),
    ("He had a fever", "attempted home exercises"),
    ("Metastatic cancer was noted", "massage therapy helped a little"),
    ("The patient has a history of IV drug use", "S/p epidural steroid injection"),
])
def test_key_findings_need_whole_words_in_the_quote(claim, quote):
    fact, doc = _with_quote("F50", quote)
    r = verify_letter(f"{claim} [F50].\n", [*FACTS, fact], {**DOCS, **doc})
    assert "terms" in {p.check for p in r.problems}, claim


@pytest.mark.parametrize("old, new", [
    ("is 7/10 now [F4]", "is [9/10] now [F4]"),
    ("Meloxicam 15 mg was started [F2]", "Meloxicam [30 mg] was started [F2]"),
])
def test_values_in_square_brackets_are_checked(old, new):
    assert not run(LETTER.replace(old, new)).passed


@pytest.mark.parametrize("phrase", [
    "She was prescribed 15 mg meloxicam daily [F2]",
    "Meloxicam was dosed at 15 mg daily [F2]",
    "The patient was taking 15 mg of meloxicam [F2]",
])
def test_verbs_around_a_dose_are_not_drugs(phrase):
    assert run(LETTER.replace("Meloxicam 15 mg was started [F2]", phrase)).passed, phrase


@pytest.mark.parametrize("phrase", ["Oxymorphone ER 15 mg was started [F2]",
                                    "Oxymorphone (Opana) 15 mg was started [F2]",
                                    "Oxymorphone XR 15 mg was started [F2]"])
def test_a_drug_behind_a_suffix_or_brand_is_checked(phrase):
    only(run(LETTER.replace("Meloxicam 15 mg was started [F2]", phrase)), "drugs")


def test_a_code_line_citing_both_sides_of_a_conflict_skips_polarity():
    line = ("Criterion 2 cannot be confirmed: the chart gives conflicting values for bladder "
            "symptoms [F7][F5].")
    letter = LETTER + line + "\n"
    n = len(letter.splitlines())
    assert "polarity" in {p.check for p in verify_letter(letter, FACTS, DOCS).problems}
    assert verify_letter(letter, FACTS, DOCS, code_lines={1, n}).passed


# --- PR #33 review: errors the verifier's own word lists did not cover ----------------------------

@pytest.mark.parametrize("added", [
    "The chart also documents hyperreflexia at the knees [F1].",
    "The chart also documents an unsteady broad-based gait [F1].",
    "The patient lost a lot of weight recently [F1].",
    "The chart also documents a vertebral fracture after a car accident [F1].",
    "The patient had a facet joint injection last month [F1].",
    "The chart also documents pseudoclaudication [F1].",
    "The chart also documents decreased sensation to pinprick in the left foot [F1].",
    "The chart also documents a dehiscence of the incision [F1].",
    "The patient was treated for pneumonia [F1].",
    "The patient has spastic paraparesis [F1].",
    "The chart also documents an elevated sed rate [F1].",
    "The chart also documents current chemotherapy [F1].",
    "The patient has an ataxic gait [F5].",          # F5 is about walking distance, not gait
    "The chart also documents an abnormal Romberg test [F5].",
])
def test_policy_findings_need_a_quote_that_names_them(added):
    assert "terms" in {p.check for p in run(LETTER + added + "\n").problems}, added


@pytest.mark.parametrize("drug", ["ustekinumab", "baricitinib", "abatacept", "lisinopril",
                                  "omeprazole", "rituximab", "sirolimus", "azathioprine"])
def test_a_drug_outside_the_list_is_caught_by_its_name_stem(drug):
    only(run(LETTER + f"The patient also takes {drug} [F2].\n"), "drugs")


@pytest.mark.parametrize("line", ["CT shows stenosis at L2-L3 [F10].",
                                  "CT shows stenosis at L5-S1 [F10]."])
def test_a_spine_level_must_be_in_the_quote(line):
    only(run(LETTER + line + "\n"), "numbers")


def test_spine_level_forms_and_spelled_out_doses():
    assert values.levels("L4-5 and L5-S1, T12-L1; T2 signal") == {"L4", "L5", "S1", "T12", "L1"}
    assert values.numbers("stenosis at L4-5") == set()
    assert values.numbers("thirty mg, twenty-five mg") == {30.0, 25.0}
    assert run(LETTER.replace("L3-L4 and L4-L5", "L3-4 and L4-5")).passed
    assert run(LETTER.replace("Meloxicam 15 mg", "Meloxicam fifteen mg")).passed
    only(run(LETTER.replace("Meloxicam 15 mg", "Meloxicam thirty mg")), "numbers")


def test_a_denied_list_of_findings_is_not_a_claim():
    assert run(LETTER + "The patient denies numbness, fever and weight loss [F7].\n").passed
    r = run(LETTER + "The patient has no fever, and she reports clonus [F7].\n")
    assert "terms" in {p.check for p in r.problems}
