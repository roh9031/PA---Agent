"""The verifier LLM (agent/verification/llm/reviewer.py), its use in the drafter's redraft loop and
in the injected-error report. The model is a FakeProvider throughout."""

from __future__ import annotations

import json
import re
from pathlib import Path

from agent.drafting.drafter import draft_letter
from agent.llm.client import FakeProvider, LLMClient, LLMError
from agent.verification.llm.reviewer import SYSTEM, prompt, review_letter, reviewable
from eval.redteam.run import render, score
from tests.test_deterministic_verifier import FACTS, LETTER
from tests.test_drafter import DOCS, FACTS_ALL, GOOD, POLICY, engine

CASE = Path(__file__).resolve().parents[1] / "eval" / "redteam" / "cases" / "handmade-c9.json"


def client(replies):
    return LLMClient("verifier", FakeProvider(replies), "fake-verifier")


def all_supported(system, prompt_text, schema):
    n = len(re.findall(r"^Sentence \d+:", prompt_text, re.MULTILINE))
    return {"sentences": [{"n": i, "supported": True, "issue": ""} for i in range(1, n + 1)]}


def test_only_narrative_sentences_are_reviewed():
    texts = [s.plain for _, s in reviewable(LETTER)]
    assert not any(t.startswith("Request:") for t in texts)
    assert not any("criterion" in t.lower() for t in texts)
    assert len(texts) == 5


def test_prompt_pairs_each_sentence_with_its_quotes_dates_and_marks():
    facts = {f["fact_id"]: f for f in FACTS}
    text = prompt(reviewable(LETTER), facts)
    assert 'Sentence 1: Low back pain radiating to both legs began on 03/31/26 .' in text
    assert 'quote F1 (in a note written 2026-04-22): "low back pain radiating' in text
    assert 'quote F10 (recorded 2026-04-26)' in text
    assert "quote F7 (in a note written 2026-04-22) [DENIED]" in text
    assert "a note's date is when it was written" in SYSTEM


def test_supported_letter_passes():
    r = review_letter(client(all_supported), LETTER, FACTS)
    assert r.passed is True and not r.problems
    assert r.to_packet() == {"passed": True, "model": "fake-verifier", "notes": []}


def test_an_objection_names_the_line():
    def reply(system, p, schema):
        data = all_supported(system, p, schema)
        data["sentences"][1].update(supported=False, issue="says severe; the quote says moderate")
        return data
    r = review_letter(client(reply), LETTER, FACTS)
    assert r.passed is False
    assert r.problems == [{"line": 3, "sentence": r.problems[0]["sentence"],
                           "issue": "says severe; the quote says moderate"}]
    assert r.to_packet()["notes"] == ["line 3: says severe; the quote says moderate"]


def test_missing_verdicts_and_errors_are_not_a_pass():
    r = review_letter(client({"sentences": [{"n": 1, "supported": True, "issue": ""}]}),
                      LETTER, FACTS)
    assert r.passed is None and "no verdict for sentence(s) [2, 3, 4, 5]" in r.notes[0]
    r = review_letter(client([LLMError("HTTP 500")]), LETTER, FACTS)
    assert r.passed is None and "verifier LLM failed" in r.notes[0]


def test_drafter_sends_the_reviewers_objection_back():
    objections = [{"sentences": [{"n": 1, "supported": True, "issue": ""},
                                 {"n": 2, "supported": False, "issue": "overstates the walking"},
                                 {"n": 3, "supported": True, "issue": ""}]}, all_supported]
    reviewer = client(objections)
    writer = LLMClient("drafter", FakeProvider([GOOD, GOOD]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=reviewer)
    assert d.attempts == 2 and d.review.passed is True
    assert "sentence 2: a second reviewer says: overstates the walking" in \
        writer.provider.prompts[1][1]


def test_a_draft_that_passes_code_beats_one_that_fails_it():
    # attempt 1 fails code (1 problem, not reviewed); attempt 2 passes code but draws 2 objections;
    # attempt 3 errors. The kept draft must be attempt 2.
    bad = json.loads(json.dumps(GOOD))
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    two_objections = {"sentences": [{"n": 1, "supported": False, "issue": "a"},
                                    {"n": 2, "supported": False, "issue": "b"},
                                    {"n": 3, "supported": True, "issue": ""}]}
    writer = LLMClient("drafter", FakeProvider([bad, GOOD, LLMError("down")]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS,
                     reviewer=client([two_objections]), max_attempts=3)
    assert d.verification.passed and d.review.passed is False
    assert "walks 2 blocks" not in d.letter


def test_reviewer_is_not_asked_when_code_already_fails():
    bad = json.loads(json.dumps(GOOD))
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    reviewer = client(all_supported)
    writer = LLMClient("drafter", FakeProvider([bad, GOOD]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=reviewer)
    assert d.verification.passed and len(reviewer.calls) == 1  # only the passing draft


def test_redteam_counts_the_verifier_llm_and_its_false_alarms():
    base = json.loads(CASE.read_text(encoding="utf-8"))

    def reviewer_reply(system, p, schema):  # flags exactly the overstated / flipped sentences
        data = all_supported(system, p, schema)
        lines = re.findall(r"^Sentence \d+: (.*)$", p, re.MULTILINE)
        for item, line in zip(data["sentences"], lines):
            # "moderate-to-severe" is the base letter's own wording, not an overstatement
            if re.search(r"(?<!-to-)\bsevere\b|\b(significant|good relief|better|improving)\b",
                         line):
                item.update(supported=False, issue="changes the meaning")
        return data

    report = score([base], client(reviewer_reply))
    code_only = score([base])
    assert report["by_layer"]["llm"]["caught"] > code_only["by_layer"]["llm"]["caught"]
    assert report["by_layer"]["code"]["caught"] >= code_only["by_layer"]["code"]["caught"]
    assert report["llm"]["false_alarms_on_base_letters"] == []
    assert any(r["caught_by"] == "llm" for r in report["rows"])
    assert "Deterministic verifier + verifier LLM" in render(report, True)


def test_ready_needs_the_reviewer_to_pass_when_it_ran():
    objection = {"sentences": [{"n": 1, "supported": False, "issue": "overstates"},
                               {"n": 2, "supported": True, "issue": ""},
                               {"n": 3, "supported": True, "issue": ""}]}
    writer = LLMClient("drafter", FakeProvider([GOOD]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=client([objection]),
                     max_attempts=1)
    assert d.verification.passed and d.review.passed is False and not d.ready
    writer = LLMClient("drafter", FakeProvider([GOOD]), "fake-drafter")
    unusable = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS,
                            reviewer=client([LLMError("down"), LLMError("down")]),
                            max_attempts=1)
    # no usable verdict after the retry: an objection, never `passed: null` in the packet
    assert unusable.review.passed is False and not unusable.ready
    assert unusable.review.to_packet()["passed"] is False
    writer = LLMClient("drafter", FakeProvider([GOOD]), "fake-drafter")
    ok = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=client(all_supported))
    assert ok.ready


# --- third review --------------------------------------------------------------------------------

def test_a_reply_with_dropped_items_is_still_reviewed():
    # the extra item has no facts, so it is dropped (a shape problem); the assembled letter still
    # passes code and must still get the reviewer's pass before it is ready
    reply = json.loads(json.dumps(GOOD))
    reply["sentences"].append({"text": "Bladder function is not documented.", "facts": []})
    objection = {"sentences": [{"n": 1, "supported": False, "issue": "overstates"},
                               {"n": 2, "supported": True, "issue": ""},
                               {"n": 3, "supported": True, "issue": ""}]}
    writer = LLMClient("drafter", FakeProvider([reply]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=client([objection]),
                     max_attempts=1)
    assert d.verification.passed and d.review is not None and not d.ready


def test_a_reviewer_that_never_ran_is_not_a_pass():
    bad = json.loads(json.dumps(GOOD))
    bad["sentences"][1]["text"] = "The patient walks 2 blocks, then has to sit."
    writer = LLMClient("drafter", FakeProvider([bad]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=client(all_supported),
                     max_attempts=1)
    assert d.review is None and d.review_required and not d.ready
    d.verification.problems.clear()  # passing code is not enough: the asked review is missing
    assert not d.ready


def test_the_reviewer_skips_malformed_facts():
    facts = [*FACTS, {"type": "x"}, {"fact_id": "F98", "quote": None}]
    r = review_letter(client(all_supported), LETTER, facts)
    assert r.passed is True


def test_the_recorded_llm_run_matches_the_current_mutants_and_the_readme():
    # the LLM run cannot be redone in a test; its committed report must still describe exactly the
    # mutants the current code plants, and the README must quote it
    root = Path(__file__).resolve().parents[1]
    recorded = json.loads((root / "eval" / "redteam" / "results" / "llm-nemotron-2026-12-02.json")
                          .read_text(encoding="utf-8"))
    cases = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted((root / "eval" / "redteam" / "cases").glob("*.json"))]
    now = score(cases)
    assert ([(r["case"], r["error_type"], r["change"]) for r in recorded["rows"]]
            == [(r["case"], r["error_type"], r["change"]) for r in now["rows"]])
    o = recorded["overall"]
    readme = (root / "eval" / "redteam" / "README.md").read_text(encoding="utf-8")
    assert f"{o['caught']}/{o['total']} caught" in readme
    assert recorded["llm"]["false_alarms_on_base_letters"] == []


# --- PR review: the lines code wrote, unusable reviews, de-identification -------------------------

def test_the_drafter_tells_the_reviewer_which_lines_code_wrote():
    # a model sentence that mentions a criterion is still reviewed; the request line and the
    # code-written conclusion are not, whatever their wording
    reply = json.loads(json.dumps(GOOD))
    reply["sentences"][2]["text"] = ("On exam, pain is worse with standing and lumbar extension, "
                                     "as criterion 9 describes.")
    reviewer = client(all_supported)
    writer = LLMClient("drafter", FakeProvider([reply]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=reviewer, max_attempts=1)
    sent = reviewer.provider.prompts[0][1]
    assert "as criterion 9 describes" in sent
    assert "Request:" not in sent and "These findings meet criterion" not in sent
    assert d.ready


def test_without_code_lines_the_reviewer_guesses_and_with_them_it_reviews_untagged_lines():
    letter = "Request: MRI.\nPain is 7/10 [F4].\nThe patient is a runner.\n"
    assert [s.line for _, s in reviewable(letter)] == [2]
    got = [s.line for _, s in reviewable(letter, code_lines={1})]
    assert got == [2, 3]
    assert "(cites no quote)" in prompt(reviewable(letter, code_lines={1}), {})


def test_an_unusable_review_is_asked_again():
    r = review_letter(client([LLMError("HTTP 500"), all_supported]), LETTER, FACTS)
    assert r.passed is True and "asked 2 times" in " ".join(r.notes)
    partial = {"sentences": [{"n": 1, "supported": True, "issue": ""}]}
    assert review_letter(client([partial, all_supported]), LETTER, FACTS).passed is True
    assert review_letter(client([partial, partial]), LETTER, FACTS).passed is None


def test_a_review_that_stays_unusable_makes_the_drafter_try_again():
    reviewer = client([LLMError("a"), LLMError("b"), all_supported])
    writer = LLMClient("drafter", FakeProvider([GOOD, GOOD]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=reviewer, max_attempts=2)
    assert d.attempts == 2 and d.review.passed is True and d.ready
    assert d.history[0]["review_problems"][0]["issue"] == "the verifier LLM gave no usable verdict"


def test_with_deid_no_identifier_reaches_either_model():
    from agent.deid.gateway import Deidentifier, Identifiers

    # "stenosis" stands in for an identifier that appears in a cited quote
    deid = Deidentifier(Identifiers(names={"stenosis"}))

    def writer_reply(system, p, schema):  # writes back the placeholder it was shown
        assert "stenosis" not in p.lower() and "[PATIENT_NAME_" in p
        reply = json.loads(json.dumps(GOOD))
        reply["sentences"][0]["text"] = reply["sentences"][0]["text"].replace(
            "stenosis", p[p.index("[PATIENT_NAME_"):p.index("]", p.index("[PATIENT_NAME_")) + 1])
        return reply

    def reviewer_reply(system, p, schema):
        assert "stenosis" not in p.lower()
        return all_supported(system, p, schema)

    writer = LLMClient("drafter", FakeProvider([writer_reply]), "fake-drafter")
    d = draft_letter(writer, FACTS_ALL, engine(), POLICY, DOCS, reviewer=client([reviewer_reply]),
                     max_attempts=1, deid=deid)
    assert "central canal stenosis" in d.letter and "[PATIENT_NAME_" not in d.letter
    assert d.ready
