"use client";

import { useCallback, useEffect, useState } from "react";

const KEY = "pa-review.reviewer";
const EVENT = "pa-review:reviewer";

/** The reviewer's name, kept in this browser until there is a login. Shared across components. */
export function useReviewer(): [string, (name: string) => void] {
  const [name, setName] = useState("");
  useEffect(() => {
    const read = () => setName(window.localStorage.getItem(KEY) ?? "");
    read();
    window.addEventListener(EVENT, read);
    window.addEventListener("storage", read);
    return () => {
      window.removeEventListener(EVENT, read);
      window.removeEventListener("storage", read);
    };
  }, []);
  const save = useCallback((next: string) => {
    window.localStorage.setItem(KEY, next);
    window.dispatchEvent(new Event(EVENT));
  }, []);
  return [name, save];
}
