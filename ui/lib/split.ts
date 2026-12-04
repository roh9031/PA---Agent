"use client";

import { useCallback, useEffect, useState } from "react";

/** A resizable split: its default, its limits (percent) and where the browser keeps it. */
export type SplitSpec = { key: string; initial: number; min: number; max: number };

/** Letter pane's share of the review screen's width. */
export const PANES: SplitSpec = { key: "pa-review.split", initial: 44, min: 25, max: 70 };
/** Document list's share of the source pane's height; the note text gets the rest. */
export const DOCLIST: SplitSpec = { key: "pa-review.doclist", initial: 25, min: 8, max: 60 };

export function clampTo(spec: SplitSpec, value: number): number {
  if (!Number.isFinite(value)) return spec.initial;
  return Math.min(spec.max, Math.max(spec.min, Math.round(value * 10) / 10));
}

/** Browser storage can be blocked (private mode, a policy): then the split is just not kept. */
export function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStored(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // not kept; the page works the same
  }
}

/** A split kept in this browser, so the review screen opens the way it was left. */
export function useStoredSplit(spec: SplitSpec): [number, (next: number) => void] {
  const [value, setValue] = useState(spec.initial);
  useEffect(() => {
    const saved = Number(readStored(spec.key));
    if (saved) setValue(clampTo(spec, saved));
  }, [spec]);
  const save = useCallback((next: number) => {
    const clamped = clampTo(spec, next);
    setValue(clamped);
    writeStored(spec.key, String(clamped));
  }, [spec]);
  return [value, save];
}

export const useSplit = () => useStoredSplit(PANES);
