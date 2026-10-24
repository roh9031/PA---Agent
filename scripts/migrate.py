"""Apply db/migrations/*.sql in filename order, each once, recording them in schema_migrations.

Usage:
    python scripts/migrate.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.db import connect

MIGRATIONS = Path(__file__).resolve().parent.parent / "db" / "migrations"


def main() -> int:
    with connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                     "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        conn.commit()
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.stem in done:
                print(f"skip   {path.name} (already applied)")
                continue
            with conn.transaction():  # a migration and its record succeed or fail together
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.stem,))
            print(f"apply  {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
