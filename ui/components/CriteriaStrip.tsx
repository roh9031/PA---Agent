import type { Packet } from "@/lib/api";
import { CRITERIA, RESULT } from "@/lib/status";

const GATES: Record<string, string> = { age: "Age", orderer: "Orderer" };

/** Gates and C1 to C10 in one row of equal cells. The word carries the result; colour repeats it. */
export function CriteriaStrip({ recommendation }: { recommendation: Packet["recommendation"] }) {
  const cells = [
    ...Object.entries(recommendation.gates).map(([key, value]) => ({
      code: GATES[key] ?? key,
      title: key === "age" ? "Gate: member is 13 or older" : "Gate: ordered by an M.D. or D.O.",
      value,
      gate: true,
    })),
    ...Object.entries(recommendation.criteria_results)
      .sort(([a], [b]) => Number(a.slice(1)) - Number(b.slice(1)))
      .map(([key, value]) => ({ code: key, title: CRITERIA[key] ?? key, value, gate: false })),
  ];
  return (
    <ol className="criteria" aria-label="Gates and criteria">
      {cells.map((c) => {
        // a failed gate is a hard stop, so it reads as "no"; an unmet criterion is just not the pathway
        const failedGate = c.gate && c.value !== "MET";
        const result = RESULT[c.value] ?? { label: c.value, tone: "neutral" as const };
        const tone = failedGate ? "no" : result.tone;
        return (
          <li key={c.code} className={`criteria__cell criteria__cell--${tone}`} title={c.title}>
            <span className="criteria__code">{c.code}</span>
            <span className="criteria__result">{result.label}</span>
            <span className="visually-hidden">: {c.title}</span>
          </li>
        );
      })}
    </ol>
  );
}
