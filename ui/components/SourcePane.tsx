"use client";

import { useEffect, useMemo, useRef } from "react";

import type { Fact, SourceDoc } from "@/lib/api";
import { day } from "@/lib/format";
import { segment } from "@/lib/marks";

const STATE_TEXT: Record<string, string> = {
  verified: "Quote matches the note exactly",
  quote_mismatch: "Quote does not match the note at the cited position",
  unknown_document: "The cited document is not in this packet",
};

export function SourcePane({
  documents,
  facts,
  citedIds,
  factStates,
  selected,
  docId,
  onDoc,
  onSelect,
}: {
  documents: SourceDoc[];
  facts: Fact[];
  citedIds: string[];
  factStates: Record<string, string>;
  selected: string | null;
  docId: string | null;
  onDoc: (docId: string) => void;
  onSelect: (factId: string) => void;
}) {
  const noteRef = useRef<HTMLDivElement>(null);
  const doc = documents.find((d) => d.doc_id === docId) ?? documents[0];
  const cited = useMemo(() => new Set(citedIds), [citedIds]);
  const selectedFact = facts.find((f) => f.fact_id === selected) ?? null;

  const citedCount = useMemo(() => {
    const out: Record<string, number> = {};
    for (const f of facts) {
      if (cited.has(f.fact_id)) out[f.source.doc_id] = (out[f.source.doc_id] ?? 0) + 1;
    }
    return out;
  }, [facts, cited]);

  const segments = useMemo(() => {
    if (!doc) return [];
    const spans = facts
      .filter((f) => f.source.doc_id === doc.doc_id && cited.has(f.fact_id) && factStates[f.fact_id] === "verified")
      .map((f) => ({ factId: f.fact_id, start: f.source.char_start, end: f.source.char_end }));
    return segment(doc.text, spans);
  }, [doc, facts, cited, factStates]);

  useEffect(() => {
    const el = noteRef.current?.querySelector<HTMLElement>("[data-active='true']");
    if (!el) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
  }, [selected, doc?.doc_id]);

  if (!doc) return <p className="source__empty">This packet has no source documents.</p>;

  return (
    <div className="source">
      <ul className="doclist" aria-label="Source documents">
        {documents.map((d) => (
          <li key={d.doc_id}>
            <button
              type="button"
              className="doclist__row"
              aria-current={d.doc_id === doc.doc_id ? "true" : undefined}
              onClick={() => onDoc(d.doc_id)}
            >
              <span className="doclist__date num">{day(d.date)}</span>
              <span className="doclist__title">{d.title}</span>
              <span className="doclist__author">{d.author}</span>
              <span className="doclist__count num">
                {citedCount[d.doc_id] ? `${citedCount[d.doc_id]} cited` : ""}
              </span>
            </button>
          </li>
        ))}
      </ul>

      <div className="source__fact" aria-live="polite">
        {selectedFact ? (
          <>
            <span className="mono source__factid">{selectedFact.fact_id}</span>
            <span className={factStates[selectedFact.fact_id] === "verified" ? "source__ok" : "source__bad"}>
              {STATE_TEXT[factStates[selectedFact.fact_id] ?? ""] ?? "Not checked"}
            </span>
            {selectedFact.source.doc_id !== doc.doc_id ? (
              <button type="button" className="btn btn--quiet btn--small" onClick={() => onDoc(selectedFact.source.doc_id)}>
                Show its note
              </button>
            ) : null}
          </>
        ) : (
          <span className="faint">Select a citation in the letter to see the passage it quotes.</span>
        )}
      </div>

      <div className="note" ref={noteRef} tabIndex={0} aria-label={`${doc.title}, ${day(doc.date)}`}>
        {segments.map((seg) => {
          if (seg.factIds.length === 0) return <span key={seg.start}>{seg.text}</span>;
          const active = selected !== null && seg.factIds.includes(selected);
          const target = active ? selected : seg.factIds[0]!;
          return (
            <mark
              key={seg.start}
              className={active ? "mark mark--active" : "mark"}
              data-active={active ? "true" : undefined}
              role="button"
              tabIndex={0}
              aria-label={`Cited as ${seg.factIds.join(", ")}`}
              onClick={() => onSelect(target)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelect(target);
                }
              }}
            >
              {seg.text}
            </mark>
          );
        })}
      </div>
    </div>
  );
}
