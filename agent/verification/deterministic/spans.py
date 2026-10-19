def verify_span(doc_text: str, fact: dict) -> bool:
    """A fact is valid only if its quote appears exactly at the cited span."""
    s = fact["source"]["char_start"]
    e = fact["source"]["char_end"]
    return doc_text[s:e] == fact["quote"]
