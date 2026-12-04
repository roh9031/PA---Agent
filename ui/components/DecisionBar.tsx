"use client";

import { useState } from "react";

import { Notice } from "@/components/Notice";
import { Status } from "@/components/Status";
import type { Case, ReviewAction } from "@/lib/api";
import { moment } from "@/lib/format";
import { CASE_STATUS, DECISION } from "@/lib/status";

const REVIEWABLE = new Set(["in_review", "needs_info", "escalated"]);

const FORMS: Record<ReviewAction, { title: string; prompt: string; confirm: string }> = {
  approve: {
    title: "Approve for submission",
    prompt: "Add a note if you want one on the record.",
    confirm: "Confirm approval",
  },
  return: {
    title: "Return to the agent",
    prompt: "Say what is wrong, so the next draft can fix it.",
    confirm: "Return to agent",
  },
  request_info: {
    title: "Request information",
    prompt: "Say which document or detail the clinic needs to supply.",
    confirm: "Request information",
  },
  escalate: {
    title: "Escalate to a physician reviewer",
    prompt: "Say what needs a clinical decision.",
    confirm: "Escalate",
  },
};

export function DecisionBar({
  data,
  reviewer,
  viewed,
  cited,
  letterEdited,
  letterBroken,
  uncitedEdits,
  busy,
  problems,
  onReview,
  onSubmit,
  onRefresh,
}: {
  data: Case;
  reviewer: string;
  viewed: number;
  cited: number;
  letterEdited: boolean;
  letterBroken: boolean;
  uncitedEdits: number;
  busy: boolean;
  problems: string[];
  onReview: (action: ReviewAction, comment: string) => Promise<boolean>;
  onSubmit: () => void;
  onRefresh: () => void;
}) {
  const [mode, setMode] = useState<ReviewAction | null>(null);
  const [comment, setComment] = useState("");
  const packet = data.packet;
  const status = CASE_STATUS[data.status] ?? { label: data.status, tone: "neutral" as const };
  const agentDecision = packet?.recommendation.decision ?? "";
  const override = agentDecision !== "APPROVED";
  const named = reviewer.trim().length > 0;

  const open = (next: ReviewAction) => {
    setComment("");
    setMode(next);
  };

  const errors =
    problems.length > 0 ? (
      <Notice tone="no" title="That did not go through." items={problems} role="alert" />
    ) : null;

  // --- a decision is being written ---------------------------------------------------------
  if (mode && REVIEWABLE.has(data.status)) {
    const form = FORMS[mode];
    const uncited = mode === "approve" ? uncitedEdits : 0;
    const needsReason = mode !== "approve" || override || uncited > 0;
    const blockedByLetter = mode === "approve" && letterBroken;
    return (
      <footer className="decision decision--open">
        {errors}
        <form
          className="decision__form"
          onSubmit={async (e) => {
            e.preventDefault();
            if (await onReview(mode, comment)) setMode(null);
          }}
        >
          <div className="decision__formtext">
            <span className="decision__title">{form.title}</span>
            <span className="meta">
              {mode === "approve"
                ? `As ${reviewer.trim()}. The approval covers the letter exactly as shown${
                    letterEdited ? ", including your edits" : ""
                  }.`
                : `As ${reviewer.trim()}.`}{" "}
              {mode === "approve" && override
                ? `The agent did not recommend approval (${DECISION[agentDecision]?.label ?? agentDecision}), so a reason is required.`
                : uncited > 0
                  ? `${uncited} edited line${uncited > 1 ? "s" : ""} of the letter cite${uncited > 1 ? "" : "s"} no fact and would reach the payer unchecked, so a reason is required.`
                  : form.prompt}
            </span>
          </div>
          <label className="visually-hidden" htmlFor="decision-comment">
            {needsReason ? "Reason" : "Note (optional)"}
          </label>
          <textarea
            id="decision-comment"
            className="textarea decision__comment"
            rows={2}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            placeholder={needsReason ? "Reason (required)" : "Note (optional)"}
            autoFocus
          />
          <div className="decision__actions">
            <button type="button" className="btn" onClick={() => setMode(null)} disabled={busy}>
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn--primary"
              disabled={busy || blockedByLetter || (needsReason && comment.trim().length === 0)}
            >
              {busy ? "Saving" : form.confirm}
            </button>
          </div>
        </form>
      </footer>
    );
  }

  // --- waiting for the nurse's decision ----------------------------------------------------
  if (REVIEWABLE.has(data.status)) {
    return (
      <footer className="decision">
        {errors}
        <div className="decision__row">
          <div className="decision__state">
            <span className="num">
              <strong>{viewed}</strong> of {cited} citations checked
            </span>
            {data.status !== "in_review" && data.review ? (
              <span className="meta">
                {status.label} by {data.review.reviewer}: {data.review.comment}
              </span>
            ) : (
              <span className="faint">Press N for the next citation, P for the previous one.</span>
            )}
          </div>
          <div className="decision__actions">
            {!named ? <span className="decision__hint">Enter your name at the top right to decide.</span> : null}
            {letterBroken ? <span className="decision__hint">Fix the letter&apos;s citations to approve.</span> : null}
            <button type="button" className="btn" disabled={!named || busy} onClick={() => open("return")}>
              Return to agent
            </button>
            <button type="button" className="btn" disabled={!named || busy} onClick={() => open("request_info")}>
              Request information
            </button>
            <button type="button" className="btn" disabled={!named || busy} onClick={() => open("escalate")}>
              Escalate to physician
            </button>
            <button
              type="button"
              className="btn btn--primary"
              disabled={!named || busy || letterBroken}
              onClick={() => open("approve")}
            >
              Approve for submission
            </button>
          </div>
        </div>
      </footer>
    );
  }

  // --- decided: submission and payer state -------------------------------------------------
  const sub = data.submission;
  return (
    <footer className="decision">
      {errors}
      <div className="decision__row">
        <div className="decision__state">
          <Status tone={status.tone} strong>
            {status.label}
          </Status>
          <span className="meta">
            {data.status === "blocked"
              ? "This packet cannot be approved. The agent has to deliver a corrected one."
              : data.status === "received"
                ? "The agent has not delivered a packet yet."
                : data.review
                  ? `${data.review.action === "approve" ? "Approved" : "Decided"} by ${data.review.reviewer}, ${moment(data.review.at)}${
                      data.review.comment ? `: ${data.review.comment}` : ""
                    }`
                  : ""}
          </span>
          {sub?.pre_auth_ref ? (
            <span>
              Authorization <span className="mono">{sub.pre_auth_ref}</span>
            </span>
          ) : null}
          {sub && sub.errors.length > 0 ? <span className="decision__bad">{sub.errors.join(" ")}</span> : null}
          {sub && !sub.pre_auth_ref && sub.errors.length === 0 && sub.disposition ? (
            <span className="meta">{sub.disposition}</span>
          ) : null}
        </div>
        <div className="decision__actions">
          {data.status === "approved" ? (
            <button type="button" className="btn btn--primary" disabled={busy} onClick={onSubmit}>
              {busy ? "Sending" : "Send to payer"}
            </button>
          ) : null}
          {data.status === "payer_pended" ? (
            <button type="button" className="btn btn--primary" disabled={busy} onClick={onRefresh}>
              {busy ? "Checking" : "Check payer status"}
            </button>
          ) : null}
        </div>
      </div>
    </footer>
  );
}
