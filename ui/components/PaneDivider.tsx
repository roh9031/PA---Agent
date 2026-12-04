"use client";

import { useRef, type KeyboardEvent, type PointerEvent, type RefObject } from "react";

import { SPLIT_DEFAULT, SPLIT_MAX, SPLIT_MIN } from "@/lib/split";

const STEP = 2; // percent per arrow key press

/** The draggable rule between the letter and the source pane. Drag it, use the arrow keys when it
 *  has focus, or double-click it to go back to the default split. */
export function PaneDivider({ split, onChange, container }: {
  split: number;
  onChange: (next: number) => void;
  container: RefObject<HTMLElement | null>;
}) {
  const dragging = useRef(false);

  const toPercent = (clientX: number) => {
    const box = container.current?.getBoundingClientRect();
    if (!box || box.width === 0) return split;
    return ((clientX - box.left) / box.width) * 100;
  };

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    dragging.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    document.body.classList.add("is-resizing");
    e.preventDefault();
  };
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (dragging.current) onChange(toPercent(e.clientX));
  };
  const stop = (e: PointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    dragging.current = false;
    e.currentTarget.releasePointerCapture(e.pointerId);
    document.body.classList.remove("is-resizing");
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const moves: Record<string, number> = {
      ArrowLeft: split - STEP, ArrowRight: split + STEP, Home: SPLIT_MIN, End: SPLIT_MAX,
    };
    if (e.key in moves) {
      e.preventDefault();
      onChange(moves[e.key]!);
    } else if (e.key === "Enter") {
      e.preventDefault();
      onChange(SPLIT_DEFAULT);
    }
  };

  return (
    <div
      className="pane-divider"
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the letter and source panes"
      aria-valuemin={SPLIT_MIN}
      aria-valuemax={SPLIT_MAX}
      aria-valuenow={Math.round(split)}
      tabIndex={0}
      title="Drag to resize. Double-click to reset."
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stop}
      onPointerCancel={stop}
      onDoubleClick={() => onChange(SPLIT_DEFAULT)}
      onKeyDown={onKeyDown}
    />
  );
}
