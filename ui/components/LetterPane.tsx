"use client";

import { useMemo } from "react";

import { brokenCitations, parseLetter } from "@/lib/letter";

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

  if (editing) {
    return (
      <div className="letter letter--editing">
        <label className="field__label" htmlFor="letter-edit">
          Edit the letter. Keep each claim&apos;s [F#] tag: the approval covers exactly this text.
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
      </div>
    );
  }

  return (
    <div className="letter">
      {parts.map((part, i) => {
        if (part.kind === "text") return <span key={i}>{part.text}</span>;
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
