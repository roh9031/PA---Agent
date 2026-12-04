// The letter is plain text with [F#] citation tags, one fact per tag: [F2], and [F2][F3] for two.
// Any other bracket group that names a fact ([F2, F3], [ F2 ], [f2]) and any unclosed [F2 is a
// malformed citation: read loosely, part of [F1, F999] would go unchecked. The API reads tags by
// the same rule (api/review.py read_tags); both are tested against
// tests/fixtures/citation_tags.json, so change the two parsers and that file together.
// Pure helpers, no React.

export type LetterPart =
  | { kind: "text"; text: string }
  | { kind: "cite"; factId: string }
  | { kind: "malformed"; text: string };

const BRACKETS = /\[[^\[\]]*\]/g;
const FACT_ID = /^F[0-9]+$/;
const NAMES_A_FACT = /(?<![A-Za-z0-9])[Ff]\s*\p{Nd}+/u;
const UNCLOSED = /\[\s*[Ff]\s*\p{Nd}+/gu;

type Token = { start: number; end: number; part: LetterPart; unclosed: boolean };

function tokens(text: string): Token[] {
  const out: Token[] = [];
  for (const m of text.matchAll(BRACKETS)) {
    const start = m.index ?? 0;
    const inner = m[0].slice(1, -1);
    if (FACT_ID.test(inner)) {
      out.push({ start, end: start + m[0].length, part: { kind: "cite", factId: inner }, unclosed: false });
    } else if (NAMES_A_FACT.test(inner)) {
      out.push({ start, end: start + m[0].length, part: { kind: "malformed", text: m[0] }, unclosed: false });
    }
  }
  // what is left once every closed group is blanked out: a "[F2" there was never closed
  const rest = text.replace(BRACKETS, (group) => " ".repeat(group.length));
  for (const m of rest.matchAll(UNCLOSED)) {
    const start = m.index ?? 0;
    out.push({ start, end: start + m[0].length, part: { kind: "malformed", text: m[0] }, unclosed: true });
  }
  return out.sort((a, b) => a.start - b.start);
}

/** Split letter text into runs of text, citation tags and malformed citations, in order. */
export function parseLetter(text: string): LetterPart[] {
  const parts: LetterPart[] = [];
  let last = 0;
  for (const t of tokens(text)) {
    if (t.start > last) parts.push({ kind: "text", text: text.slice(last, t.start) });
    parts.push(t.part);
    last = t.end;
  }
  if (last < text.length) parts.push({ kind: "text", text: text.slice(last) });
  return parts;
}

/** Fact ids the letter cites, in first-mention order, without repeats. */
export function citedIds(text: string): string[] {
  const ids: string[] = [];
  for (const t of tokens(text)) {
    if (t.part.kind === "cite" && !ids.includes(t.part.factId)) ids.push(t.part.factId);
  }
  return ids;
}

/** Citations that are not written as one fact per tag: closed groups in order, then unclosed ones. */
export function malformedCitations(text: string): string[] {
  const all = tokens(text).filter((t) => t.part.kind === "malformed");
  return [...all.filter((t) => !t.unclosed), ...all.filter((t) => t.unclosed)].map((t) =>
    t.part.kind === "malformed" ? t.part.text : "",
  );
}

/** Tags in an edited letter that name no known fact, or a fact that is not verified. */
/** Lines of an edited letter that cite no fact and are not lines of the drafted letter: a claim
 *  no verifier has checked. The same rule as api/review.py uncited_edits. */
export function uncitedEdits(original: string, edited: string): string[] {
  const drafted = new Set(original.split("\n").map((l) => l.trim()));
  return edited
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && citedIds(l).length === 0 && !drafted.has(l));
}

export function brokenCitations(text: string, factStates: Record<string, string>): string[] {
  return citedIds(text).filter((id) => factStates[id] !== "verified");
}
