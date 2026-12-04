"use client";

import { useMemo } from "react";

import { brokenCitations, malformedCitations, parseLetter } from "@/lib/letter";

export function LetterPane({
  text,
  factStates,
  selected,
  viewed,
  onSelect,
  editing,
  onChange,
}: {
  text: string;
  factStates: Record<string, string>;
  selected: string | null;
  viewed: Set<string>;
  onSelect: (factId: string) => void;
  editing: boolean;
  onChange: (text: string) => void;
}) {
  const parts = useMemo(() => parseLetter(text), [text]);
  const broken = useMemo(() => brokenCitations(text, factStates), [text, factStates]);
  const malformed = useMemo(() => malformedCitations(text), [text]);

  if (editing) {
    return (
      <div className="letter letter--editing">
        <label className="field__label" htmlFor="letter-edit">
          Edit the letter. Keep each claim&apos;s [F#] tag, one fact per tag (a line with none needs a reason to approve): the approval covers
          exactly this text.
        </label>
        <textarea
          id="letter-edit"
          className="textarea letter__editor"
          value={text}
          onChange={(e) => onChange(e.target.value)}
          spellCheck
        />
        {broken.length > 0 ? (
          <p className="field__error" role="alert">
            {broken.join(", ")} {broken.length === 1 ? "does" : "do"} not name a verified fact. The
            letter cannot be approved until every tag does.
          </p>
        ) : null}
        {malformed.length > 0 ? (
          <p className="field__error" role="alert">
            {malformed.join(", ")} {malformed.length === 1 ? "is" : "are"} not written as a
            citation. Use one fact per tag, like [F1][F2].
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div className="letter">
      {parts.map((part, i) => {
        if (part.kind === "text") return <span key={i}>{part.text}</span>;
        if (part.kind === "malformed") {
          return (
            <span key={i} className="cite-raw" title="Not a citation: use one fact per tag, like [F1][F2]">
              <span className="visually-hidden">Malformed citation: </span>
              {part.text}
            </span>
          );
        }
        const state = factStates[part.factId];
        const isBroken = state !== "verified";
        const cls = [
          "cite",
          part.factId === selected ? "cite--selected" : "",
          isBroken ? "cite--broken" : viewed.has(part.factId) ? "cite--viewed" : "",
        ];
        return (
          <button
            key={i}
            type="button"
            className={cls.filter(Boolean).join(" ")}
            data-fact={part.factId}
            aria-pressed={part.factId === selected}
            aria-label={
              isBroken
                ? `Citation ${part.factId}: not verified`
                : `Citation ${part.factId}: show the source`
            }
            title={isBroken ? "This citation does not match its source" : undefined}
            onClick={() => onSelect(part.factId)}
          >
            {part.factId.slice(1)}
          </button>
        );
      })}
    </div>
  );
}
