"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { Notice } from "@/components/Notice";
import { Status } from "@/components/Status";
import { api, ApiError, API_BASE, type Summary } from "@/lib/api";
import { day, member, moment } from "@/lib/format";
import { CASE_STATUS, DECISION, describeFlag, QUEUE_TABS, type QueueTab } from "@/lib/status";

export default function QueuePage() {
  const router = useRouter();
  const [cases, setCases] = useState<Summary[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tab, setTab] = useState<QueueTab>("review");

  useEffect(() => {
    let live = true;
    api
      .cases()
      .then((rows) => live && setCases(rows))
      .catch((e: ApiError) => live && setError(e));
    return () => {
      live = false;
    };
  }, []);

  const counts = useMemo(() => {
    const out: Record<string, number> = {};
    for (const t of QUEUE_TABS) {
      out[t.id] = (cases ?? []).filter((c) => !t.statuses || t.statuses.includes(c.status)).length;
    }
    return out;
  }, [cases]);

  // the summary counts open cases only (not yet closed by the payer), so it goes down as work is done
  const closedStatuses = QUEUE_TABS.find((t) => t.id === "closed")?.statuses ?? [];
  const open = (cases ?? []).filter((c) => !closedStatuses.includes(c.status));

  const current = QUEUE_TABS.find((t) => t.id === tab) ?? QUEUE_TABS[0]!;
  const rows = (cases ?? []).filter((c) => !current.statuses || current.statuses.includes(c.status));

  return (
    <main className="page">
      <div className="page__head">
        <h1 className="page__title">Queue</h1>
        <span className="meta">Every case is prepared by the agent and reviewed by a nurse</span>
      </div>

      {error ? (
        <Notice tone="no" title="The queue could not be loaded." role="alert">
          {error.code === "unreachable" ? (
            <>
              The review service at <span className="mono">{API_BASE}</span> did not answer. Start it
              with <span className="mono">uvicorn api.app:app --port 8000</span> and reload.
            </>
          ) : (
            error.problems.join(" ")
          )}
        </Notice>
      ) : (
        <>
          {cases && cases.length > 0 ? (
            <dl className="summary" aria-label="Queue summary, open cases">
              {[
                { label: "Open cases", n: open.length, tone: "info" },
                { label: "Agent: criteria met", n: open.filter((c) => c.decision === "APPROVED").length, tone: "ok" },
                { label: "Agent: needs information", n: open.filter((c) => c.decision === "NEEDS_INFO").length, tone: "wait" },
                { label: "Agent: criteria not met", n: open.filter((c) => c.decision === "DENIED").length, tone: "no" },
              ].map((s) => (
                <div key={s.label} className={`summary__cell summary__cell--${s.tone}`}>
                  <dt className="summary__label">{s.label}</dt>
                  <dd className="summary__count">{s.n}</dd>
                </div>
              ))}
            </dl>
          ) : null}

          <div className="tabs" role="tablist" aria-label="Queue sections">
            {QUEUE_TABS.map((t) => (
              <button
                key={t.id}
                role="tab"
                className="tab"
                aria-selected={t.id === tab}
                onClick={() => setTab(t.id)}
              >
                {t.label}
                <span className="tab__count">{cases ? counts[t.id] : ""}</span>
              </button>
            ))}
          </div>

          {cases === null ? (
            <div className="empty" aria-busy="true">
              Loading the queue.
            </div>
          ) : rows.length === 0 ? (
            <div className="empty">{current.empty}</div>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Case</th>
                  <th scope="col">Service</th>
                  <th scope="col">Member</th>
                  <th scope="col">Ordered by</th>
                  <th scope="col">Agent recommends</th>
                  <th scope="col">Status</th>
                  <th scope="col">Updated</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((c) => {
                  const status = CASE_STATUS[c.status] ?? { label: c.status, tone: "neutral" as const };
                  const decision = c.decision ? DECISION[c.decision] : undefined;
                  return (
                    <tr
                      key={c.case_id}
                      tabIndex={0}
                      onClick={() => router.push(`/cases/${encodeURIComponent(c.case_id)}`)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") router.push(`/cases/${encodeURIComponent(c.case_id)}`);
                      }}
                    >
                      <td>
                        <span className="table__case">{c.case_id}</span>
                        {c.produced_by === "demo_fixture" ? <span className="table__sub">Demo case</span> : null}
                      </td>
                      <td>
                        {c.order_description ?? "Not delivered yet"}
                        {c.cpt ? <span className="table__sub num">CPT {c.cpt}</span> : null}
                      </td>
                      <td className="num">{member(c.patient, c.ordered_on ?? c.received_at)}</td>
                      <td>{c.orderer ?? ""}</td>
                      <td>
                        {decision ? <Status tone={decision.tone}>{decision.label}</Status> : <span className="faint">Pending</span>}
                        {c.flags.map((f) => (
                          <span key={f} className="table__flag">
                            {describeFlag(f)}
                          </span>
                        ))}
                      </td>
                      <td>
                        <Status tone={status.tone}>{status.label}</Status>
                        {c.reviewer ? <span className="table__sub">by {c.reviewer}</span> : null}
                        {c.pre_auth_ref ? <span className="table__sub mono">{c.pre_auth_ref}</span> : null}
                      </td>
                      <td className="num meta" title={moment(c.updated_at)}>
                        {day(c.updated_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </>
      )}
    </main>
  );
}
