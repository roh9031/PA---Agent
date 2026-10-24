"""Postgres connection settings for local scripts, read from the environment or .env.

PGHOST / PGPORT default to localhost:5432 (the docker compose postgres service); the user, password and
database come from POSTGRES_USER / POSTGRES_PASSWORD / POSTGRES_DB.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _dotenv(path: Path = ROOT / ".env") -> dict[str, str]:
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def conninfo() -> str:
    env = {**_dotenv(), **os.environ}
    missing = [k for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB") if not env.get(k)]
    if missing:
        raise SystemExit(f"missing {missing}: copy .env.example to .env (see README)")
    return (f"host={env.get('PGHOST', 'localhost')} port={env.get('PGPORT', '5432')} "
            f"user={env['POSTGRES_USER']} password={env['POSTGRES_PASSWORD']} "
            f"dbname={env['POSTGRES_DB']}")


def connect():
    import psycopg  # imported here so code that only parses files does not need it

    return psycopg.connect(conninfo())
