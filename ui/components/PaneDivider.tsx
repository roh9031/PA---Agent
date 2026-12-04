"use client";

import { useRef, type KeyboardEvent, type PointerEvent, type RefObject } from "react";

import { PANES, type SplitSpec } from "@/lib/split";

const STEP = 2; // percent per arrow key press

/** A draggable rule between two regions. "vertical" splits left / right (drag sideways, Left /
 *  Right keys); "horizontal" splits top / bottom (drag up or down, Up / Down keys). Home / End
 *  jump to the limits; Enter or a double-click goes back to the default. */
export function PaneDivider({ value, onChange, container, spec = PANES,
  orientation = "vertical", label = "Resize the letter and source panes" }: {
  value: number;
  onChange: (next: number) => void;
  container: RefObject<HTMLElement | null>;
  spec?: SplitSpec;
  orientation?: "vertical" | "horizontal";
  label?: string;
}) {
  const dragging = useRef(false);
  const vertical = orientation === "vertical";

  const toPercent = (clientX: number, clientY: number) => {
    const box = container.current?.getBoundingClientRect();
    const size = box ? (vertical ? box.width : box.height) : 0;
    if (!box || size === 0) return value;
    return (((vertical ? clientX - box.left : clientY - box.top)) / size) * 100;
  };

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    dragging.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    document.body.classList.add(vertical ? "is-resizing" : "is-resizing-rows");
    e.preventDefault();
  };
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (dragging.current) onChange(toPercent(e.clientX, e.clientY));
  };
  const stop = (e: PointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    dragging.current = false;
    e.currentTarget.releasePointerCapture(e.pointerId);
    document.body.classList.remove("is-resizing", "is-resizing-rows");
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const [less, more] = vertical ? ["ArrowLeft", "ArrowRight"] : ["ArrowUp", "ArrowDown"];
    const moves: Record<string, number> = {
      [less]: value - STEP, [more]: value + STEP, Home: spec.min, End: spec.max,
    };
    if (e.key in moves) {
      e.preventDefault();
      onChange(moves[e.key]!);
    } else if (e.key === "Enter") {
      e.preventDefault();
      onChange(spec.initial);
    }
  };

  return (
    <div
      className={vertical ? "pane-divider" : "pane-divider pane-divider--rows"}
      role="separator"
      aria-orientation={orientation}
      aria-label={label}
      aria-valuemin={spec.min}
      aria-valuemax={spec.max}
      aria-valuenow={Math.round(value)}
      tabIndex={0}
      title="Drag to resize. Double-click to reset."
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stop}
      onPointerCancel={stop}
      onDoubleClick={() => onChange(spec.initial)}
      onKeyDown={onKeyDown}
    />
  );
}
