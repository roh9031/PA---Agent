import type { ReactNode } from "react";

import type { Tone } from "@/lib/status";

export function Notice({
  tone = "info",
  title,
  items,
  children,
  role,
}: {
  tone?: Tone;
  title?: string;
  items?: string[];
  children?: ReactNode;
  role?: "alert" | "status";
}) {
  const cls = `notice${tone === "info" || tone === "neutral" ? "" : ` notice--${tone}`}`;
  return (
    <div className={cls} role={role}>
      {title ? <span className="notice__title">{title} </span> : null}
      {children}
      {items && items.length > 0 ? (
        <ul>
          {items.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
