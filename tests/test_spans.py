from agent.verification.deterministic.spans import verify_span

DOC = "xx Pt completed 6 wk naproxen trial yy"

def test_exact_span_passes():
    fact = {"source": {"char_start": 3, "char_end": 35}, "quote": DOC[3:35]}
    assert verify_span(DOC, fact)

def test_fabricated_quote_fails():
    fact = {"source": {"char_start": 3, "char_end": 35}, "quote": "Pt completed 12 wk naproxen trial"}
    assert not verify_span(DOC, fact)
