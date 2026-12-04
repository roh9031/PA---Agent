"""Reading a drafted letter: its sentences and the [F#] fact tags each one carries.

The letter is plain text (review_packet.schema.json `letter.text`). A claim's tags go before its
closing period ("...without relief [F3]."); tags written after the period ("... relief. [F3]") are
moved back onto the sentence they follow, so either style is read the same way. Several facts are
tagged as "[F2][F3]" or "[F2, F3]".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

TAG = re.compile(r"\[\s*(F\d+(?:\s*,\s*F\d+)*)\s*\]")
_TAG_ID = re.compile(r"F\d+")
# a sentence ends at . ! or ? followed by whitespace and the start of the next sentence
_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[\"'])")
# words whose trailing period never ends a sentence. Clinical shorthand that often ends one ("6
# visits of PT.", "for 3 wks.", "Hx.") is deliberately not here: merging two claims would pool
# their citations.
ABBREVIATIONS = {"dr", "mr", "mrs", "ms", "st", "vs", "e.g", "i.e", "approx", "inc",
                 "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov",
                 "dec", "fig", "ref"}


@dataclass
class Sentence:
    text: str            # as written, tags included
    line: int            # 1-based line number in the letter
    tags: list[str] = field(default_factory=list)

    @property
    def plain(self) -> str:
        """The sentence without its tags (what the claim says)."""
        return re.sub(r"\s+", " ", TAG.sub(" ", self.text)).strip()


def tags_in(text: str) -> list[str]:
    """Every fact id tagged in `text`, in order, duplicates kept."""
    return [fid for m in TAG.finditer(text) for fid in _TAG_ID.findall(m.group(1))]


def _ends_with_abbreviation(piece: str) -> bool:
    word = re.search(r"([A-Za-z.]+)\.$", piece.rstrip())
    if not word:
        return False
    w = word.group(1).lower().rstrip(".")
    return w in ABBREVIATIONS or (len(w) == 1 and w.isalpha())  # an initial: "J. Smith"


def split_sentences(text: str) -> list[Sentence]:
    """The letter's sentences, line by line. Blank lines are skipped."""
    out: list[Sentence] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        pieces, start = [], 0
        for m in _BOUNDARY.finditer(line):
            piece = line[start:m.start()]
            if _ends_with_abbreviation(piece):
                continue
            pieces.append(piece)
            start = m.end()
        pieces.append(line[start:])
        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue
            # tags written after the previous sentence's period belong to that sentence
            lead = re.match(r"^((?:\s*\[[^\]]*\])+)\s*", piece)
            if lead and out and out[-1].line == n and TAG.search(lead.group(1)):
                out[-1].text += " " + lead.group(1).strip()
                out[-1].tags += tags_in(lead.group(1))
                piece = piece[lead.end():].strip()
                if not piece:
                    continue
            out.append(Sentence(piece, n, tags_in(piece)))
    return out
