// Words and tones for every status the API reports. Tone picks the colour token; the word is
// always shown, so colour never carries meaning alone.

export type Tone = "ok" | "no" | "wait" | "info" | "neutral";

export const CASE_STATUS: Record<string, { label: string; tone: Tone }> = {
  received: { label: "Waiting for the agent", tone: "neutral" },
  in_review: { label: "To review", tone: "info" },
  blocked: { label: "Blocked: citations failed", tone: "no" },
  approved: { label: "Approved, not sent", tone: "ok" },
  returned: { label: "Returned to agent", tone: "wait" },
  needs_info: { label: "Information requested", tone: "wait" },
  escalated: { label: "With physician reviewer", tone: "wait" },
  payer_pended: { label: "Payer: pended", tone: "info" },
  payer_approved: { label: "Payer: certified", tone: "ok" },
  payer_denied: { label: "Payer: not certified", tone: "no" },
  payer_error: { label: "Payer: rejected", tone: "no" },
};

export const DECISION: Record<string, { label: string; tone: Tone }> = {
  APPROVED: { label: "Criteria met", tone: "ok" },
  DENIED: { label: "Criteria not met", tone: "no" },
  NEEDS_INFO: { label: "Needs information", tone: "wait" },
};

export const RESULT: Record<string, { label: string; tone: Tone }> = {
  MET: { label: "Met", tone: "ok" },
  NOT_MET: { label: "Not met", tone: "neutral" },
  INSUFFICIENT_EVIDENCE: { label: "Insufficient", tone: "wait" },
};

export const DENIAL_REASON: Record<string, string> = {
  administrative_orderer_not_eligible: "Ordering provider is not an M.D. or D.O.",
  administrative_age_not_eligible: "Member is under 13",
  criteria_not_met: "No criterion is met",
};

export const CRITERIA: Record<string, string> = {
  C1: "Failed 6 weeks of conservative care",
  C2: "Objective neurological deficit",
  C3: "Suspected malignancy",
  C4: "Immunosuppression or inflammatory process",
  C5: "Significant trauma, last 3 months",
  C6: "Suspected spinal infection",
  C7: "Prior lumbar surgery",
  C8: "Spondylolysis or spondylolisthesis",
  C9: "Spinal stenosis with claudication",
  C10: "Cyst, mass, Schmorl's node or Paget's",
};

/** Gates, keyed by the policy's gate id without its number ("G2_orderer" and "orderer" both name
 * the orderer gate): a short label for the strip and the rule it checks. */
export const GATES: Record<string, { label: string; rule: string }> = {
  age: { label: "Age", rule: "Gate: member is 13 or older" },
  orderer: { label: "Orderer", rule: "Gate: ordered by an M.D. or D.O. managing the patient" },
  low_back_pain: { label: "Back pain", rule: "Gate: the request is for low back pain" },
};

export function gateKey(key: string): string {
  return key.replace(/^G\d+_/, "");
}

export type QueueTab = "review" | "waiting" | "payer" | "closed" | "all";

export const QUEUE_TABS: { id: QueueTab; label: string; statuses: string[] | null; empty: string }[] = [
  { id: "review", label: "To review", statuses: ["in_review", "blocked", "approved"],
    empty: "Nothing to review. Cases appear here when the agent delivers a packet." },
  { id: "waiting", label: "Waiting", statuses: ["received", "returned", "needs_info", "escalated"],
    empty: "Nothing is waiting on the agent, the clinic or a physician reviewer." },
  { id: "payer", label: "With payer", statuses: ["payer_pended"],
    empty: "No requests are pended with the payer." },
  { id: "closed", label: "Closed", statuses: ["payer_approved", "payer_denied", "payer_error"],
    empty: "No requests have a final answer from the payer yet." },
  { id: "all", label: "All", statuses: null, empty: "There are no cases." },
];

export function describeFlag(flag: string): string {
  if (flag === "letter_not_verified") {
    return "The letter did not pass the agent's verifiers: check every sentence";
  }
  if (flag.startsWith("conflicting_evidence:")) {
    const what = flag.split(":")[1] ?? "";
    const words: Record<string, string> = {
      onset_days_before_request: "symptom onset",
      rehab_visit_count: "number of rehab visits",
      rehab_visits_unquantified: "rehab visits not counted",
      medication_outcome: "response to a medication",
      finding_present: "an exam finding",
    };
    return `Notes disagree on ${words[what] ?? what.replaceAll("_", " ")}`;
  }
  return flag.replaceAll("_", " ");
}
