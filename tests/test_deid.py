"""The de-identification gateway (agent/deid/gateway.py): identifiers out, clinical text kept,
placeholders restored in replies so the extractor's span check still holds."""

from __future__ import annotations

import json
import re

import pytest

from agent.deid.gateway import Deidentifier, DeidProvider, identifiers_from_chart, with_deid
from agent.llm.client import FakeProvider, LLMClient
from agent.verification.deterministic.spans import verify_span

# shaped like a Synthea Patient (names with digits, SSN / MRN / license / passport identifiers)
PATIENT = {
    "resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1940-10-12",
    "name": [{"use": "official", "prefix": ["Mr."], "given": ["Alan10", "James"],
              "family": "Clean20"}],
    "identifier": [
        {"type": {"coding": [{"code": "MR"}]}, "value": "a1b2c3d4-0000-4111-8222-123456789abc"},
        {"type": {"coding": [{"code": "SS"}]}, "value": "999-12-3456"},
        {"type": {"coding": [{"code": "DL"}]}, "value": "S99912345"},
        {"type": {"coding": [{"code": "PPN"}]}, "value": "X12345678X"}],
    "telecom": [{"system": "phone", "value": "555-201-4477"},
                {"system": "email", "value": "alan.clean@example.com"}],
    "address": [{"line": ["123 Oakmont Street"], "city": "Wakefield", "state": "MA",
                 "postalCode": "01880"}],
}
COVERAGE = [{"resourceType": "Coverage", "subscriberId": "CHP-000123"}]

NOTE = ("ORTHO CONSULT 02/23/26  Ian McAllister, MD\n"
        "Alan10 Clean20 (DOB 10/12/1940, MRN a1b2c3d4-0000-4111-8222-123456789abc) is an 85 yo M "
        "seen for LBP. Alan reports pain 7/10 since 11/24/25. Lives at 123 Oakmont Street, "
        "Wakefield 01880; cell 555-201-4477; member CHP-000123. Naproxen 500 mg PO BID, no relief.\n"
        "Request: MRI lumbar spine w/o contrast (CPT 72148), M54.50.\n")
SECRETS = ["Alan10", "Clean20", "Alan ", "10/12/1940", "a1b2c3d4", "123 Oakmont", "Wakefield",
           "01880", "555-201-4477", "CHP-000123"]


def deid():
    return Deidentifier.from_chart(PATIENT, COVERAGE)


def test_identifiers_are_read_from_the_chart():
    ids = identifiers_from_chart(PATIENT, COVERAGE)
    assert {"Alan10", "Clean20", "Alan10 James Clean20", "Alan"} <= ids.names
    assert ids.birth_date.isoformat() == "1940-10-12"
    assert {"999-12-3456", "S99912345", "X12345678X", "CHP-000123"} <= ids.ids
    assert {"555-201-4477", "5552014477", "(555) 201-4477"} <= ids.phones
    assert ids.emails == {"alan.clean@example.com"}
    assert {"123 Oakmont Street", "Wakefield", "01880"} <= ids.address


def test_no_identifier_survives():
    out = deid().deidentify(NOTE)
    for s in SECRETS:
        assert s not in out, s


def test_clinical_text_is_kept():
    out = deid().deidentify(NOTE)
    for keep in ("02/23/26", "Ian McAllister, MD", "pain 7/10", "11/24/25", "85 yo M",
                 "Naproxen 500 mg PO BID, no relief", "CPT 72148", "M54.50", "LBP"):
        assert keep in out, keep


def test_same_value_same_placeholder_and_round_trip():
    d = deid()
    out = d.deidentify(NOTE + "Clean20 again.")
    assert out.count("[PATIENT_NAME_2]") == 2 or out.count("[PATIENT_NAME_1]") >= 1
    assert d.reidentify(out) == NOTE + "Clean20 again."


def test_patterns_without_the_chart():
    d = Deidentifier()
    out = d.deidentify("SSN 123-45-6789, call (617) 555-0199, mail x@y.org, MRN: 88112233, "
                       "a 93-year-old woman; MRN verified by phone; age 45")
    assert "123-45-6789" not in out and "555-0199" not in out and "x@y.org" not in out
    assert "88112233" not in out and "93-year-old" not in out
    assert "MRN verified" in out and "age 45" in out
    assert d.summary() == {"AGE_90_PLUS": 1, "EMAIL": 1, "MRN": 1, "PHONE": 1, "SSN": 1}


def test_age_over_89_is_hidden_and_restored():
    d = Deidentifier()
    out = d.deidentify("92yo F with LBP")
    assert "92" not in out and d.reidentify(out) == "92yo F with LBP"


def test_summary_has_counts_not_values():
    d = deid()
    d.deidentify(NOTE)
    summary = json.dumps(d.summary())
    assert not any(s.strip() in summary for s in SECRETS)
    assert d.summary()["PATIENT_NAME"] >= 2


def test_gateway_hides_identifiers_from_the_model_and_restores_the_quote():
    """The extractor path: the model sees placeholders, quotes them, and the restored quote is the
    exact text of the real note, so the span check passes."""
    seen = []

    def model(system, prompt, schema):
        seen.append(prompt)
        end = prompt.index(" reports pain 7/10")
        start = prompt.rindex("[PATIENT_NAME", 0, end)  # the name just before "reports"
        quote = prompt[start:end] + " reports pain 7/10"
        return {"facts": [{"kind": "pain_score", "quote": quote, "number": 7}]}

    client = with_deid(LLMClient("extractor", FakeProvider(model), "fake"), deid())
    data = client.generate_json("Extract facts.", NOTE, {"type": "object"}).data
    assert not any(s in seen[0] for s in SECRETS)
    quote = data["facts"][0]["quote"]
    assert quote == "Alan reports pain 7/10"
    start = NOTE.index(quote)
    assert verify_span(NOTE, {"source": {"char_start": start, "char_end": start + len(quote)},
                              "quote": quote})


def test_gateway_is_applied_once():
    d = deid()
    client = with_deid(with_deid(LLMClient("x", FakeProvider({"a": 1}), "fake"), d), d)
    assert type(client.provider.inner).__name__ == "FakeProvider"


def test_with_deid_returns_a_new_client_per_patient():
    # a client shared across cases: each patient gets its own wrapper, and the shared client is
    # never changed, so patient A's prompts are never cleaned with patient B's identifiers
    seen = []
    shared = LLMClient("x", FakeProvider(lambda s, p, sc: seen.append(p) or {"ok": True}), "fake")
    other = Deidentifier.from_chart({"name": [{"given": ["Bea7"], "family": "Other9"}],
                                     "birthDate": "1975-02-03"})
    for_a, for_b = with_deid(shared, deid()), with_deid(shared, other)
    assert for_a is not shared and for_b is not shared and for_a is not for_b
    assert not isinstance(shared.provider, DeidProvider)
    for_a.generate_json("s", "Alan10 Clean20, DOB 10/12/1940, reports pain.", {})
    for_b.generate_json("s", "Bea7 Other9, DOB 02/03/1975, reports pain.", {})
    assert "Alan10" not in seen[0] and "10/12/1940" not in seen[0]
    assert "Bea7" not in seen[1] and "02/03/1975" not in seen[1]
    # re-wrapping a wrapped client replaces its gateway instead of stacking two
    again = with_deid(for_a, other)
    assert isinstance(again.provider, DeidProvider) and again.provider.inner is shared.provider
    assert again.provider.deid is other and for_a.provider.deid is not other


def test_names_that_are_ordinary_words_do_not_erase_clinical_text():
    d = Deidentifier.from_chart({"name": [{"given": ["May45", "Joy12"], "family": "White78"}],
                                 "address": [{"line": ["9 Elm Rd"], "city": "Reading",
                                              "postalCode": "01867"}]})
    text = "Seen May 12, 2026; white blood cell count normal; BP reading 120/80. Joy reports pain."
    assert d.deidentify(text) == text  # nothing here is the patient's identifier
    out = d.deidentify("May45 White78 of Reading, 9 Elm Rd, 01867.")
    assert not any(s in out for s in ("May45", "White78", "Reading", "9 Elm Rd", "01867"))


def test_more_ways_of_writing_an_age_over_89():
    d = Deidentifier()
    out = d.deidentify("92 y.o. male. Patient is 93 years of age. 91 yo F. Age 95.")
    assert not any(n in out for n in ("92", "93", "91", "95"))
    assert d.reidentify(out) == "92 y.o. male. Patient is 93 years of age. 91 yo F. Age 95."
    assert Deidentifier().deidentify("45 y.o. male, 60 years of age") == "45 y.o. male, 60 years of age"


def test_non_json_reply_is_restored_as_text():
    d = deid()
    client = with_deid(LLMClient("x", FakeProvider("not json"), "fake"), d)
    resp = client.provider.complete("m", "s", NOTE, {}, temperature=0, max_tokens=10)
    assert resp.text == "not json"


# --- variations, so a second pass cannot find a close relative that leaks --------------------------

def test_variant_identifier_forms_never_leak():
    d = Deidentifier.from_chart({"name": [{"given": ["Alan10"], "family": "Clean20"}],
                                 "birthDate": "1940-10-12",
                                 "address": [{"line": ["123 Oak St"], "city": "Wakefield",
                                              "postalCode": "01880"}]})
    for text in ("ALAN10 CLEAN20 seen today", "pt alan10 clean20 seen", "Clean20, Alan10 seen",
                 "DOB 10.12.1940", "DOB 12-Oct-1940", "DOB 12-OCT-1940", "DOB 1940/10/12",
                 "lives in WAKEFIELD", "MA 01880-1234", "a 93-year-old man", "patient aged 94",
                 "age 96 y"):
        out = d.deidentify(text).lower()
        assert not any(s in out for s in ("alan10", "clean20", "1940", "wakefield", "01880",
                                          "93", "94", "96")), (text, out)
        assert d.reidentify(d.deidentify(text)) == text


# --- third review --------------------------------------------------------------------------------

WALKER = {"name": [{"given": ["Mark12", "Allen5"], "family": "Walker44"}],
          "birthDate": "1940-10-12"}


@pytest.mark.parametrize("text", [
    "Mark Walker reports pain", "WALKER, MARK seen", "Walker, Mark", "Mr. Walker states",
    "MRS. WALKER", "ALLEN came in", "Mark Allen Walker", "DOB 10-12-40", "DOB 10.12.40",
    "born October 12th, 1940", "born 12th October 1940", "92F with LBP", "92 M presents with",
])
def test_more_name_date_and_age_forms_are_removed(text):
    d = Deidentifier.from_chart(WALKER)
    out = d.deidentify(text)
    assert not re.search(r"walker|mark|allen|1940|\b40\b|92", out, re.IGNORECASE), out
    assert d.reidentify(out) == text


@pytest.mark.parametrize("text", ["T 98 F, HR 80", "temp 99 F", "walker for ambulation",
                                  "mark the level", "Dr. Walker examined", "allen wrench",
                                  "seen 10-12-26"])
def test_clinical_text_that_looks_like_an_identifier_is_kept(text):
    assert Deidentifier.from_chart(WALKER).deidentify(text) == text


# --- PR #35 review --------------------------------------------------------------------------------

JOY = {"name": [{"given": ["Joy15", "Ann3"], "family": "Brown22"}],
       "telecom": [{"system": "phone", "value": "617-555-0142"}],
       "address": [{"line": ["12 Elm Street"], "city": "Boston", "postalCode": "02115"}]}


@pytest.mark.parametrize("text", [
    "CLEAN20 ALAN10 seen today", "clean20, alan10", "ALAN CLEAN", "alan10 clean20",
])
def test_digit_and_full_name_forms_match_in_any_case(text):
    d = deid()
    out = d.deidentify(text)
    assert not re.search(r"alan|clean", out, re.IGNORECASE), out
    assert d.reidentify(out) == text


@pytest.mark.parametrize("text", [
    "Ms. Joy reports pain", "Mrs. Brown is here", "MS. BROWN", "Joy Ann came in", "Joy B. seen",
    "Brown, Joy", "JOY BROWN", "Mrs. Joy Brown", "Ann Brown", "brown22 joy15",
])
def test_ordinary_word_names_after_a_title_or_next_to_another_name_part(text):
    d = Deidentifier.from_chart(JOY)
    out = d.deidentify(text)
    assert not re.search(r"\b(?:joy|brown|ann)\b", out, re.IGNORECASE), out
    assert d.reidentify(out) == text


@pytest.mark.parametrize("text", ["brown discharge noted", "she felt joy", "Joy reports pain",
                                  "brown and white stool", "Dr. Brown examined her"])
def test_an_ordinary_word_alone_stays(text):
    assert Deidentifier.from_chart(JOY).deidentify(text) == text


@pytest.mark.parametrize("text", ["call 6175550142", "(617) 555-0142", "617.555.0142",
                                  "+1 617 555 0142", "1-617-555-0142", "12 Elm St.",
                                  "12 elm st", "12 ELM STREET", "12  Elm Street"])
def test_unformatted_phones_and_street_suffix_variants(text):
    d = Deidentifier.from_chart(JOY)
    out = d.deidentify(text)
    assert not re.search(r"555|elm", out, re.IGNORECASE), out
    assert d.reidentify(out) == text


def test_more_dob_forms():
    d = deid()
    for text in ("12-Oct-1940", "1940/10/12", "12-OCT-40", "Oct. 12, 1940"):
        assert "[DOB_" in d.deidentify(text), text
