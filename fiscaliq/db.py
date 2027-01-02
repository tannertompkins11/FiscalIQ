"""Connections and checksummed migrations."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re

import psycopg
from psycopg.rows import dict_row

SQL = Path(__file__).resolve().parent.parent / "sql"
MIGRATIONS = [SQL / "schema.sql", *sorted((SQL / "migrations").glob("*.sql"))]


def url():
    value = os.environ.get("FISCALIQ_DATABASE_URL")
    if not value:
        raise SystemExit("Set FISCALIQ_DATABASE_URL")
    return value


@contextmanager
def connect(dsn=None, read_only=False):
    """One transaction per block: commit on success, roll back on any exception."""
    with psycopg.connect(dsn or url(), row_factory=dict_row) as conn:
        conn.read_only = read_only
        if read_only:
            # Several statements that describe one total must all see the same data, even while a load commits.
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        # The planner overestimates the reporting views, so it would spend longer compiling them than running them.
        conn.execute("SET LOCAL jit = off")
        yield conn


def migrate(dsn=None, kind=None):
    """Apply pending migrations atomically. The dataset kind is chosen once and cannot change."""
    applied = []
    with connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('fiscaliq.migrate'))")
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migration (
            name text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())""")
        done = {r["name"]: r["sha256"] for r in conn.execute("SELECT name, sha256 FROM schema_migration")}
        for path in MIGRATIONS:
            text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
            digest = sha256(text.encode()).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise RuntimeError(f"{path.name} changed after it was applied")
                continue
            # The baseline file manages its own transaction; here the caller's transaction owns it.
            conn.execute(re.sub(r"(?m)^(BEGIN|COMMIT);\s*$", "", text))
            conn.execute("INSERT INTO schema_migration(name, sha256) VALUES (%s, %s)", (path.name, digest))
            applied.append(path.name)
        current = dataset_kind(conn)
        if current is None:
            if kind not in ("synthetic", "production"):
                raise ValueError("Choose a dataset kind: synthetic or production")
            conn.execute("INSERT INTO dataset(kind) VALUES (%s)", (kind,))
        elif kind and kind != current:
            raise ValueError(f"This database is permanently {current}")
    return applied


def dataset_kind(conn):
    row = conn.execute("SELECT kind FROM dataset").fetchone()
    return row and row["kind"]
