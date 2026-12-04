"use client";

import { useEffect, useMemo, useRef, type CSSProperties } from "react";

import { PaneDivider } from "@/components/PaneDivider";

import { isNoteFact, isResourceFact, type Fact, type SourceDoc } from "@/lib/api";
import { day } from "@/lib/format";
import { segment } from "@/lib/marks";
import { DOCLIST, useStoredSplit } from "@/lib/split";

const STATE_TEXT: Record<string, string> = {
  verified: "Quote matches the note exactly",
  quote_mismatch: "Quote does not match the note at the cited position",
  unknown_document: "The cited document is not in this packet",
  record_mismatch: "Text is not the value extracted from its structured record",
};
const RECORD_STATE_TEXT: Record<string, string> = {
  ...STATE_TEXT,
  verified: "Text is the value extracted from the structured record",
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
  const sourceRef = useRef<HTMLDivElement>(null);
  const [listShare, setListShare] = useStoredSplit(DOCLIST);
  const doc = documents.find((d) => d.doc_id === docId) ?? documents[0];
  const cited = useMemo(() => new Set(citedIds), [citedIds]);
  const selectedFact = facts.find((f) => f.fact_id === selected) ?? null;

  const citedCount = useMemo(() => {
    const out: Record<string, number> = {};
    for (const f of facts) {
      if (isNoteFact(f) && cited.has(f.fact_id)) out[f.source.doc_id] = (out[f.source.doc_id] ?? 0) + 1;
    }
    return out;
  }, [facts, cited]);

  const segments = useMemo(() => {
    if (!doc) return [];
    const spans = facts
      .filter(isNoteFact)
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

  const record = selectedFact && isResourceFact(selectedFact) ? selectedFact : null;
  const stateText = (record ? RECORD_STATE_TEXT : STATE_TEXT)[factStates[selectedFact?.fact_id ?? ""] ?? ""];

  if (!doc && !record) return <p className="source__empty">This packet has no source documents.</p>;

  return (
    <div className="source" ref={sourceRef} style={{ "--list": listShare } as CSSProperties}>
      <ul className="doclist" aria-label="Source documents">
        {documents.map((d) => (
          <li key={d.doc_id}>
            <button
              type="button"
              className="doclist__row"
              aria-current={d.doc_id === doc?.doc_id ? "true" : undefined}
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
      <PaneDivider
        value={listShare}
        onChange={setListShare}
        container={sourceRef}
        spec={DOCLIST}
        orientation="horizontal"
        label="Resize the document list and the note"
      />

      <div className="source__fact" aria-live="polite">
        {selectedFact ? (
          <>
            <span className="mono source__factid">{selectedFact.fact_id}</span>
            <span className={factStates[selectedFact.fact_id] === "verified" ? "source__ok" : "source__bad"}>
              {stateText ?? "Not checked"}
            </span>
            {isNoteFact(selectedFact) && selectedFact.source.doc_id !== doc?.doc_id ? (
              <button
                type="button"
                className="btn btn--quiet btn--small"
                onClick={() => onDoc(selectedFact.source.doc_id)}
              >
                Show its note
              </button>
            ) : null}
          </>
        ) : (
          <span className="faint">Select a citation in the letter to see the passage it quotes.</span>
        )}
      </div>

      {record ? (
        <section className="record" aria-label={`Structured record cited as ${record.fact_id}`}>
          <h3 className="label">Structured record</h3>
          <p className="record__quote">
            {factStates[record.fact_id] === "verified" ? (
              <mark className="mark mark--active">{record.quote}</mark>
            ) : (
              record.quote
            )}
          </p>
          <p className="record__where mono">
            {record.source.resource_id} · {record.source.path}
          </p>
          <p className="meta">
            This comes from a chart record, not from a note, so there is no passage to show. The text
            above was written from the record by the extractor, and this screen checked that it is
            the value extracted. The record itself is not shown here.
          </p>
        </section>
      ) : null}

      {doc ? (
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
      ) : null}
    </div>
  );
}
