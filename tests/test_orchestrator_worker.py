"""The orchestrator's worker against the real nurse API (in process) with a stand-in run_case.

The worker's own job is tested here: which cases it picks up, what it passes run_case, delivery and
its retries, acting on returned / needs_info, and the audit log. run_case itself is
tests/test_orchestrator.py's.
"""

import copy
import json
import pathlib
from datetime import date

import pytest

pytest.importorskip("fastapi", reason="service tests need fastapi (pip install -e '.[services]')")
pytest.importorskip("httpx", reason="service tests need httpx (pip install -e '.[services]')")
pytest.importorskip("agent.criteria.engine")  # the orchestrator core needs the policy engine

from fastapi.testclient import TestClient

from agent.orchestrator import worker as w
from agent.orchestrator.__main__ import main as cli_main
from agent.orchestrator.__main__ import make_clients
from agent.orchestrator.pipeline import CaseRequest, Run
from api.app import create_app
from api.store import MemoryStore

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXAMPLE = json.loads((ROOT / "schemas" / "examples" / "review_packet.example.json")
                     .read_text(encoding="utf-8"))
BASE = "http://nurse.test"
INTAKE = {"patient_id": "Patient/p1", "service_request_id": "ServiceRequest/sr1",
          "requested_by": "clinic.front.desk"}


def bundle(*docs):
    return {"resourceType": "Bundle", "type": "collection", "entry": [
        {"resource": {"resourceType": "Patient", "id": "p1"}}] + [
        {"resource": {"resourceType": "DocumentReference", "id": d,
                      "content": [{"attachment": {"data": d}}]}} for d in docs]}


class Env:
    def __init__(self, monkeypatch):
        self.http = TestClient(create_app(MemoryStore()))
        self.charts = {"p1": bundle("note-1")}
        self.runs: list[dict] = []       # what run_case was called with
        self.packet_for = lambda request: self.packet(request.case_id)
        self.down = 0                    # the next N API requests fail to connect
        self.sent: list[tuple[str, str]] = []
        self.audit = w.AuditLog()
        self.clock = [1000.0]
        monkeypatch.setattr(w, "run_case", self.fake_run_case)

    @staticmethod
    def packet(case_id):
        p = copy.deepcopy(EXAMPLE)
        p["case_id"] = case_id
        return p

    def fake_run_case(self, request, charts, clients, policy=None, on_step=None, feedback=None):
        chart = charts(request)
        self.runs.append({"request": request, "feedback": feedback, "chart": chart})
        run = Run(request)
        packet = self.packet_for(request)
        run.steps = [{"step": "packet", "ok": packet is not None, "detail": "", "seconds": 0,
                      "model_calls": 0}]
        run.packet = packet
        return run

    def send(self, method, url, body):
        self.sent.append((method, url))
        if self.down:
            self.down -= 1
            raise w.APIUnreachable("connection refused")
        r = self.http.request(method, url.removeprefix(BASE), json=body)
        return r.status_code, r.json()

    def worker(self, **kw) -> w.Worker:
        api = w.NurseAPI(BASE, send=self.send, retries=2, sleep=lambda s: None)
        return w.Worker(api, lambda request: copy.deepcopy(self.charts["p1"]), clients=None,
                        audit=self.audit, clock=lambda: self.clock[0], **kw)

    def intake(self, case_id="mri-0001", **extra):
        r = self.http.post("/intake", json=INTAKE | {"case_id": case_id} | extra)
        assert r.status_code == 201, r.json()
        return r.json()

    def case(self, case_id="mri-0001"):
        return self.http.get(f"/cases/{case_id}").json()

    def review(self, action, comment="", case_id="mri-0001"):
        r = self.http.post(f"/cases/{case_id}/review", json={
            "action": action, "reviewer": "nurse.kim", "comment": comment,
            "revision": self.case(case_id)["revision"]})
        assert r.status_code == 200, r.json()

    def events(self, name=None):
        return [e for e in self.audit.events if name is None or e["event"] == name]


@pytest.fixture
def env(monkeypatch):
    return Env(monkeypatch)


# --- intake --------------------------------------------------------------------------------

def test_intake_takes_an_optional_submission_date_that_becomes_as_of(env):
    env.intake("mri-0001", submission_date="2026-03-02")
    env.intake("mri-0002")
    assert env.case("mri-0001")["intake"]["submission_date"] == "2026-03-02"
    assert w.request_from(env.case("mri-0001")).as_of == date(2026, 3, 2)
    assert w.request_from(env.case("mri-0002")).as_of is None
    r = env.http.post("/intake", json=INTAKE | {"case_id": "mri-0003",
                                                "submission_date": "March 2nd"})
    assert r.status_code == 422


# --- a new case -----------------------------------------------------------------------------

def test_a_received_case_is_run_and_delivered_with_its_record_in_the_audit_log(env):
    env.intake(submission_date="2026-03-02")
    done = env.worker().poll()
    assert [d["event"] for d in done] == ["packet_delivered"]
    assert env.runs[0]["request"] == CaseRequest("mri-0001", "Patient/p1", "ServiceRequest/sr1",
                                                 date(2026, 3, 2))
    case = env.case()
    assert (case["status"], case["revision"]) == ("in_review", 1)
    run_event = env.events("run")[0]
    assert run_event["record"]["case_id"] == "mri-0001" and run_event["as_of"] == "2026-03-02"
    assert run_event["trigger"] == "received" and run_event["feedback_used"] is False
    assert env.events("packet_delivered")[0]["revision"] == 1
    assert EXAMPLE["letter"]["text"][:40] not in json.dumps(env.audit.events)  # no clinical text
    assert env.worker().poll() == [] and len(env.runs) == 1  # in review now: nothing to do


def test_the_audit_log_is_appended_to_its_file(env, tmp_path):
    env.audit = w.AuditLog(tmp_path / "audit.jsonl")
    env.intake()
    env.worker().poll()
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["event"] for x in lines] == ["run", "packet_delivered"]


def test_a_422_is_logged_and_never_retried(env):
    env.intake()
    env.packet_for = lambda request: {"case_id": request.case_id, "broken": True}
    worker = env.worker()
    worker.poll()
    worker.poll()
    assert len(env.runs) == 1  # not run again, not redelivered
    rejected = env.events("delivery_rejected")
    assert len(rejected) == 1 and rejected[0]["problems"] > 0
    assert sum(1 for m, u in env.sent if m == "PUT") == 1
    assert env.case()["status"] == "received"


def test_a_connection_error_is_retried(env):
    env.intake()
    worker = env.worker()
    cases = worker.api.cases("received")
    env.down = 2  # the next two requests fail, the third gets through (retries=2)
    assert worker.api.deliver("mri-0001", env.packet("mri-0001")).ok
    assert [c["case_id"] for c in cases] == ["mri-0001"]


def test_a_packet_the_api_never_got_is_kept_and_redelivered_without_running_again(env):
    env.intake()
    worker = env.worker()
    original = worker.api.deliver

    def unreachable(case_id, packet):
        return w.Delivery(None, {"problems": ["connection refused"]}, 3)
    worker.api.deliver = unreachable
    assert [d["event"] for d in worker.poll()] == ["delivery_failed"]
    assert "mri-0001" in worker.state.pending
    worker.api.deliver = original
    assert [d["event"] for d in worker.poll()] == ["packet_delivered"]
    assert len(env.runs) == 1 and env.case()["status"] == "in_review"
    assert not worker.state.pending


def test_the_api_down_while_listing_is_not_a_crash(env):
    env.intake()
    env.down = 100
    assert env.worker().poll() == []
    assert env.runs == []


# --- failed runs ----------------------------------------------------------------------------

def test_a_run_with_no_packet_is_retried_a_few_times_then_left_alone(env):
    env.intake()
    env.packet_for = lambda request: None
    worker = env.worker(max_attempts=3, retry_after=60)
    worker.poll()
    worker.poll()                       # too soon: not run again
    assert len(env.runs) == 1
    env.clock[0] += 60
    worker.poll()
    env.clock[0] += 120
    worker.poll()
    env.clock[0] += 10_000
    worker.poll()                       # given up after 3
    assert len(env.runs) == 3
    assert [e["gave_up"] for e in env.events("run_failed")] == [False, False, True]


def test_an_ehr_that_cannot_be_reached_is_a_retry_not_a_failure(env):
    env.intake()
    worker = env.worker()

    def down(request):
        raise w.APIUnreachable("HAPI is down")
    worker.charts = down
    worker.poll()
    assert env.runs == [] and all(k.startswith("chart:") for k in worker.state.failures)
    assert not any(f["final"] for f in worker.state.failures.values())  # never given up on
    worker.charts = lambda request: env.charts["p1"]
    env.clock[0] += w.CHART_RETRY_AFTER
    worker.poll()
    assert env.case()["status"] == "in_review" and not worker.state.failures


def test_a_chart_that_cannot_be_read_is_retried_later_and_other_cases_still_run(env):
    env.intake("mri-0001")
    env.intake("mri-0002")
    worker = env.worker()

    def charts(request):
        if request.case_id == "mri-0001":
            raise FileNotFoundError("data/synthea/built/mri-0001.json")  # not APIUnreachable
        return copy.deepcopy(env.charts["p1"])
    worker.charts = charts
    done = worker.poll()                # no exception out of poll
    assert [(d["event"], d["case_id"]) for d in done] == [
        ("chart_unreadable", "mri-0001"), ("packet_delivered", "mri-0002")]
    assert env.events("chart_unreadable")[0]["error"] == "FileNotFoundError"
    worker.poll()                       # too soon: the chart is not read again
    assert len(env.events("chart_unreadable")) == 1
    worker.charts = lambda request: copy.deepcopy(env.charts["p1"])
    env.clock[0] += w.CHART_RETRY_AFTER
    worker.poll()
    assert env.case("mri-0001")["status"] == "in_review"
    assert not [k for k in worker.state.failures if k.startswith("chart:")]


def test_an_unexpected_error_on_one_case_does_not_stop_the_poll_or_serve(env):
    env.intake("mri-0001")
    env.intake("mri-0002")
    worker = env.worker()
    real_handle = worker.handle

    def handle(case_id):
        if case_id == "mri-0001":
            raise RuntimeError("a bug")
        return real_handle(case_id)
    worker.handle = handle
    assert [d["case_id"] for d in worker.poll()] == ["mri-0002"]
    assert env.events("case_error")[0] == env.events("case_error")[0] | {
        "case_id": "mri-0001", "error": "RuntimeError"}
    polls = []

    def broken_poll():
        polls.append(1)
        raise RuntimeError("the whole poll failed")
    worker.poll = broken_poll
    worker.serve(interval=0, sleep=lambda s: None, stop=lambda: len(polls) >= 2)
    assert len(polls) == 2              # serve kept going after the first failure


def test_a_case_with_no_intake_ids_is_skipped_once(env):
    env.http.app.state.store.put({"case_id": "mri-0009", "status": "received", "revision": 0,
                                  "intake": None, "packet": None, "integrity": None,
                                  "review": None, "submission": None, "received_at": "t",
                                  "updated_at": "t"})
    worker = env.worker()
    worker.poll()
    worker.poll()
    assert env.runs == [] and len(env.events("case_skipped")) == 1


# --- acting on the review -------------------------------------------------------------------

def test_a_returned_case_runs_again_with_the_nurses_comment_and_a_new_revision(env):
    env.intake()
    worker = env.worker()
    worker.poll()
    env.review("return", "Please cite the PT discharge summary.")
    worker.poll()
    assert env.runs[1]["feedback"] == "Please cite the PT discharge summary."
    case = env.case()
    assert (case["status"], case["revision"]) == ("in_review", 2)
    run_event = env.events("run")[1]
    assert run_event["feedback_used"] is True and run_event["trigger"] == "returned"
    assert "PT discharge" not in json.dumps(env.audit.events)  # the comment itself is not kept


def test_needs_info_waits_for_new_documents_then_runs_again(env):
    env.intake()
    worker = env.worker()
    worker.poll()
    env.review("request_info", "Need the PT discharge summary.")
    worker.poll()
    worker.poll()
    assert len(env.runs) == 1  # same documents: waits
    env.charts["p1"] = bundle("note-1", "note-2")  # the clinic sent a document
    worker.poll()
    assert len(env.runs) == 2 and env.runs[1]["feedback"] is None
    case = env.case()
    assert (case["status"], case["revision"]) == ("in_review", 2)
    assert env.events("run")[1]["trigger"] == "needs_info"


def test_needs_info_with_no_memory_of_the_case_takes_the_chart_now_as_the_baseline(env, tmp_path):
    env.intake()
    env.worker().poll()
    env.review("request_info", "Need the PT discharge summary.")
    worker = env.worker()  # a restart, no state file
    worker.poll()
    assert len(env.runs) == 1 and env.events("waiting_for_documents")
    env.charts["p1"] = bundle("note-1", "note-3")
    worker.poll()
    assert len(env.runs) == 2 and env.case()["status"] == "in_review"


def test_the_state_file_remembers_documents_across_restarts(env, tmp_path):
    path = tmp_path / "state.json"
    env.intake()
    env.worker(state=w.State.load(path)).poll()
    env.review("request_info", "more")
    env.charts["p1"] = bundle("note-1", "note-2")
    env.worker(state=w.State.load(path)).poll()  # new process: still knows the old chart
    assert len(env.runs) == 2
    assert "packet" not in path.read_text(encoding="utf-8")  # no clinical text on disk


def test_statuses_that_belong_to_the_nurse_or_payer_are_left_alone(env):
    env.intake()
    worker = env.worker()
    worker.poll()
    env.review("escalate", "physician review")
    worker.poll()
    assert len(env.runs) == 1 and env.case()["status"] == "escalated"


def test_a_changed_document_counts_as_new():
    before = w.document_fingerprint(bundle("a", "b"))
    changed = bundle("a", "b")
    changed["entry"][1]["resource"]["content"][0]["attachment"]["data"] = "edited"
    assert w.new_documents(before, w.document_fingerprint(changed)) == ["DocumentReference/a"]
    assert w.new_documents(before, w.document_fingerprint(bundle("a", "b"))) == []


# --- command line ---------------------------------------------------------------------------

def test_replay_only_needs_no_api_key(tmp_path, monkeypatch):
    for key in ("NVIDIA_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    empty_env = tmp_path / ".env"
    empty_env.write_text("", encoding="utf-8")

    class Args:
        env, replay, replay_step, max_calls = str(empty_env), str(tmp_path), None, 0
    clients = make_clients(Args)
    assert [r.max_calls for r in clients.replay] == [0, 0, 0]


def test_the_command_line_runs_one_case_and_prints_its_steps(env, tmp_path, capsys):
    (tmp_path / "mri-0001.json").write_text(json.dumps(bundle("note-1")), encoding="utf-8")
    rc = cli_main(["run", "mri-0001", "--patient", "Patient/p1", "--order", "ServiceRequest/sr1",
                   "--as-of", "2026-03-02", "--bundles", str(tmp_path), "--replay", str(tmp_path),
                   "--max-calls", "0", "--env", str(tmp_path / "none.env"),
                   "--out", str(tmp_path / "packet.json")])
    out = capsys.readouterr().out
    assert rc == 0 and "[ok] packet" in out and "decision" in out
    assert env.runs[0]["request"].as_of == date(2026, 3, 2)
    assert json.loads((tmp_path / "packet.json").read_text())["case_id"] == "mri-0001"
