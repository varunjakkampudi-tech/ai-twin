"""Postgres connection adapter (psycopg) for the SaaS store.

Translates the store's SQLite-flavoured SQL to Postgres: ``?``
placeholders, INSERT OR IGNORE/REPLACE, BEGIN IMMEDIATE, PRAGMA
no-ops, REAL columns. Rows support dict(row), row["col"] and
row[0] (sqlite3.Row parity; callers index single-column selects).
Fail-closed: missing driver or bad URL raises, never falls back,
and an INSERT OR REPLACE whose conflict target cannot be derived
raises instead of silently degrading to a plain INSERT (which
would fail on the second write with a uniqueness error).

Input contract: SQL is SQLite-flavoured, so a literal ``%`` is
data (e.g. ``LIKE '%/auth/%'``), never a psycopg placeholder.
Every literal ``%`` is escaped to ``%%`` for psycopg; ``?``,
``REAL`` and statement splitting only apply outside string
literals, quoted identifiers, comments and dollar-quoted bodies,
so ``';'``, ``'?'`` and ``DO $$ ...; ... $$`` survive intact.
"""
from __future__ import annotations
import re
from contextlib import contextmanager

# INSERT OR REPLACE needs a conflict target + update set, which are
# table-specific. Positional VALUES rely on DDL column order (the
# same assumption SQLite makes); an explicit column list in the
# statement overrides the column list but not the primary key.
# Keep in sync with the DDL in backend/saas.py / backend/admin.py.
_REPLACE_TABLES = {
    "memberships": (("workspace_id", "user_id"),
                    ("workspace_id", "user_id", "role")),
    "tenant_config": (("workspace_id",),
                      ("workspace_id", "config_json")),
    "checkout_orders": (("provider_ref",),
                        ("provider_ref", "workspace_id", "plan",
                         "provider", "amount_paise", "status",
                         "created_at", "expires_at", "paid_at")),
    "subscriptions": (("workspace_id",),
                      ("workspace_id", "plan", "status", "provider",
                       "provider_ref", "current_period_end")),
    "privacy_settings": (("user_id",), ("user_id", "settings_json")),
    "schema_migrations": (("version",), ("version", "applied_at")),
    "users": (("id",), ("id", "email", "display_name", "created_at",
                        "deleted_at")),
    "feature_flags": (("name",), ("name", "enabled", "updated_at",
                                  "rollout_pct", "description")),
}

_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _segments(sql: str):
    """Yield (is_code, text) segments; literals/comments/dollar-quoted
    bodies are not code, so ``?``/``;``/``REAL`` inside them are data."""
    i, n, start = 0, len(sql), 0
    while i < n:
        ch = sql[i]
        end = None
        if ch in "'\"":
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if sql[j + 1:j + 2] == ch:  # '' / "" escape
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            end = j
        elif sql.startswith("--", i):
            nl = sql.find("\n", i)
            end = n if nl == -1 else nl
        elif sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            end = j
        elif ch == "$":
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                close = sql.find(m.group(0), m.end())
                end = n if close == -1 else close + len(m.group(0))
        if end is None:
            i += 1
            continue
        if start < i:
            yield True, sql[start:i]
        yield False, sql[i:end]
        i = start = end
    if start < n:
        yield True, sql[start:]


def split_script(script: str) -> list:
    """Split a script on top-level ``;`` only (not inside literals,
    comments or dollar-quoted bodies such as RLS ``DO $$`` blocks)."""
    stmts, buf = [], []
    for is_code, text in _segments(script):
        if not is_code:
            buf.append(text)
            continue
        parts = text.split(";")
        for k, part in enumerate(parts):
            if k:
                stmts.append("".join(buf))
                buf = []
            buf.append(part)
    stmts.append("".join(buf))
    return [s for s in stmts if s.strip()]


class _Row(dict):
    __slots__ = ()
    def keys(self): return list(super().keys())
    def __getitem__(self, key):
        if isinstance(key, (int, slice)) and not isinstance(key, bool):
            return list(super().values())[key]
        return super().__getitem__(key)


class _Cursor:
    def __init__(self, cur): self._cur = cur
    @property
    def rowcount(self): return self._cur.rowcount
    def _no_result(self):
        # psycopg raises on fetch after INSERT/UPDATE/DDL; sqlite3
        # returns None/[]. A missing attribute (test fakes) is not
        # evidence of "no result", only an explicit None is.
        return getattr(self._cur, "description", True) is None
    def fetchone(self):
        if self._no_result():
            return None
        r = self._cur.fetchone()
        return _Row(r) if r is not None else None
    def fetchall(self):
        if self._no_result():
            return []
        return [_Row(r) for r in self._cur.fetchall()]
    def __iter__(self): return iter(self.fetchall())


def _code_only(sql: str) -> str:
    return "".join(t for is_code, t in _segments(sql) if is_code)


def translate(sql: str) -> str:
    s = sql.strip()
    if re.match(r"(?is)pragma\b", s):
        return "SELECT 1 WHERE false"
    if re.fullmatch(r"(?is)begin\s+(immediate|exclusive|deferred)\s*;?", s):
        # psycopg already opens a transaction implicitly; BEGIN here
        # is a no-op warning in Postgres, not an error. It does not
        # take SQLite's reserved lock -- callers needing mutual
        # exclusion must rely on unique constraints / row locks.
        return "BEGIN"
    suffix = ""
    m = re.match(
        r"(?is)insert\s+or\s+(ignore|replace)\s+into\s+"
        r"(?:\"?[\w]+\"?\.)?\"?([\w]+)\"?\s*(\([^)]*\))?", s)
    if m and "on conflict" not in _code_only(s).lower():
        mode, table, collist = m.group(1).lower(), m.group(2).lower(), m.group(3)
        # Rebuild from the table name (dropping any schema qualifier
        # and the closing quote of a quoted identifier).
        tail = s[m.end(2):]
        if tail.startswith('"'):
            tail = tail[1:]
        # Preserve the token boundary; stripping whitespace without
        # restoring it produced invalid e.g. schema_migrationsVALUES.
        s = "INSERT INTO " + table + " " + tail.lstrip()
        # Drop a trailing statement terminator before appending.
        s = re.sub(r";\s*$", "", s)
        if mode == "ignore":
            # Note: Postgres ON CONFLICT only absorbs uniqueness
            # violations; SQLite OR IGNORE also absorbs NOT NULL /
            # CHECK failures, which will still raise here (safer).
            suffix = " ON CONFLICT DO NOTHING"
        else:
            if table not in _REPLACE_TABLES:
                raise ValueError(
                    f"INSERT OR REPLACE into {table!r} has no known "
                    "Postgres conflict target; add it to "
                    "_REPLACE_TABLES in backend/postgres.py")
            pk, columns = _REPLACE_TABLES[table]
            if collist:
                columns = tuple(c.strip().strip('"').lower()
                                for c in collist[1:-1].split(",") if c.strip())
                if not set(pk) <= set(columns):
                    raise ValueError(
                        f"INSERT OR REPLACE into {table!r} must list "
                        f"its primary key {pk} to upsert in Postgres")
            updates = [c for c in columns if c not in pk]
            if updates:
                suffix = (" ON CONFLICT (%s) DO UPDATE SET %s"
                          % (", ".join(pk),
                             ", ".join(f"{c}=EXCLUDED.{c}" for c in updates)))
            else:
                suffix = " ON CONFLICT DO NOTHING"
    elif (re.match(r"(?is)insert\s+into\s+(?:\"?[\w]+\"?\.)?\"?schema_migrations\"?\b", s)
          and "on conflict" not in _code_only(s).lower()):
        s = re.sub(r";\s*$", "", s)
        suffix = " ON CONFLICT DO NOTHING"
    # Escape literal % for psycopg everywhere (including inside
    # string literals such as LIKE '%/auth/%'), then translate
    # placeholders/types in code segments only.
    s = s.replace("%", "%%")
    out = []
    for is_code, text in _segments(s):
        if is_code:
            text = re.sub(r"\bREAL\b", "DOUBLE PRECISION", text,
                          flags=re.IGNORECASE)
            text = text.replace("?", "%s")
        out.append(text)
    return "".join(out) + suffix


class PostgresConnection:
    engine = "postgres"
    def __init__(self, url: str):
        if not isinstance(url, str) or not url.strip().startswith(
                ("postgres://", "postgresql://")):
            raise RuntimeError("DATABASE_URL must be postgres:// for Postgres mode")
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("psycopg driver required for Postgres mode (pip install psycopg[binary])") from exc
        self._conn = psycopg.connect(url.strip(), row_factory=dict_row, autocommit=False)
    def execute(self, sql, args=()):
        cur = self._conn.cursor()
        cur.execute(translate(sql), tuple(args) if args else ())
        return _Cursor(cur)
    def executescript(self, script):
        cur = self._conn.cursor()
        try:
            for stmt in split_script(script):
                cur.execute(translate(stmt))
        except Exception:
            # A failed DDL script must not leave the connection in
            # Postgres' aborted-transaction state (every later
            # statement would fail until rollback), and a partially
            # applied migration must not be committed by a later
            # unrelated commit() call.
            self._conn.rollback()
            raise
        return _Cursor(cur)
    def validate_tenant_role(self, role):
        """Global operations deliberately use a separate service identity;
        tenant requests switch to a non-login, non-bypass role."""
        row = self.execute(
            "SELECT rolname, rolsuper, rolbypassrls, rolcanlogin, "
            "pg_has_role(current_user, oid, 'MEMBER') AS member "
            "FROM pg_roles WHERE rolname=?", (role,)).fetchone()
        service = self.execute(
            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        self.commit()
        if (not row or not service or row["rolname"] == service["rolname"]
                or row["rolsuper"] or row["rolbypassrls"] or row["rolcanlogin"]
                or not row["member"] or not (service["rolsuper"] or service["rolbypassrls"])):
            raise RuntimeError("invalid PostgreSQL tenant/service role configuration")
        if service["rolsuper"]:
            raise RuntimeError("PostgreSQL application service must not be a superuser")

    @contextmanager
    def tenant_scope(self, role, workspace_id):
        from psycopg import sql
        # Caller holds the service lock for the whole request. Session
        # scope survives the application's existing internal commits.
        self.rollback()
        try:
            self._conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            self.execute("SELECT set_config('app.workspace_id', ?, false)", (workspace_id,))
            self.commit()
            yield
        finally:
            # Never return a connection with a previous tenant's role/GUC.
            try:
                self.rollback()
                self.execute("RESET ROLE")
                self.execute("SELECT set_config('app.workspace_id', '', false)")
                self.commit()
            except Exception:
                self.close()
                raise

    def commit(self): self._conn.commit()
    def rollback(self): self._conn.rollback()
    def close(self): self._conn.close()
