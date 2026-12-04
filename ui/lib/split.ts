"use client";

import { useCallback, useEffect, useState } from "react";

const KEY = "pa-review.split";
export const SPLIT_DEFAULT = 44; // the letter pane's share of the width, in percent
export const SPLIT_MIN = 25;
export const SPLIT_MAX = 70;

export function clampSplit(value: number): number {
  if (!Number.isFinite(value)) return SPLIT_DEFAULT;
  return Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, Math.round(value * 10) / 10));
}

/** The letter / source split, kept in this browser so the review screen opens the way it was left. */
export function useSplit(): [number, (next: number) => void] {
  const [split, setSplit] = useState(SPLIT_DEFAULT);
  useEffect(() => {
    const saved = Number(window.localStorage.getItem(KEY));
    if (saved) setSplit(clampSplit(saved));
  }, []);
  const save = useCallback((next: number) => {
    const value = clampSplit(next);
    setSplit(value);
    window.localStorage.setItem(KEY, String(value));
  }, []);
  return [split, save];
}
