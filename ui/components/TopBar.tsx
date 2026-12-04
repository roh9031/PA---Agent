"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useReviewer } from "@/lib/reviewer";

export function TopBar() {
  const path = usePathname();
  const [reviewer, setReviewer] = useReviewer();
  return (
    <header className="topbar">
      <Link href="/" className="topbar__name">
        Prior Authorization Review
      </Link>
      <nav className="topbar__nav" aria-label="Main">
        <Link href="/" aria-current={path === "/" ? "page" : undefined}>
          Queue
        </Link>
      </nav>
      <div className="topbar__who">
        <label htmlFor="reviewer">Reviewing as</label>
        <input
          id="reviewer"
          className="input topbar__input"
          value={reviewer}
          onChange={(e) => setReviewer(e.target.value)}
          placeholder="Your name"
          autoComplete="name"
        />
      </div>
    </header>
  );
}
