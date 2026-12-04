// Typed client for the nurse API (api/app.py). The shapes follow schemas/review_packet.schema.json.

export const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Summary = {
  case_id: string;
  status: string;
  revision: number;
  received_at: string;
  updated_at: string;
  decision: string | null;
  denial_reason: string | null;
  flags: string[];
  cpt: string | null;
  order_description: string | null;
  ordered_on: string | null;
  orderer: string | null;
  patient: { id?: string | null; name?: string | null; birth_date?: string | null; gender?: string | null };
  integrity_ok: boolean | null;
  produced_by: string | null;
  reviewer: string | null;
  payer_status: string | null;
  pre_auth_ref: string | null;
};

/** A quote from a note: documents[doc_id].text.slice(char_start, char_end). */
export type NoteSource = { kind?: "note"; doc_id: string; char_start: number; char_end: number };
/** Structured FHIR evidence (a lab, a vital, an order): no note, the quote is rendered by code. */
export type ResourceSource = { kind: "resource"; resource_id: string; path: string };

export type Fact = {
  fact_id: string;
  type: string;
  value: Record<string, unknown>;
  source: NoteSource | ResourceSource;
  quote: string;
};
export type NoteFact = Fact & { source: NoteSource };
export type ResourceFact = Fact & { source: ResourceSource };

export const isResourceFact = (f: Fact): f is ResourceFact => f.source.kind === "resource";
export const isNoteFact = (f: Fact): f is NoteFact => f.source.kind !== "resource";

export type SourceDoc = {
  doc_id: string; title: string; date?: string; author?: string; text: string; text_sha256: string;
};

export type EvidenceCoverage = {
  kind: string; status: "found" | "not_found" | "incomplete";
  fact_ids: string[]; searched: string[]; unread?: string[];
};

export type Packet = {
  case_id: string;
  produced_by?: { kind: string; detail?: string };
  patient: { id: string; name?: string; birth_date: string; gender: string };
  coverage: { id: string; payer_name: string; member_id: string };
  order: {
    service_request_id: string; cpt: string; description?: string;
    diagnosis_codes: string[]; authored_on: string; priority?: string;
  };
  orderer: { id: string; name: string; credential: string; specialty?: string };
  recommendation: {
    decision: string; denial_reason?: string | null;
    gates: Record<string, string>; criteria_results: Record<string, string>;
    flags?: string[]; rationale?: string[];
  };
  letter: { text: string };
  facts: Fact[];
  documents: SourceDoc[];
  evidence_coverage: EvidenceCoverage[];
  verification?: {
    deterministic?: { passed: boolean; checks?: { name: string; passed: boolean; detail?: string }[] } | null;
    llm?: { passed?: boolean | null; model?: string; notes?: string[] } | null;
  } | null;
};

export type Integrity = {
  ok: boolean;
  facts: Record<string, string>;
  cited: string[];
  malformed: string[];
  blocking: string[];
  warnings: string[];
  letter_sha256: string;
};

export type ReviewRecord = {
  action: string; reviewer: string; comment: string; at: string; revision: number;
  letter_text: string; letter_sha256: string; letter_edited: boolean; agent_decision: string;
};

export type Submission = {
  submission_id: string; status: string; final: boolean; review_actions: string[];
  pre_auth_ref: string | null; disposition: string | null; errors: string[]; last_updated: string | null;
};

export type Case = {
  case_id: string;
  status: string;
  revision: number;
  received_at: string;
  updated_at: string;
  packet: Packet | null;
  integrity: Integrity | null;
  review: ReviewRecord | null;
  submission: Submission | null;
  summary: Summary;
};

export type AuditEvent = { at: string; action: string; [key: string]: unknown };

export type ReviewAction = "approve" | "return" | "request_info" | "escalate";

export class ApiError extends Error {
  code: string;
  status: number;
  problems: string[];
  constructor(code: string, status: number, problems: string[]) {
    super(problems[0] ?? code);
    this.code = code;
    this.status = status;
    this.problems = problems;
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      cache: "no-store",
    });
  } catch {
    throw new ApiError("unreachable", 0, [`The review service at ${API_BASE} did not answer.`]);
  }
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const b = (body ?? {}) as { error?: string; problems?: string[]; detail?: unknown };
    const problems = b.problems?.length ? b.problems : [`The request failed (HTTP ${res.status}).`];
    throw new ApiError(b.error ?? "error", res.status, problems);
  }
  return body as T;
}

export const api = {
  cases: () => call<Summary[]>("/cases"),
  getCase: (id: string) => call<Case>(`/cases/${encodeURIComponent(id)}`),
  /** `revision` is the packet revision on screen: the API refuses a decision on a replaced packet. */
  review: (
    id: string,
    body: { action: ReviewAction; reviewer: string; comment: string; revision: number; letter_text?: string },
  ) =>
    call<Case>(`/cases/${encodeURIComponent(id)}/review`, { method: "POST", body: JSON.stringify(body) }),
  submit: (id: string) => call<Case>(`/cases/${encodeURIComponent(id)}/submit`, { method: "POST" }),
  refresh: (id: string) =>
    call<Case>(`/cases/${encodeURIComponent(id)}/submission/refresh`, { method: "POST" }),
  audit: (id: string) => call<AuditEvent[]>(`/cases/${encodeURIComponent(id)}/audit`),
};
