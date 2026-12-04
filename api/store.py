"""Case storage and the append-only audit log for the nurse API.

`MemoryStore` keeps cases in a dict: enough for development, tests and a demo, and it forgets
everything on restart. The Postgres store (the stack already runs Postgres, with migrations in
db/migrations/) will implement the same four methods; nothing else in the API touches storage.

The audit log only ever grows. With `audit_path` set (API_AUDIT_LOG) each event is also appended to
that file as one JSON line. Events carry ids, the actor, hashes and outcomes; callers must never
put note text or letter text in one.
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path


class MemoryStore:
    def __init__(self, audit_path: Path | str | None = None):
        self._cases: dict[str, dict] = {}
        self._audit: list[dict] = []
        self._audit_path = Path(audit_path) if audit_path else None
        self._lock = threading.Lock()

    def get(self, case_id: str) -> dict | None:
        with self._lock:
            case = self._cases.get(case_id)
            return copy.deepcopy(case) if case is not None else None

    def put(self, case: dict) -> None:
        with self._lock:
            self._cases[case["case_id"]] = copy.deepcopy(case)

    def list(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(c) for c in self._cases.values()]

    def audit(self, event: dict) -> None:
        with self._lock:
            self._audit.append(copy.deepcopy(event))
            if self._audit_path:
                self._audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self._audit_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(event, sort_keys=True) + "\n")

    def audit_events(self, case_id: str | None = None) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(e) for e in self._audit
                    if case_id is None or e.get("case_id") == case_id]
