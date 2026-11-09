import type { Tone } from "@/lib/status";

export function Status({ tone, children, strong }: { tone: Tone; children: React.ReactNode; strong?: boolean }) {
  const cls = ["status", tone !== "neutral" ? `status--${tone}` : "", strong ? "status--strong" : ""];
  return <span className={cls.filter(Boolean).join(" ")}>{children}</span>;
}
