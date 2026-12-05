"""The orchestrator's worker: takes cases from the nurse API, runs them, delivers the packets and
acts on the nurse's review.

    GET /cases?status=received   -> run_case -> PUT /cases/{id}/packet     (new case)
    GET /cases?status=returned   -> run_case(feedback=review comment) -> PUT (a new revision)
    GET /cases?status=needs_info -> wait for new documents in the chart -> run_case -> PUT

Other statuses (in_review, blocked, approved, escalated, payer_*) are the nurse's or the payer's.

- **Delivery** retries a connection error (and 502/503/504) with backoff. A 422 means the packet
  is wrong (a bug): it is logged and not retried. A 409 means the case moved on (the nurse acted
  in the meantime): the next poll sees its new status.
- **A failed run is retried a few times, then left alone** until the case changes (new status,
  revision or documents), so a broken chart never loops. A packet that could not be delivered for
  connection reasons is kept and redelivered without running the case again.
- **The audit log** (one JSON line per event, append-only) keeps `run.record()` for every run
  plus every delivery outcome: ids, statuses, counts, never note or letter text.
- **needs_info**: the worker remembers each delivered case's documents (DocumentReference ids and
  a hash of their content). When the chart has a document it did not have then, the case runs
  again. With no memory of the case (a restart without --state), the current chart becomes the
  baseline: the worker only reacts to documents added from then on.

The worker reads the chart itself (the same ChartSource as run_case) before each run, so a chart
that cannot be read (HAPI down, a missing bundle file) is a retry, not a failed case: the case is
tried again after CHART_RETRY_AFTER seconds, doubling up to CHART_RETRY_MAX. Any other error on one
case is logged and the poll goes on to the next case; `serve` keeps polling after a poll fails.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from agent.orchestrator.pipeline import CaseRequest, ChartSource, Clients, Run, run_case

log = logging.getLogger("agent.orchestrator.worker")

# statuses the worker acts on; every other status belongs to the nurse or the payer
WATCHED = ("received", "returned", "needs_info")
RETRY_STATUS = {502, 503, 504}  # a proxy or a restarting API, worth another try
CHART_RETRY_AFTER, CHART_RETRY_MAX = 10.0, 600.0  # seconds before reading a chart again

Send = Callable[[str, str, dict | None], tuple[int, object]]


# --- the nurse API --------------------------------------------------------------------------

class APIUnreachable(Exception):
    """The nurse API could not be reached (after the retries)."""


def http_send(method: str, url: str, body: dict | None, timeout: float = 60) -> tuple[int, object]:
    """One HTTP request; returns (status, parsed JSON). Raises APIUnreachable on a connection
    error. An HTTP error status is returned, not raised."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Accept": "application/json",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"{}")
        except ValueError:
            return exc.code, {"error": "not_json", "problems": [raw.decode("utf-8", "replace")[:300]]}
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise APIUnreachable(f"cannot reach {url.split('/')[2]}: {exc}") from None


@dataclass
class Delivery:
    """The outcome of PUT /cases/{id}/packet."""
    status: int | None            # HTTP status, None when the API was never reached
    body: object = None
    attempts: int = 1

    @property
    def ok(self) -> bool:
        return self.status == 200

    @property
    def rejected(self) -> bool:   # the packet is wrong: a bug, never retried
        return self.status == 422

    @property
    def refused(self) -> bool:    # the case does not take packets in its current status
        return self.status == 409

    def problems(self) -> list[str]:
        return list((self.body or {}).get("problems") or []) if isinstance(self.body, dict) else []


class NurseAPI:
    def __init__(self, base_url: str, send: Send = http_send, retries: int = 4,
                 backoff: float = 1.0, sleep: Callable[[float], None] = time.sleep):
        """retries: extra attempts after a connection error or 502/503/504 (backoff doubles)."""
        self.base_url = base_url.rstrip("/")
        self._send, self.retries, self.backoff, self._sleep = send, retries, backoff, sleep

    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, object, int]:
        wait, attempt = self.backoff, 0
        while True:
            attempt += 1
            try:
                status, data = self._send(method, f"{self.base_url}{path}", body)
                if status not in RETRY_STATUS or attempt > self.retries:
                    return status, data, attempt
                why = f"HTTP {status}"
            except APIUnreachable as exc:
                if attempt > self.retries:
                    raise
                why = str(exc)
            log.warning("%s %s failed (%s), retry %d/%d in %.0fs", method, path, why, attempt,
                        self.retries, wait)
            self._sleep(wait)
            wait *= 2

    def cases(self, status: str) -> list[dict]:
        code, data, _ = self._call("GET", f"/cases?status={urllib.parse.quote(status)}")
        if code != 200 or not isinstance(data, list):
            raise APIUnreachable(f"GET /cases?status={status} answered HTTP {code}")
        return data

    def case(self, case_id: str) -> dict | None:
        code, data, _ = self._call("GET", f"/cases/{urllib.parse.quote(case_id)}")
        if code == 404:
            return None
        if code != 200 or not isinstance(data, dict):
            raise APIUnreachable(f"GET /cases/{case_id} answered HTTP {code}")
        return data

    def deliver(self, case_id: str, packet: dict) -> Delivery:
        try:
            code, data, attempts = self._call("PUT", f"/cases/{urllib.parse.quote(case_id)}/packet",
                                              packet)
        except APIUnreachable as exc:
            return Delivery(None, {"error": "unreachable", "problems": [str(exc)]},
                            self.retries + 1)
        return Delivery(code, data, attempts)


# --- the audit log --------------------------------------------------------------------------

class AuditLog:
    """Append-only JSON lines; also kept in memory (tests, `run` on the command line).
    Callers put ids, statuses and counts in an event, never note or letter text."""

    def __init__(self, path: Path | str | None = None, clock: Callable[[], str] | None = None):
        self.path = Path(path) if path else None
        self.events: list[dict] = []
        self._clock = clock or (lambda: datetime.now(UTC).replace(microsecond=0).isoformat())

    def __call__(self, event: str, case_id: str, **fields) -> dict:
        entry = {"at": self._clock(), "event": event, "case_id": case_id} | fields
        self.events.append(entry)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
        return entry


# --- documents (for needs_info) ---------------------------------------------------------------

def document_fingerprint(bundle: dict) -> dict[str, str]:
    """DocumentReference id -> SHA-256 of its content, from a chart bundle. A new id, or a document
    whose content changed, is what needs_info waits for."""
    out = {}
    for entry in bundle.get("entry") or []:
        r = entry.get("resource") or {}
        if r.get("resourceType") != "DocumentReference":
            continue
        content = json.dumps([c.get("attachment") for c in r.get("content") or []],
                             sort_keys=True)
        out[f"DocumentReference/{r.get('id', '')}"] = hashlib.sha256(content.encode()).hexdigest()
    return out


def new_documents(before: dict[str, str], now: dict[str, str]) -> list[str]:
    return sorted(ref for ref, digest in now.items() if before.get(ref) != digest)


# --- the worker -----------------------------------------------------------------------------

def request_from(case: dict) -> CaseRequest:
    """The CaseRequest intake recorded for this case. submission_date (optional) becomes as_of."""
    intake = case.get("intake") or {}
    missing = [k for k in ("patient_id", "service_request_id") if not intake.get(k)]
    if missing:
        raise ValueError(f"intake has no {', '.join(missing)}")
    as_of = intake.get("submission_date")
    return CaseRequest(case["case_id"], intake["patient_id"], intake["service_request_id"],
                       date.fromisoformat(as_of) if as_of else None)


@dataclass
class State:
    """What the worker remembers between polls (and, with a path, between restarts).

    documents: case_id -> the fingerprint of the chart its last delivered packet was built from
    failures:  attempt key -> {"attempts", "next_at", "final"}; a final key is not tried again
    pending:   case_id -> {"key", "packet"}: built, not delivered yet (the API was unreachable)"""
    path: Path | None = None
    documents: dict[str, dict[str, str]] = field(default_factory=dict)
    failures: dict[str, dict] = field(default_factory=dict)
    pending: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str | None) -> State:
        path = Path(path) if path else None
        if path and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(path, data.get("documents", {}), data.get("failures", {}), {})
        return cls(path)

    def save(self) -> None:
        # pending packets hold clinical text: they stay in memory, never in the state file
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"documents": self.documents, "failures": self.failures},
                                      sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)


class Worker:
    def __init__(self, api: NurseAPI, charts: ChartSource, clients: Clients,
                 policy: dict | None = None, audit: AuditLog | None = None,
                 state: State | None = None, max_attempts: int = 3, retry_after: float = 60,
                 clock: Callable[[], float] = time.time,
                 runner: Callable[..., Run] | None = None):
        """max_attempts: runs of one case (for one status/revision/documents) before it is left
        alone; retry_after: seconds before the second attempt (doubles after each one).
        runner: None for pipeline.run_case, or graph.run_case_graph (the same steps as a
        LangGraph graph)."""
        self.api, self.charts, self.clients, self.policy = api, charts, clients, policy
        self.runner = runner
        self.audit = audit or AuditLog()
        self.state = state or State()
        self.max_attempts, self.retry_after, self._clock = max_attempts, retry_after, clock

    # -- one poll ----------------------------------------------------------------------------

    def poll(self) -> list[dict]:
        """One pass over the queue. Returns what was done per case (also in the audit log)."""
        done = []
        for status in WATCHED:
            try:
                summaries = self.api.cases(status)
            except APIUnreachable as exc:
                log.warning("cannot list %s cases: %s", status, exc)
                continue
            for summary in summaries:
                case_id = summary.get("case_id", "?")
                try:
                    outcome = self.handle(case_id)
                except APIUnreachable as exc:
                    log.warning("%s: %s", case_id, exc)
                    continue
                except Exception as exc:  # one case never stops the others
                    log.exception("%s: unexpected error, trying again next poll", case_id)
                    self.audit("case_error", case_id, error=type(exc).__name__)
                    continue
                if outcome is not None:
                    done.append(outcome)
        self.state.save()
        return done

    def serve(self, interval: float = 10, sleep: Callable[[float], None] = time.sleep,
              stop: Callable[[], bool] = lambda: False) -> None:
        log.info("polling %s every %.0fs", self.api.base_url, interval)
        while not stop():
            try:
                self.poll()
            except Exception:  # the worker keeps running
                log.exception("poll failed, polling again in %.0fs", interval)
            sleep(interval)

    def handle(self, case_id: str) -> dict | None:
        """Act on one case as it is now in the API. None when there was nothing to do."""
        case = self.api.case(case_id)
        if case is None or case["status"] not in WATCHED:
            return None
        status = case["status"]
        if case_id in self.state.pending:  # built before, the API was down: deliver that packet
            pending = self.state.pending[case_id]
            if pending["key"] == self._key(case):
                return self._deliver(case, pending["packet"], pending["key"],
                                     pending.get("documents"))
            del self.state.pending[case_id]  # the case moved on, that packet is stale
        try:
            request = request_from(case)
        except ValueError as exc:
            return self._give_up(case, self._key(case), f"bad intake: {exc}")
        chart_key = "chart:" + self._key(case)
        if not self._may_try(chart_key):
            return None
        try:
            bundle = self.charts(request)
        except Exception as exc:  # noqa: BLE001 (HAPI down, a missing file: retried, not failed)
            return self._chart_unreadable(case, chart_key, exc)
        self.state.failures.pop(chart_key, None)
        documents = document_fingerprint(bundle)
        feedback = None
        if status == "needs_info":
            before = self.state.documents.get(case_id)
            if before is None:
                self.state.documents[case_id] = documents
                self.audit("waiting_for_documents", case_id, revision=case["revision"],
                           documents=len(documents), baseline="taken now (no record of the "
                           "delivered chart)")
                return None
            added = new_documents(before, documents)
            if not added:
                return None
            log.info("%s: %d new or changed document(s), running again", case_id, len(added))
        elif status == "returned":
            feedback = ((case.get("review") or {}).get("comment") or "").strip() or None
        key = self._key(case, documents if status == "needs_info" else None)
        if not self._may_try(key):
            return None
        run = self.run(request, lambda _req: bundle, feedback=feedback, trigger=status,
                       revision=case["revision"])
        if not run.deliverable:
            return self._failed(case, key, run)
        return self._deliver(case, run.packet, key, documents)

    # -- pieces ------------------------------------------------------------------------------

    def run(self, request: CaseRequest, charts: ChartSource | None = None,
            feedback: str | None = None, trigger: str = "manual", revision: int | None = None,
            on_step=None) -> Run:
        """run_case, with its record in the audit log."""
        runner = self.runner or run_case
        run = runner(request, charts or self.charts, self.clients, self.policy,
                     on_step=on_step, feedback=feedback)
        self.audit("run", request.case_id, trigger=trigger, revision_seen=revision,
                   feedback_used=feedback is not None,
                   as_of=request.as_of.isoformat() if request.as_of else None,
                   record=run.record())
        return run

    def _deliver(self, case: dict, packet: dict, key: str,
                 documents: dict[str, str] | None) -> dict:
        case_id = case["case_id"]
        result = self.api.deliver(case_id, packet)
        flags = packet.get("recommendation", {}).get("flags", [])
        if result.ok:
            body = result.body if isinstance(result.body, dict) else {}
            self.state.pending.pop(case_id, None)
            self.state.failures.pop(key, None)
            if documents is not None:
                self.state.documents[case_id] = documents
            return self.audit("packet_delivered", case_id, from_status=case["status"],
                              revision=body.get("revision"), status=body.get("status"),
                              integrity_ok=body.get("integrity_ok"), attempts=result.attempts,
                              decision=packet["recommendation"]["decision"], flags=flags)
        if result.status is None or result.status in RETRY_STATUS:  # keep it, try again later
            self.state.pending[case_id] = {"key": key, "packet": packet, "documents": documents}
            log.warning("%s: packet not delivered (%s), kept for the next poll", case_id,
                        result.problems()[:1])
            return self.audit("delivery_failed", case_id, http_status=result.status,
                              attempts=result.attempts)
        self.state.pending.pop(case_id, None)
        if result.rejected:
            problems = result.problems()
            log.error("%s: the API rejected the packet (422, a bug, not retried): %s", case_id,
                      "; ".join(problems[:5]))
            self.state.failures[key] = {"attempts": 1, "next_at": None, "final": True}
            return self.audit("delivery_rejected", case_id, http_status=422,
                              problems=len(problems), error=(result.body or {}).get("error"))
        # 409 (the case moved on) or another 4xx: not again for this key; a new status or
        # revision makes a new key
        self.state.failures[key] = {"attempts": 1, "next_at": None, "final": True}
        log.warning("%s: delivery refused, HTTP %s %s", case_id, result.status, result.problems()[:1])
        return self.audit("delivery_refused", case_id, http_status=result.status,
                          error=(result.body or {}).get("error")
                          if isinstance(result.body, dict) else None)

    def _failed(self, case: dict, key: str, run: Run) -> dict:
        failed = next((s for s in run.steps if not s["ok"]), {"step": "?", "detail": ""})
        entry = self.state.failures.get(key) or {"attempts": 0}
        attempts = entry["attempts"] + 1
        final = attempts >= self.max_attempts
        self.state.failures[key] = {
            "attempts": attempts, "final": final,
            "next_at": None if final else self._clock() + self.retry_after * 2 ** (attempts - 1)}
        log.error("%s: no packet, step %r failed (attempt %d/%d%s)", case["case_id"],
                  failed["step"], attempts, self.max_attempts, ", giving up" if final else "")
        return self.audit("run_failed", case["case_id"], step=failed["step"], attempts=attempts,
                          gave_up=final)

    def _chart_unreadable(self, case: dict, key: str, exc: Exception) -> dict:
        entry = self.state.failures.get(key) or {"attempts": 0}
        attempts = entry["attempts"] + 1
        wait = min(CHART_RETRY_AFTER * 2 ** (attempts - 1), CHART_RETRY_MAX)
        self.state.failures[key] = {"attempts": attempts, "final": False,
                                    "next_at": self._clock() + wait}
        log.warning("%s: cannot read the chart (%s: %s), trying again in %.0fs", case["case_id"],
                    type(exc).__name__, exc, wait)
        return self.audit("chart_unreadable", case["case_id"], error=type(exc).__name__,
                          attempts=attempts)

    def _give_up(self, case: dict, key: str, why: str) -> dict | None:
        if self.state.failures.get(key, {}).get("final"):
            return None
        self.state.failures[key] = {"attempts": 1, "next_at": None, "final": True}
        log.error("%s: %s", case["case_id"], why)
        return self.audit("case_skipped", case["case_id"], reason=why)

    def _may_try(self, key: str) -> bool:
        entry = self.state.failures.get(key)
        return entry is None or (not entry["final"] and self._clock() >= (entry["next_at"] or 0))

    @staticmethod
    def _key(case: dict, documents: dict[str, str] | None = None) -> str:
        """One attempt is about one case in one status, revision (and, for needs_info, chart)."""
        parts = [case["case_id"], case["status"], str(case["revision"])]
        if documents is not None:
            parts.append(hashlib.sha256(json.dumps(documents, sort_keys=True).encode())
                         .hexdigest()[:16])
        return ":".join(parts)
