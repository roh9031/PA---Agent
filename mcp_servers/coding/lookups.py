"""Where the Coding MCP's data comes from (mcp_servers/coding/README.md, "Data").

- ICD-10-CM: `PostgresIcd10` reads `icd10cm_codes` (scripts/load_icd10cm.py). `MemoryIcd10` holds
  parsed order-file rows, for tests and offline use (CI has no database).
- CPT subset: the policies' `applies_to.services` (`load_cpt_services`), so the code desk and the rules
  desk can never disagree about which codes exist. CPT is AMA-licensed: only codes a policy names.
- Diagnosis-procedure pairs: the reviewed lists in data/reference/code_pairs/ (`load_pairs`).

service.py takes these as arguments and never does I/O itself.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

ROOT = Path(__file__).resolve().parents[2]
PAIRS_DIR = ROOT / "data" / "reference" / "code_pairs"

ICD10_SYSTEM = "http://hl7.org/fhir/sid/icd-10-cm"
CPT_SYSTEM = "http://www.ama-assn.org/go/cpt"  # the Policy MCP's CPT_SYSTEM; a test keeps them equal

WORD = re.compile(r"[a-z0-9]+")


def words(text: str) -> list[str]:
    return WORD.findall(text.lower())


def undotted(code: str) -> str:
    return code.replace(".", "").strip().upper()


def dotted(code: str) -> str:
    """ICD-10-CM display form: a dot after the third character when there are more than three."""
    code = undotted(code)
    return code if len(code) <= 3 else f"{code[:3]}.{code[3:]}"


# --- ICD-10-CM -------------------------------------------------------------------------------------
# A row: code (no dot), code_dotted, billable, short_desc, long_desc (the icd10cm_codes columns).

class Icd10Unavailable(RuntimeError):
    """The ICD-10-CM table is missing or holds no billable codes. The server refuses to start:
    an empty table would report every valid code as unknown."""


class Icd10Lookup(Protocol):
    release: str  # e.g. "fy2026"

    def get(self, code: str) -> dict | None: ...

    def children(self, code: str, limit: int = 10) -> list[dict]:
        """Billable codes under `code` (the replacements for a header such as M54.5)."""
        ...

    def search(self, text: str, limit: int = 10) -> list[tuple[dict, float]]:
        """Billable rows matching any word of `text`, best first, with a score."""
        ...


class MemoryIcd10:
    """Rows from scripts.load_icd10cm.parse_order_file (tests: tests/fixtures/icd10cm/order_sample.txt)."""

    def __init__(self, rows: list[dict], release: str):
        if not any(r["billable"] for r in rows):
            raise Icd10Unavailable("no billable ICD-10-CM rows given")
        self.rows = {r["code"]: r for r in rows}
        self.release = release

    def get(self, code: str) -> dict | None:
        return self.rows.get(undotted(code))

    def children(self, code: str, limit: int = 10) -> list[dict]:
        base = undotted(code)
        return [r for c, r in sorted(self.rows.items())
                if c.startswith(base) and c != base and r["billable"]][:limit]

    def search(self, text: str, limit: int = 10) -> list[tuple[dict, float]]:
        query = set(words(text))
        scored = []
        for row in self.rows.values():
            desc = set(words(row["long_desc"]))
            hits = len(query & desc)
            if row["billable"] and hits:
                # share of the query found; a shorter description wins a tie
                scored.append((round(hits / len(query) - len(desc) / 1000, 4), row))
        scored.sort(key=lambda s: (-s[0], s[1]["code"]))
        return [(row, score) for score, row in scored[:limit]]


COLUMNS = "code, code_dotted, billable, short_desc, long_desc"


class PostgresIcd10:
    """The icd10cm_codes table. `connect` returns a psycopg connection (scripts.db.connect); one
    connection is reused and reopened once if it has dropped."""

    def __init__(self, connect: Callable):
        self.connect = connect
        self._conn = None
        table = self._query("SELECT to_regclass('icd10cm_codes') IS NOT NULL AS present", ())
        if not table[0]["present"]:
            raise Icd10Unavailable("table icd10cm_codes does not exist: run python scripts/migrate.py, "
                                   "then python scripts/load_icd10cm.py")
        row = self._query("SELECT obj_description('icd10cm_codes'::regclass) AS c, "
                          "EXISTS (SELECT 1 FROM icd10cm_codes WHERE billable) AS loaded", ())[0]
        if not row["loaded"]:
            raise Icd10Unavailable("icd10cm_codes holds no billable codes: run "
                                   "python scripts/load_icd10cm.py")
        # the loader writes "CMS ICD-10-CM order file, fy2026, ZIP sha256 ..." as the table comment
        parts = [p.strip() for p in (row["c"] or "").split(",")]
        self.release = parts[1] if len(parts) > 1 else "unknown release"

    def _query(self, sql: str, params: tuple) -> list[dict]:
        for attempt in (1, 2):
            try:
                if self._conn is None or self._conn.closed:
                    self._conn = self.connect()
                    self._conn.autocommit = True
                cur = self._conn.execute(sql, params)
                names = [d.name for d in cur.description]
                return [dict(zip(names, r)) for r in cur.fetchall()]
            except Exception:
                self._conn = None
                if attempt == 2:
                    raise
        return []

    def get(self, code: str) -> dict | None:
        rows = self._query(f"SELECT {COLUMNS} FROM icd10cm_codes WHERE code = %s", (undotted(code),))
        return rows[0] if rows else None

    def children(self, code: str, limit: int = 10) -> list[dict]:
        base = undotted(code)
        return self._query(f"SELECT {COLUMNS} FROM icd10cm_codes WHERE code LIKE %s AND code <> %s "
                           "AND billable ORDER BY code LIMIT %s", (base + "%", base, limit))

    def search(self, text: str, limit: int = 10) -> list[tuple[dict, float]]:
        if not words(text):
            return []
        # any word may match (OR), so a long clinical phrase still finds codes; ranked by relevance
        rows = self._query(
            f"SELECT {COLUMNS}, ts_rank(to_tsvector('english', long_desc), q) AS score "
            "FROM icd10cm_codes, to_tsquery('english', "
            "replace(plainto_tsquery('english', %s)::text, ' & ', ' | ')) q "
            "WHERE billable AND to_tsvector('english', long_desc) @@ q "
            "ORDER BY score DESC, length(long_desc), code LIMIT %s", (text, limit))
        return [({k: v for k, v in r.items() if k != "score"}, round(float(r["score"]), 4))
                for r in rows]


# --- CPT subset from the policies ------------------------------------------------------------------

@dataclass
class CptSubset:
    services: dict[str, dict] = field(default_factory=dict)  # code -> {code, system, display, policies}
    source_system: str = ""  # "policy_id version (review status)", as the Policy MCP reports it
    last_updated: str = ""  # the policy's effective date, as the Policy MCP reports it


def load_cpt_services(policies: list[dict] | None = None) -> CptSubset:
    """Every CPT service named in a policy's applies_to.services (other code systems are skipped,
    as the Policy MCP does). Defaults to every policy file under policies/, read (and checked) with
    mcp_servers.payer_policy.integrity.load_policy."""
    if policies is None:
        from mcp_servers.payer_policy.integrity import load_policy, policy_files

        policies = [load_policy(p) for p in policy_files()]
    services: dict[str, dict] = {}
    for p in policies:
        for s in p["applies_to"]["services"]:
            if s["system"] != CPT_SYSTEM:
                continue
            entry = services.setdefault(s["code"], {"code": s["code"], "system": s["system"],
                                                    "display": s["display"], "policies": []})
            entry["policies"].append(p["policy_id"])
    return CptSubset(services,
                     ", ".join(f"{p['policy_id']} {p['version']} ({p['review']['status']})"
                               for p in policies),
                     ", ".join(p["source"]["effective_date"] for p in policies))


# --- reviewed diagnosis-procedure pairs ------------------------------------------------------------

@dataclass
class PairLists:
    supported: dict[str, set[str]] = field(default_factory=dict)  # CPT -> dotted ICD-10 codes
    lists: list[dict] = field(default_factory=list)  # {policy_id, file, status} per list


def load_pairs(directory: Path = PAIRS_DIR) -> PairLists:
    out = PairLists()
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        codes = {dotted(d["code"]) for d in data["diagnoses"]}
        for cpt in data["cpt"]:
            out.supported.setdefault(cpt, set()).update(codes)
        out.lists.append({"policy_id": data["policy_id"], "file": path.relative_to(ROOT).as_posix(),
                          "status": data["review"]["status"]})
    return out
