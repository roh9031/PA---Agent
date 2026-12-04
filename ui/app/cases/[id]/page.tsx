"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";

import { AuditTrail } from "@/components/AuditTrail";
import { CriteriaStrip } from "@/components/CriteriaStrip";
import { DecisionBar } from "@/components/DecisionBar";
import { LetterPane } from "@/components/LetterPane";
import { PaneDivider } from "@/components/PaneDivider";
import { Notice } from "@/components/Notice";
import { SourcePane } from "@/components/SourcePane";
import { Status } from "@/components/Status";
import { api, ApiError, API_BASE, isNoteFact, type AuditEvent, type Case, type ReviewAction } from "@/lib/api";
import { day, member } from "@/lib/format";
import { brokenCitations, citedIds, malformedCitations, uncitedEdits } from "@/lib/letter";
import { useReviewer } from "@/lib/reviewer";
import { useSplit } from "@/lib/split";
import { CASE_STATUS, DECISION, DENIAL_REASON, describeFlag } from "@/lib/status";

const REVIEWABLE = new Set(["in_review", "needs_info", "escalated"]);

export default function ReviewPage() {
  const params = useParams<{ id: string }>();
  const caseId = decodeURIComponent(params.id);
  const [reviewer] = useReviewer();

  const [data, setData] = useState<Case | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  const [selected, setSelected] = useState<string | null>(null);
  const [viewed, setViewed] = useState<Set<string>>(new Set());
  const [docId, setDocId] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null); // the nurse's edited letter, if any
  const [editing, setEditing] = useState(false);
  const [panel, setPanel] = useState<"reasoning" | "history" | null>(null);
  const [audit, setAudit] = useState<AuditEvent[] | null>(null);
  const [pane, setPane] = useState<"letter" | "source">("letter");
  const [split, setSplit] = useSplit();
  const panesRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    api
      .getCase(caseId)
      .then((c) => live && setData(c))
      .catch((e: ApiError) => live && setLoadError(e));
    return () => {
      live = false;
    };
  }, [caseId]);

  useEffect(() => {
    if (panel !== "history") return;
    let live = true;
    api
      .audit(caseId)
      .then((events) => live && setAudit(events))
      .catch(() => live && setAudit([]));
    return () => {
      live = false;
    };
  }, [panel, caseId, data?.updated_at]);

  const packet = data?.packet ?? null;
  const reviewable = data ? REVIEWABLE.has(data.status) : false;
  const original = data?.review?.letter_text ?? packet?.letter.text ?? "";
  const letter = draft ?? original;
  const factStates = useMemo(() => data?.integrity?.facts ?? {}, [data]);
  const cited = useMemo(() => citedIds(letter), [letter]);
  const broken = useMemo(() => brokenCitations(letter, factStates), [letter, factStates]);
  const malformed = useMemo(() => malformedCitations(letter), [letter]);

  const select = useCallback(
    (factId: string) => {
      setSelected(factId);
      setViewed((prev) => (prev.has(factId) ? prev : new Set(prev).add(factId)));
      const fact = packet?.facts.find((f) => f.fact_id === factId);
      if (fact && isNoteFact(fact)) setDocId(fact.source.doc_id); // a structured record has no note
      setPane("source");
    },
    [packet],
  );

  // N and P step through the letter's citations, the nurse's main loop
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable)) return;
      if (e.metaKey || e.ctrlKey || e.altKey || cited.length === 0) return;
      const key = e.key.toLowerCase();
      if (key !== "n" && key !== "p") return;
      e.preventDefault();
      const at = selected ? cited.indexOf(selected) : -1;
      const next = key === "n" ? Math.min(at + 1, cited.length - 1) : Math.max(at - 1, 0);
      const id = cited[next];
      if (!id) return;
      select(id);
      document.querySelector<HTMLElement>(`.cite[data-fact="${id}"]`)?.scrollIntoView({ block: "nearest" });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cited, selected, select]);

  // The agent delivered a new packet while this one was on screen, so the decision was refused.
  // Show the new letter and start the check over: nothing she looked at is the letter any more.
  const reloadAfterStale = async (refusal: ApiError) => {
    const seen = data?.revision;
    const hadEdits = draft !== null && draft !== original;
    try {
      const fresh = await api.getCase(caseId);
      setData(fresh);
      setDraft(null);
      setEditing(false);
      setSelected(null);
      setViewed(new Set());
      setDocId(null);
      setProblems([
        `The agent delivered a new letter (revision ${fresh.revision}) while you were reviewing revision ${seen}. ` +
          "Nothing was recorded. The new letter is shown now: check it before deciding." +
          (hadEdits ? " Your edits to the earlier letter were not kept." : ""),
      ]);
    } catch {
      setProblems(refusal.problems);
    }
  };

  const run = async (work: () => Promise<Case>): Promise<boolean> => {
    setBusy(true);
    setProblems([]);
    try {
      setData(await work());
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.code === "stale_revision") await reloadAfterStale(e);
      else setProblems(e instanceof ApiError ? e.problems : ["Something went wrong. Try again."]);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const onReview = async (action: ReviewAction, comment: string) => {
    if (!data) return false;
    const edited = action === "approve" && draft !== null && draft !== original;
    const ok = await run(() =>
      api.review(caseId, {
        action,
        reviewer: reviewer.trim(),
        comment,
        revision: data.revision, // the packet on screen: a decision on a replaced one is refused
        ...(edited ? { letter_text: draft } : {}),
      }),
    );
    if (ok) {
      setDraft(null);
      setEditing(false);
    }
    return ok;
  };

  if (loadError) {
    return (
      <main className="page">
        <Notice tone="no" title="This case could not be loaded." role="alert">
          {loadError.code === "unreachable" ? (
            <>
              The review service at <span className="mono">{API_BASE}</span> did not answer.
            </>
          ) : loadError.status === 404 ? (
            <>There is no case {caseId}.</>
          ) : (
            loadError.problems.join(" ")
          )}{" "}
          <Link href="/">Back to the queue</Link>
        </Notice>
      </main>
    );
  }

  if (!data) {
    return (
      <main className="page" aria-busy="true">
        <p className="meta">Loading the case.</p>
      </main>
    );
  }

  const status = CASE_STATUS[data.status] ?? { label: data.status, tone: "neutral" as const };

  if (!packet) {
    return (
      <main className="page">
        <p className="mono">
          <Link href="/">Queue</Link> / {data.case_id}
        </p>
        <h1 className="case__title">Waiting for the agent</h1>
        <p className="meta">
          The order is registered, but the agent has not delivered a packet to review yet.
        </p>
      </main>
    );
  }

  const rec = packet.recommendation;
  const decision = DECISION[rec.decision] ?? { label: rec.decision, tone: "neutral" as const };
  const met = Object.entries(rec.criteria_results)
    .filter(([, v]) => v === "MET")
    .map(([k]) => k);
  const pipeline = packet.verification;
  const structuredCited = packet.facts.filter((f) => !isNoteFact(f) && cited.includes(f.fact_id)).length;

  return (
    <main className="review">
      <header className="case">
        <div className="case__top">
          <div>
            <p className="mono case__crumb">
              <Link href="/">Queue</Link> / {data.case_id}
              {data.revision > 1 ? ` / revision ${data.revision}` : ""}
            </p>
            <h1 className="case__title">{packet.order.description ?? `CPT ${packet.order.cpt}`}</h1>
          </div>
          <div className="case__aside">
            <div className="case__toggles">
              <button
                type="button"
                className="btn btn--quiet btn--small"
                aria-expanded={panel === "reasoning"}
                onClick={() => setPanel(panel === "reasoning" ? null : "reasoning")}
              >
                {panel === "reasoning" ? "Hide reasoning" : "Show reasoning"}
              </button>
              <button
                type="button"
                className="btn btn--quiet btn--small"
                aria-expanded={panel === "history"}
                onClick={() => setPanel(panel === "history" ? null : "history")}
              >
                {panel === "history" ? "Hide history" : "Show history"}
              </button>
            </div>
            <Status tone={status.tone} strong>
              {status.label}
            </Status>
          </div>
        </div>

        <dl className="case__facts">
          <div>
            <dt>CPT</dt>
            <dd className="mono">{packet.order.cpt}</dd>
          </div>
          <div>
            <dt>Diagnosis</dt>
            <dd className="mono">{packet.order.diagnosis_codes.join(", ")}</dd>
          </div>
          <div>
            <dt>Member</dt>
            <dd>{member(packet.patient, packet.order.authored_on)}</dd>
          </div>
          <div>
            <dt>Plan</dt>
            <dd>{packet.coverage.payer_name}</dd>
          </div>
          <div>
            <dt>Ordered</dt>
            <dd>
              {day(packet.order.authored_on)} by {packet.orderer.name}, {packet.orderer.credential}
              {packet.orderer.specialty ? ` (${packet.orderer.specialty})` : ""}
            </dd>
          </div>
        </dl>

        <div className="case__agent">
          <div className={`case__verdict case__verdict--${decision.tone}`}>
            <span className="label">The agent recommends</span>
            <Status tone={decision.tone} strong>
              {decision.label}
              {rec.decision === "APPROVED" && met.length > 0 ? ` (${met.join(", ")})` : ""}
            </Status>
            {rec.denial_reason ? <span className="meta">{DENIAL_REASON[rec.denial_reason] ?? rec.denial_reason}</span> : null}
            <span className="faint">A recommendation, not a determination.</span>
          </div>
          <CriteriaStrip recommendation={rec} />
        </div>

        {(rec.flags ?? []).length > 0 ? (
          <Notice tone="wait" title="Check before deciding:">
            {(rec.flags ?? []).map(describeFlag).join(". ")}.
          </Notice>
        ) : null}
        {data.integrity && !data.integrity.ok ? (
          <Notice tone="no" title="This letter cannot be approved as written." items={data.integrity.blocking} role="alert" />
        ) : null}
        {data.integrity && data.integrity.warnings.length > 0 ? (
          <Notice tone="wait" title="Not everything could be checked." items={data.integrity.warnings} />
        ) : null}
        {packet.produced_by?.kind === "demo_fixture" ? (
          <Notice>
            <span className="notice__title">Demo case.</span> Built from a development case&apos;s notes and
            answer labels to exercise this screen. It is not output from the agent.
          </Notice>
        ) : null}

        {panel === "reasoning" ? (
          <section className="case__panel" aria-label="Reasoning">
            <ol className="reasons">
              {(rec.rationale ?? []).map((line, i) => (
                <li key={i}>{line}</li>
              ))}
              {(rec.rationale ?? []).length === 0 ? <li className="faint">The agent gave no reasoning.</li> : null}
            </ol>
            <p className="meta">
              Pipeline checks: deterministic{" "}
              {pipeline?.deterministic ? (pipeline.deterministic.passed ? "passed" : "failed") : "not reported"}
              ; verifier model{" "}
              {pipeline?.llm ? (pipeline.llm.passed == null ? "not run" : pipeline.llm.passed ? "passed" : "failed") : "not reported"}
              . This screen re-checked every quote itself: {Object.values(factStates).filter((s) => s === "verified").length} of{" "}
              {Object.keys(factStates).length} match their source.
            </p>
          </section>
        ) : null}
        {panel === "history" ? (
          <section className="case__panel" aria-label="History">
            {audit === null ? <p className="meta">Loading the history.</p> : <AuditTrail events={audit} />}
          </section>
        ) : null}
      </header>

      <div className="panes" data-show={pane} ref={panesRef}
        style={{ "--split": split } as CSSProperties}>
        <div className="panes__switch tabs" role="tablist" aria-label="Letter or source">
          <button role="tab" className="tab" aria-selected={pane === "letter"} onClick={() => setPane("letter")}>
            Letter
          </button>
          <button role="tab" className="tab" aria-selected={pane === "source"} onClick={() => setPane("source")}>
            Source notes
          </button>
        </div>

        <section className="pane pane--letter" aria-label="Letter">
          <div className="pane__head">
            <h2 className="label">Letter</h2>
            <span className="meta num">
              {cited.length} {cited.length === 1 ? "citation" : "citations"}{data.review?.letter_edited || (draft !== null && draft !== original) ? ", edited" : ""}
            </span>
            <span className="pane__spacer" />
            {reviewable ? (
              editing ? (
                <>
                  <button
                    type="button"
                    className="btn btn--quiet btn--small btn--danger"
                    onClick={() => {
                      setDraft(null);
                      setEditing(false);
                    }}
                  >
                    Discard edits
                  </button>
                  <button type="button" className="btn btn--small" onClick={() => setEditing(false)}>
                    Done editing
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="btn btn--quiet btn--small"
                  onClick={() => {
                    setDraft(letter);
                    setEditing(true);
                  }}
                >
                  Edit letter
                </button>
              )
            ) : null}
          </div>
          <div className="pane__body">
            <LetterPane
              text={letter}
              factStates={factStates}
              selected={selected}
              viewed={viewed}
              onSelect={select}
              editing={editing}
              onChange={setDraft}
            />
          </div>
        </section>

        <PaneDivider value={split} onChange={setSplit} container={panesRef} />

        <section className="pane pane--source" aria-label="Source notes">
          <div className="pane__head">
            <h2 className="label">Source notes</h2>
            <span className="meta num">
              {packet.documents.length} documents
              {structuredCited > 0 ? `, ${structuredCited} structured ${structuredCited === 1 ? "record" : "records"} cited` : ""}
            </span>
          </div>
          <div className="pane__body pane__body--flush">
            <SourcePane
              documents={packet.documents}
              facts={packet.facts}
              citedIds={cited}
              factStates={factStates}
              selected={selected}
              docId={docId}
              onDoc={setDocId}
              onSelect={select}
            />
          </div>
        </section>
      </div>

      <DecisionBar
        key={data.revision /* a new packet closes any half-written decision */}
        data={data}
        reviewer={reviewer}
        viewed={cited.filter((id) => viewed.has(id)).length}
        cited={cited.length}
        letterEdited={draft !== null && draft !== original}
        uncitedEdits={draft !== null ? uncitedEdits(packet.letter.text, draft).length : 0}
        letterBroken={broken.length > 0 || malformed.length > 0 || cited.length === 0}
        busy={busy}
        problems={problems}
        onReview={onReview}
        onSubmit={() => void run(() => api.submit(caseId))}
        onRefresh={() => void run(() => api.refresh(caseId))}
      />
    </main>
  );
}
