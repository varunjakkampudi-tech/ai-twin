"""Postgres connection adapter (psycopg) for the SaaS store.

Translates the store's SQLite-flavoured SQL to Postgres: ``?``
placeholders, INSERT OR IGNORE/REPLACE, BEGIN IMMEDIATE, PRAGMA
no-ops, REAL columns. Rows support dict(row) and row["col"].
Fail-closed: missing driver or bad URL raises, never falls back.
"""
from __future__ import annotations
import re

class _Row(dict):
    __slots__ = ()
    def keys(self): return list(super().keys())

class _Cursor:
    def __init__(self, cur): self._cur = cur
    @property
    def rowcount(self): return self._cur.rowcount
    def fetchone(self):
        r = self._cur.fetchone()
        return _Row(r) if r is not None else None
    def fetchall(self): return [_Row(r) for r in self._cur.fetchall()]
    def __iter__(self): return iter(self.fetchall())

def translate(sql: str) -> str:
    s = sql.strip()
    if s.upper().startswith("PRAGMA"):
        return "SELECT 1 WHERE false"
    if s.upper() == "BEGIN IMMEDIATE":
        return "BEGIN"
    s = re.sub(r"\bREAL\b", "DOUBLE PRECISION", s)
    s = s.replace("INSERT OR IGNORE INTO", "INSERT INTO")
    if "INSERT INTO" in s.upper() and "schema_migrations" in s and "ON CONFLICT" not in s.upper():
        s = s.rstrip(";") + " ON CONFLICT DO NOTHING"
    # INSERT OR REPLACE -> upsert on first column conflict is table-specific;
    # handled by callers via ON CONFLICT in Postgres DDL deployments.
    s = s.replace("INSERT OR REPLACE INTO", "INSERT INTO")
    # ? placeholders -> %s (no literal ? in our SQL)
    s = s.replace("?", "%s")
    return s

class PostgresConnection:
    engine = "postgres"
    def __init__(self, url: str):
        if not url.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("DATABASE_URL must be postgres:// for Postgres mode")
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("psycopg driver required for Postgres mode (pip install psycopg[binary])") from exc
        self._conn = psycopg.connect(url, row_factory=dict_row, autocommit=False)
    def execute(self, sql, args=()):
        cur = self._conn.cursor()
        cur.execute(translate(sql), tuple(args))
        return _Cursor(cur)
    def executescript(self, script):
        cur = self._conn.cursor()
        for stmt in script.split(";"):
            if stmt.strip():
                cur.execute(translate(stmt))
        return _Cursor(cur)
    def commit(self): self._conn.commit()
    def rollback(self): self._conn.rollback()
    def close(self): self._conn.close()
