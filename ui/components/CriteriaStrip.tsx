import type { CSSProperties } from "react";

import type { Packet } from "@/lib/api";
import { CRITERIA, GATES, gateKey, RESULT } from "@/lib/status";

/** Gates and C1 to C10 in one row of equal cells. The word carries the result; colour repeats it. */
export function CriteriaStrip({ recommendation }: { recommendation: Packet["recommendation"] }) {
  const gates = Object.entries(recommendation.gates).map(([key, value]) => {
    const gate = GATES[gateKey(key)];
    return {
      code: gate?.label ?? gateKey(key).replaceAll("_", " "),
      title: gate?.rule ?? `Gate: ${gateKey(key).replaceAll("_", " ")}`,
      value,
      gate: true,
    };
  });
  const criteria = Object.entries(recommendation.criteria_results)
    .sort(([a], [b]) => Number(a.slice(1)) - Number(b.slice(1)))
    .map(([key, value]) => ({ code: key, title: CRITERIA[key] ?? key, value, gate: false }));
  const cells = [...gates, ...criteria];
  // one row whatever the number of gates (the policy has three, the demo fixtures two)
  const style = { "--cells": cells.length } as CSSProperties;
  return (
    <ol className="criteria" aria-label="Gates and criteria" style={style}>
      {cells.map((c, i) => {
        // a NOT_MET gate is a hard stop, so it reads as "no"; an insufficient gate leads to
        // NEEDS_INFO and keeps its amber; an unmet criterion is just not the pathway
        const failedGate = c.gate && c.value === "NOT_MET";
        const result = RESULT[c.value] ?? { label: c.value, tone: "neutral" as const };
        const tone = failedGate ? "no" : result.tone;
        const start = i === gates.length && gates.length > 0 ? " criteria__cell--start" : "";
        return (
          <li key={c.code} className={`criteria__cell criteria__cell--${tone}${start}`} title={c.title}>
            <span className="criteria__code">{c.code}</span>
            <span className="criteria__result">{result.label}</span>
            <span className="visually-hidden">: {c.title}</span>
          </li>
        );
      })}
    </ol>
  );
}
