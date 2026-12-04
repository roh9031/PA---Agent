// Cut a source note into segments by the character spans of the facts that quote it.
// Spans may overlap (a medication's start and its response often share words), so each
// segment carries every fact that covers it.

export type Span = { factId: string; start: number; end: number };
export type Segment = { start: number; end: number; text: string; factIds: string[] };

export function segment(text: string, spans: Span[]): Segment[] {
  const valid = spans.filter((s) => s.start >= 0 && s.end <= text.length && s.start < s.end);
  const cuts = new Set<number>([0, text.length]);
  for (const s of valid) {
    cuts.add(s.start);
    cuts.add(s.end);
  }
  const points = [...cuts].sort((a, b) => a - b);
  const out: Segment[] = [];
  for (let i = 0; i < points.length - 1; i++) {
    const start = points[i] as number;
    const end = points[i + 1] as number;
    if (start === end) continue;
    const factIds = valid.filter((s) => s.start <= start && s.end >= end).map((s) => s.factId);
    const prev = out[out.length - 1];
    // merge neighbouring plain text so the DOM stays small
    if (prev && prev.factIds.length === 0 && factIds.length === 0) {
      prev.end = end;
      prev.text = text.slice(prev.start, end);
    } else {
      out.push({ start, end, text: text.slice(start, end), factIds });
    }
  }
  return out;
}
