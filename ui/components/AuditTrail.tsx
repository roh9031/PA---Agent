import type { AuditEvent } from "@/lib/api";
import { moment } from "@/lib/format";

const WORDS: Record<string, string> = {
  case_received: "Order registered",
  packet_received: "Packet delivered by the agent",
  review_approve: "Approved for submission",
  review_return: "Returned to the agent",
  review_request_info: "Information requested",
  review_escalate: "Escalated to a physician reviewer",
  review_refused: "A decision was refused",
  submission_sent: "Request sent to the payer",
  submission_result: "Payer answered",
  submission_refused: "Submission refused",
  submission_failed: "Payer could not be reached",
  case_submitted: "Case marked as submitted",
  submission_refreshed: "Payer status checked",
};

export function AuditTrail({ events }: { events: AuditEvent[] }) {
  if (events.length === 0) return <p className="faint">Nothing has been recorded for this case yet.</p>;
  return (
    <ol className="audit">
      {events.map((e, i) => {
        const who = (e.reviewer ?? e.approved_by ?? e.requested_by) as string | undefined;
        const detail = (e.payer_status ?? e.reason ?? (e.action === "submission_result" ? e.status : undefined)) as
          | string
          | undefined;
        return (
          <li key={i}>
            <span className="audit__at num">{moment(e.at)}</span>
            <span className="audit__what">{WORDS[e.action] ?? e.action.replaceAll("_", " ")}</span>
            <span className="audit__who">{[who, detail?.replaceAll("_", " ")].filter(Boolean).join(" · ")}</span>
          </li>
        );
      })}
    </ol>
  );
}
