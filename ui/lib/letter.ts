// The letter is plain text with [F#] citation tags. Pure helpers, no React.

export type LetterPart =
  | { kind: "text"; text: string }
  | { kind: "cite"; factId: string };

const TAG = /\[F(\d+)\]/g;

/** Split letter text into runs of text and citation tags, in order. */
export function parseLetter(text: string): LetterPart[] {
  const parts: LetterPart[] = [];
  let last = 0;
  for (const m of text.matchAll(TAG)) {
    const at = m.index ?? 0;
    if (at > last) parts.push({ kind: "text", text: text.slice(last, at) });
    parts.push({ kind: "cite", factId: `F${m[1]}` });
    last = at + m[0].length;
  }
  if (last < text.length) parts.push({ kind: "text", text: text.slice(last) });
  return parts;
}

/** Fact ids the letter cites, in first-mention order, without repeats. */
export function citedIds(text: string): string[] {
  const ids: string[] = [];
  for (const m of text.matchAll(TAG)) {
    const id = `F${m[1]}`;
    if (!ids.includes(id)) ids.push(id);
  }
  return ids;
}

/** Tags in an edited letter that name no known fact, or a fact that is not verified. */
export function brokenCitations(text: string, factStates: Record<string, string>): string[] {
  return citedIds(text).filter((id) => factStates[id] !== "verified");
}
