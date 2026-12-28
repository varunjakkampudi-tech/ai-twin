"""Admin console: health, errors, orders, tickets, analytics, invoices.

Stdlib-only, shares the SaaS SQLite connection. Admin access is an
email allowlist (``ADMIN_EMAILS`` env, comma-separated; defaults to
the owner's personal + business mailboxes). Every admin read/write is
audit-logged. Error rate target: <0.5% (alert flag at/above it).
No secrets, OTP codes or tokens are ever stored in these tables:
messages are scrubbed and identifiers are ids/emails only.
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone

log = logging.getLogger("ai-twin-backend")
DEFAULT_ADMIN_EMAILS = ("varun.jakkampudi14@gmail.com", "hello@viswatra.com")
ERROR_RATE_TARGET_PCT = 0.5
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SECRET_RE = re.compile(
    r"(?i)(bearer\s+\S+|re_[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{8,}|"
    r"(?:otp|code|token|secret|password|api[_-]?key)\s*[:=]\s*\S+)")
TICKET_STATUSES = ("open", "in_progress", "waiting_user", "resolved", "closed")
TICKET_PRIORITIES = ("low", "normal", "high", "urgent")

DDL = """
CREATE TABLE IF NOT EXISTS api_events(
  id TEXT PRIMARY KEY, ts REAL, method TEXT, route TEXT, status INTEGER,
  latency_ms REAL, user_id TEXT DEFAULT '', workspace_id TEXT DEFAULT '',
  client_id TEXT DEFAULT '', error TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_api_ts ON api_events(ts);
CREATE INDEX IF NOT EXISTS idx_api_user ON api_events(user_id, ts);
CREATE TABLE IF NOT EXISTS error_events(
  id TEXT PRIMARY KEY, ts REAL, fingerprint TEXT, kind TEXT, message TEXT,
  route TEXT DEFAULT '', status INTEGER DEFAULT 0, user_id TEXT DEFAULT '',
  workspace_id TEXT DEFAULT '', client_id TEXT DEFAULT '',
  state TEXT DEFAULT 'open', occurrences INTEGER DEFAULT 1,
  first_seen REAL, last_seen REAL, resolved_at REAL, note TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_err_fp ON error_events(fingerprint);
CREATE INDEX IF NOT EXISTS idx_err_user ON error_events(user_id, ts);
CREATE TABLE IF NOT EXISTS support_tickets(
  id TEXT PRIMARY KEY, user_id TEXT, workspace_id TEXT DEFAULT '',
  subject TEXT, body TEXT, category TEXT DEFAULT 'general',
  priority TEXT DEFAULT 'normal', status TEXT DEFAULT 'open',
  created_at REAL, updated_at REAL, first_response_at REAL,
  resolved_at REAL);
CREATE TABLE IF NOT EXISTS ticket_messages(
  id TEXT PRIMARY KEY, ticket_id TEXT, author TEXT, body TEXT,
  created_at REAL);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, workspace_id TEXT, user_id TEXT DEFAULT '',
  plan TEXT, amount_inr REAL, status TEXT DEFAULT 'paid',
  provider TEXT DEFAULT '', provider_ref TEXT DEFAULT '',
  invoice_no TEXT UNIQUE, created_at REAL,
  idempotency_key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS analytics_events(
  id TEXT PRIMARY KEY, ts REAL, name TEXT, user_id TEXT DEFAULT '',
  workspace_id TEXT DEFAULT '', page TEXT DEFAULT '',
  props_json TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS cookie_consents(
  id TEXT PRIMARY KEY, ts REAL, user_id TEXT DEFAULT '',
  client_id TEXT DEFAULT '', necessary INTEGER DEFAULT 1,
  analytics INTEGER DEFAULT 0, marketing INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS announcements(
  id TEXT PRIMARY KEY, title TEXT, body TEXT, level TEXT DEFAULT 'info',
  active INTEGER DEFAULT 1, created_at REAL);
CREATE TABLE IF NOT EXISTS feature_flags(
  name TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, updated_at REAL,
  rollout_pct INTEGER DEFAULT 100, description TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS admin_audit(
  id TEXT PRIMARY KEY, ts REAL, admin_email TEXT, action TEXT,
  target TEXT DEFAULT '');
"""


def _csv_safe(v):
    """Neutralise spreadsheet formula injection in CSV exports."""
    t=str(v if v is not None else "")
    return "'"+t if t[:1] in ("=","+","-","@","\t","\r") else t

def _like(v):
    return str(v or "").replace("\\","\\\\").replace("%","\\%").replace("_","\\_")

def _int(v,default,lo,hi):
    if isinstance(v,bool): return default
    try: return max(lo,min(int(v),hi))
    except (TypeError,ValueError): return default

def scrub(text, limit=500):
    return _SECRET_RE.sub("[redacted]", str(text or ""))[:limit]
def scrub_obj(obj, depth=0):
    if depth>8: return "[redacted]"
    if isinstance(obj,dict):
        return {str(k)[:80]: ("[redacted]" if re.search(r"(?i)(secret|password|api[_-]?key|token|credential)",str(k)) else scrub_obj(v,depth+1)) for k,v in list(obj.items())[:50]}
    if isinstance(obj,(list,tuple)): return [scrub_obj(v,depth+1) for v in obj[:50]]
    if isinstance(obj,str): return scrub(obj,500)
    return obj if isinstance(obj,(int,float,bool)) or obj is None else scrub(obj,200)
def _valid_date(date):
    if not date: return True
    try:
        from datetime import datetime as _dt
        return _dt.strptime(str(date),"%Y-%m-%d").strftime("%Y-%m-%d")==str(date)
    except Exception: return False
def _day_bounds(date):
    from datetime import datetime as _dt, timezone as _tz
    start=_dt.strptime(str(date),"%Y-%m-%d").replace(tzinfo=_tz.utc).timestamp()
    return start,start+86400


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def _day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


class AdminConsole:
    def __init__(self, db, lock, admin_emails=None, health_provider=None,
                 started_at=None):
        self.db, self.lock = db, lock
        raw = admin_emails
        if raw is None:
            raw = os.environ.get("ADMIN_EMAILS", "")
        emails = [e.strip().lower() for e in str(raw).split(",")
                  if e.strip()] if isinstance(raw, str) else \
            [str(e).strip().lower() for e in (raw or [])]
        self.admin_emails = tuple(emails) or DEFAULT_ADMIN_EMAILS
        self.health_provider = health_provider
        self.started_at = started_at or time.time()
        with self.lock:
            self.db.executescript(DDL)
            if getattr(self.db, "engine", "sqlite") == "postgres":
                col = self._one("SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='orders' AND column_name='amount_inr'")
                if col and col["data_type"] == "integer":
                    self.db.execute("ALTER TABLE orders ALTER COLUMN amount_inr TYPE DOUBLE PRECISION")
            cols=self._columns("orders")
            if "idempotency_key" not in cols:
                self.db.execute("ALTER TABLE orders ADD COLUMN idempotency_key TEXT")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_idem ON orders(idempotency_key) WHERE idempotency_key IS NOT NULL")
            fcols=self._columns("feature_flags")
            if "rollout_pct" not in fcols: self.db.execute("ALTER TABLE feature_flags ADD COLUMN rollout_pct INTEGER DEFAULT 100")
            if "description" not in fcols: self.db.execute("ALTER TABLE feature_flags ADD COLUMN description TEXT DEFAULT ''")
            self.db.commit()

    def _columns(self, table):
        if getattr(self.db, "engine", "sqlite") == "postgres":
            return [r["column_name"] for r in self.db.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name=?", (table,)).fetchall()]
        return [r[1] for r in self.db.execute(f"PRAGMA table_info({table})")]
    # -- helpers ------------------------------------------------------
    def _all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        with self.lock:
            row = self.db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def _net_revenue(self, orders):
        # Ex-GST rupees, excluding refund-event mirror rows and retaining
        # the remaining paid value of a partially refunded purchase.
        refund_keys = {r["idempotency_key"] for r in self._all(
            "SELECT idempotency_key FROM billing_events WHERE LOWER(event) LIKE '%refund%'")}
        refunds = {r["order_id"]: int(r["amount"] or 0) for r in self._all(
            "SELECT order_id,SUM(amount_paise) amount FROM refund_requests WHERE status='processed' GROUP BY order_id")}
        gross_paise = 0
        for order in orders:
            if (order["status"] not in ("paid", "partially_refunded", "refunded")
                    or order["idempotency_key"] in refund_keys):
                continue
            collected = round(float(order["amount_inr"]) * 118)
            gross_paise += max(0, collected - refunds.get(order["id"], 0)) if order["status"] != "refunded" else 0
        return round(gross_paise / 118, 2)

    def is_admin(self, user):
        return bool(user) and str(user.get("email", "")).lower() \
            in self.admin_emails

    def _audit(self, user, action, target=""):
        with self.lock:
            self.db.execute("INSERT INTO admin_audit VALUES(?,?,?,?,?)",
                            (uuid.uuid4().hex, time.time(),
                             user.get("email", ""), action, str(target)[:200]))
            self.db.commit()

    # -- recording (called by app/saas, never raises) ------------------
    def record_api(self, method, route, status, latency_ms=0.0,
                   user_id="", workspace_id="", client_id="", error=""):
        try:
            with self.lock:
                self.db.execute(
                    "INSERT INTO api_events VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, time.time(), str(method)[:10],
                     str(route)[:200], int(status), float(latency_ms or 0),
                     str(user_id or "")[:64], str(workspace_id or "")[:64],
                     str(client_id or "")[:64], scrub(error, 200)))
                self.db.commit()
            if int(status) >= 400:
                self.record_error(
                    "api", f"{method} {route} -> {status} {error}".strip(),
                    route=route, status=status, user_id=user_id,
                    workspace_id=workspace_id, client_id=client_id)
        except Exception as exc:
            # Telemetry must never break the request it describes.
            log.warning("admin record_api failed: %s", type(exc).__name__)

    def record_error(self, kind, message, route="", status=0, user_id="",
                     workspace_id="", client_id=""):
        message = scrub(message)
        status=_int(status,0,0,599); kind=str(kind or "error")[:40]; route=str(route or "")[:200]
        fp = hashlib.sha256(
            f"{kind}|{route}|{status}|{message}".encode()).hexdigest()[:32]
        now = time.time()
        with self.lock:
            row = self.db.execute(
                "SELECT id FROM error_events WHERE fingerprint=? "
                "AND state='open'", (fp,)).fetchone()
            if row:
                self.db.execute(
                    "UPDATE error_events SET occurrences=occurrences+1,"
                    "last_seen=?,ts=? WHERE id=?", (now, now, row[0]))
                eid = row[0]
            else:
                eid = uuid.uuid4().hex
                self.db.execute(
                    "INSERT INTO error_events VALUES(?,?,?,?,?,?,?,?,?,?,"
                    "'open',1,?,?,NULL,'')",
                    (eid, now, fp, str(kind)[:40], message,
                     str(route)[:200], _int(status,0,0,599),
                     str(user_id or "")[:64],
                     str(workspace_id or "")[:64],
                     str(client_id or "")[:64], now, now))
            self.db.commit()
        return eid

    def record_signin(self, email, ok, reason=""):
        self.record_api("POST", "/v1/saas/auth/verify",
                        200 if ok else 401, 0, client_id=_hash_email(email),
                        error="" if ok else f"signin_failed:{reason}")
        if not ok:
            self.record_error("signin", f"Sign-in failed: {reason}",
                              route="/v1/saas/auth/verify", status=401,
                              client_id=_hash_email(email))

    # -- metrics / health ----------------------------------------------
    def metrics(self, window_hours=24):
        window_hours=_int(window_hours,24,1,720)
        since = time.time() - window_hours * 3600
        rows = self._all(
            "SELECT status, latency_ms, route, ts FROM api_events "
            "WHERE ts>=?", (since,))
        total = len(rows)
        errors = sum(1 for r in rows if r["status"] >= 400)
        server_errors = sum(1 for r in rows if r["status"] >= 500)
        rate = round(100.0 * errors / total, 3) if total else None
        lat = sorted(r["latency_ms"] for r in rows if r["latency_ms"])
        def pct(p):
            return round(lat[min(len(lat) - 1, int(p * len(lat)))], 1) \
                if lat else None
        by_route = {}
        for r in rows:
            b = by_route.setdefault(r["route"], {"total": 0, "errors": 0})
            b["total"] += 1
            b["errors"] += 1 if r["status"] >= 400 else 0
        for b in by_route.values():
            b["error_rate_pct"] = round(100.0 * b["errors"] / b["total"], 3)
        signin = self._one(
            "SELECT SUM(status<400) ok, SUM(status>=400) failed "
            "FROM api_events WHERE route LIKE '%/auth/%' AND ts>=?",
            (since,)) or {}
        by_day = {}
        for r in rows:
            d = by_day.setdefault(_day(r["ts"]), {"total": 0, "errors": 0})
            d["total"] += 1
            d["errors"] += 1 if r["status"] >= 400 else 0
        return {
            "window_hours": window_hours, "requests_total": total,
            "errors_total": errors, "server_errors": server_errors,
            "error_rate_pct": rate,
            "success_rate_pct": round(100.0 - rate, 3) if total else None,
            "data_status": "ok" if total else "no_data",
            "client_errors": sum(1 for r in rows if 400 <= r["status"] < 500),
            "auth_errors": sum(1 for r in rows if r["status"] in (401, 403)),
            "server_error_rate_pct": (round(100.0 * server_errors / total, 3)
                                      if total else None),
            "error_rate_target_pct": ERROR_RATE_TARGET_PCT,
            "error_rate_alert": bool(total >= 20 and rate is not None
                                     and rate >= ERROR_RATE_TARGET_PCT),
            "latency_ms": {"p50": pct(0.50), "p95": pct(0.95),
                           "p99": pct(0.99)},
            "signin": {"ok": signin.get("ok") or 0,
                       "failed": signin.get("failed") or 0},
            "by_route": dict(sorted(by_route.items())),
            "by_day": dict(sorted(by_day.items())),
            "open_errors": (self._one(
                "SELECT COUNT(*) c FROM error_events WHERE state='open'")
                or {}).get("c", 0),
            "open_tickets": (self._one(
                "SELECT COUNT(*) c FROM support_tickets "
                "WHERE status IN ('open','in_progress','waiting_user')")
                or {}).get("c", 0),
        }

    def overview(self, user):
        self._audit(user, "overview")
        health = {}
        if self.health_provider:
            try:
                health = dict(self.health_provider() or {})
            except Exception:
                health = {"status": "degraded"}
        health.setdefault("status", "ok")
        health["uptime_seconds"] = int(time.time() - self.started_at)
        counts = {}
        # Explicit literal SQL per table: no string-built queries
        # anywhere, even from hardcoded names (SAST S608).
        for label, query in (
                ("users", "SELECT COUNT(*) c FROM users "
                          "WHERE deleted_at IS NULL"),
                ("workspaces", "SELECT COUNT(*) c FROM workspaces "
                               "WHERE deleted_at IS NULL"),
                ("orders", "SELECT COUNT(*) c FROM orders"),
                ("tickets", "SELECT COUNT(*) c FROM support_tickets")):
            try:
                counts[label] = (self._one(query) or {}).get("c", 0)
            except Exception:
                counts[label] = 0
        revenue = self._net_revenue(self._all("SELECT * FROM orders"))
        return 200, {"health": health, "metrics_24h": self.metrics(24),
                     "counts": counts, "revenue_inr": revenue,
                     "admin_email": user.get("email")}

    # -- errors ---------------------------------------------------------
    def list_errors(self, user, q="", date="", state=""):
        if not _valid_date(date): return 400, {"error":"date must be YYYY-MM-DD"}
        self._audit(user, "errors.list", q or date)
        sql = "SELECT * FROM error_events WHERE 1=1"
        args = []
        if state:
            sql += " AND state=?"; args.append(state)
        if q:
            sql += (" AND (message LIKE ? OR user_id=? OR client_id=? "
                    "OR workspace_id=? OR id=?)")
            args += [f"%{_like(q)}%", q, q, q, q]
            sql=sql.replace("message LIKE ?","message LIKE ? ESCAPE '\\'")
        if date:
            lo,hi=_day_bounds(date); sql+=" AND last_seen>=? AND last_seen<?"; args += [lo,hi]
        rows = self._all(sql + " ORDER BY last_seen DESC LIMIT 200", args)
        for r in rows:
            r["date"] = _day(r["last_seen"])
            r["last_seen_iso"] = _iso(r["last_seen"])
        return 200, {"errors": rows}

    def update_error(self, user, error_id, payload):
        state = payload.get("state")
        if state not in ("open", "resolved", "ignored"):
            return 400, {"error": "state must be open/resolved/ignored"}
        with self.lock:
            cur = self.db.execute(
                "UPDATE error_events SET state=?, note=?, resolved_at=? "
                "WHERE id=?",
                (state, scrub(payload.get("note", ""), 500),
                 time.time() if state == "resolved" else None, error_id))
            self.db.commit()
        if not cur.rowcount:
            return 404, {"error": "not found"}
        self._audit(user, "errors.update", error_id)
        return 200, {"ok": True, "id": error_id, "state": state}

    # -- user/client lookup (fix fast) ----------------------------------
    def lookup(self, user, q):
        self._audit(user, "lookup", q)
        q = str(q or "").strip()
        if not q:
            return 400, {"error": "q required (user id, client id, "
                                   "workspace id or email)"}
        found = self._all(
            "SELECT id,email,display_name,created_at,deleted_at FROM users "
            "WHERE id=? OR email LIKE ? ESCAPE '\\' LIMIT 10", (q, f"%{_like(q.lower())}%"))
        result = {"query": q, "users": found, "workspaces": [],
                  "errors": [], "tickets": [], "orders": [],
                  "recent_api": []}
        ids = [u["id"] for u in found] + [q]
        for uid in ids:
            result["workspaces"] += self._all(
                "SELECT w.id,w.name,w.plan,m.role FROM workspaces w "
                "JOIN memberships m ON m.workspace_id=w.id "
                "WHERE m.user_id=? OR w.id=?", (uid, q))
            result["errors"] += self._all(
                "SELECT * FROM error_events WHERE user_id=? OR client_id=? "
                "OR workspace_id=? ORDER BY last_seen DESC LIMIT 50",
                (uid, uid, q))
            result["tickets"] += self._all(
                "SELECT * FROM support_tickets WHERE user_id=? "
                "OR workspace_id=? ORDER BY created_at DESC LIMIT 50",
                (uid, q))
            result["orders"] += self._all(
                "SELECT * FROM orders WHERE user_id=? OR workspace_id=? "
                "ORDER BY created_at DESC LIMIT 50", (uid, q))
            result["recent_api"] += self._all(
                "SELECT ts,method,route,status,latency_ms,error "
                "FROM api_events WHERE user_id=? OR client_id=? "
                "OR workspace_id=? ORDER BY ts DESC LIMIT 50",
                (uid, uid, q))
        for key in ("workspaces", "errors", "tickets", "orders"):
            seen, dedup = set(), []
            for item in result[key]:
                if item["id"] not in seen:
                    seen.add(item["id"]); dedup.append(item)
            result[key] = dedup
        return 200, result

    # -- orders / invoices ----------------------------------------------
    def create_order(self, workspace_id, plan, amount_inr, provider="",
                     provider_ref="", user_id="", status="paid",
                     idempotency_key=None, commit=True):
        oid = uuid.uuid4().hex
        invoice_no = "INV-" + datetime.now(timezone.utc).strftime(
            "%Y%m") + "-" + oid[:8].upper()
        with self.lock:
            if idempotency_key:
                existing=self._one("SELECT * FROM orders WHERE idempotency_key=?",(idempotency_key,))
                if existing: return existing
            try:
                self.db.execute(
                    "INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (oid, workspace_id, user_id, plan, round(float(amount_inr), 2), status,
                     provider, str(provider_ref)[:120], invoice_no, time.time(), idempotency_key))
                if commit: self.db.commit()
            except Exception:
                if commit: self.db.rollback()
                if idempotency_key:
                    existing=self._one("SELECT * FROM orders WHERE idempotency_key=?",(idempotency_key,))
                    if existing: return existing
                raise
        return self._one("SELECT * FROM orders WHERE id=?", (oid,))

    def list_orders(self, user, q="", date=""):
        self._audit(user, "orders.list", q)
        if not _valid_date(date): return 400, {"error":"date must be YYYY-MM-DD"}
        sql="SELECT * FROM orders WHERE (workspace_id LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\' OR invoice_no LIKE ? ESCAPE '\\')"
        args=[f"%{_like(q)}%",f"%{_like(q)}%",f"%{_like(q)}%"]
        if date:
            lo,hi=_day_bounds(date); sql+=" AND created_at>=? AND created_at<?"; args += [lo,hi]
        rows = self._all(sql+" ORDER BY created_at DESC LIMIT 200", args)
        for r in rows:
            r["date"] = _day(r["created_at"])
        return 200, {"orders": rows,
                     "revenue_inr": self._net_revenue(rows)}

    def invoice(self, user, order_id):
        order = self._one("SELECT * FROM orders WHERE id=? OR invoice_no=?",
                          (order_id, order_id))
        if not order:
            return 404, {"error": "order not found"}
        self._audit(user, "invoice.download", order["invoice_no"])
        return 200, {"filename": f"{order['invoice_no']}.html",
                     "content_type": "text/html",
                     "html": render_invoice_html(order),
                     "order": order}

    # -- support tickets --------------------------------------------------
    def create_ticket(self, user, payload):
        subject = scrub(payload.get("subject", ""), 160).strip()
        body = scrub(payload.get("body", ""), 4000).strip()
        if not subject or not body:
            return 400, {"error": "subject and body required"}
        priority = payload.get("priority", "normal")
        if priority not in TICKET_PRIORITIES:
            priority = "normal"
        tid, now = uuid.uuid4().hex, time.time()
        with self.lock:
            self.db.execute(
                "INSERT INTO support_tickets VALUES(?,?,?,?,?,?,?,?,?,?,"
                "NULL,NULL)",
                (tid, user["id"],
                 self._verified_workspace(user, payload.get("workspace_id")),
                 subject, body,
                 str(payload.get("category", "general"))[:40],
                 priority, "open", now, now))
            self.db.commit()
        return 201, {"id": tid, "status": "open", "priority": priority}

    def list_tickets(self, user, admin=False, status=""):
        if admin:
            self._audit(user, "tickets.list", status)
            rows = self._all(
                "SELECT t.*, u.email FROM support_tickets t "
                "LEFT JOIN users u ON u.id=t.user_id "
                "WHERE (?='' OR t.status=?) ORDER BY t.created_at DESC "
                "LIMIT 200", (status, status))
        else:
            rows = self._all(
                "SELECT * FROM support_tickets WHERE user_id=? "
                "ORDER BY created_at DESC LIMIT 100", (user["id"],))
        return 200, {"tickets": rows}

    def ticket_detail(self, user, ticket_id, admin=False):
        row = self._one("SELECT * FROM support_tickets WHERE id=?",
                        (ticket_id,))
        if not row or (not admin and row["user_id"] != user["id"]):
            return 404, {"error": "not found"}
        msgs = self._all(
            "SELECT * FROM ticket_messages WHERE ticket_id=? "
            "ORDER BY created_at", (ticket_id,))
        return 200, {"ticket": row, "messages": msgs}

    def update_ticket(self, user, ticket_id, payload, admin=False):
        row = self._one("SELECT * FROM support_tickets WHERE id=?",
                        (ticket_id,))
        if not row or (not admin and row["user_id"] != user["id"]):
            return 404, {"error": "not found"}
        now = time.time()
        if payload.get("message") and row["status"]=="closed" and not admin:
            return 409, {"error": "ticket is closed"}
        if payload.get("message"):
            author = "support" if admin else "user"
            with self.lock:
                self.db.execute(
                    "INSERT INTO ticket_messages VALUES(?,?,?,?,?)",
                    (uuid.uuid4().hex, ticket_id, author,
                     scrub(payload["message"], 4000), now))
                self.db.execute("UPDATE support_tickets SET updated_at=? WHERE id=?",(now,ticket_id))
                if admin and not row["first_response_at"]:
                    self.db.execute(
                        "UPDATE support_tickets SET first_response_at=? "
                        "WHERE id=?", (now, ticket_id))
                self.db.commit()
        if admin and payload.get("status") in TICKET_STATUSES:
            status = payload["status"]
            with self.lock:
                self.db.execute(
                    "UPDATE support_tickets SET status=?, updated_at=?, "
                    "resolved_at=? WHERE id=?",
                    (status, now,
                     now if status in ("resolved", "closed") else None,
                     ticket_id))
                self.db.commit()
            self._audit(user, "tickets.update", ticket_id)
        return self.ticket_detail(user, ticket_id, admin=admin)

    # -- analytics / cookies ----------------------------------------------
    def record_analytics(self, user, payload, client_id=""):
        name = re.sub(r"[^a-z0-9_.\-]", "", str(
            payload.get("name", "")).lower())[:60]
        if not name:
            return 400, {"error": "event name required"}
        props = payload.get("props") if isinstance(
            payload.get("props"), dict) else {}
        props = scrub_obj(props)
        with self.lock:
            self.db.execute(
                "INSERT INTO analytics_events VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, time.time(), name,
                 (user or {}).get("id", ""),
                 self._verified_workspace(user, payload.get("workspace_id")),
                 str(payload.get("page", ""))[:120], json.dumps(props)))
            self.db.commit()
        return 201, {"ok": True}

    def _verified_workspace(self, user, workspace_id):
        wid = str(workspace_id or "")[:64]
        if not user or not wid:
            return ""
        row = self._one("SELECT role FROM memberships WHERE "
                        "workspace_id=? AND user_id=?",
                        (wid, user.get("id", "")))
        return wid if row else ""

    def analytics(self, user, days=30):
        self._audit(user, "analytics")
        days=_int(days,30,1,365)
        since = time.time() - days * 86400
        def count(sql, args=()):
            try:
                return (self._one(sql, args) or {}).get("c", 0)
            except Exception:
                return 0
        return 200, {
            "days": days,
            "signups": count("SELECT COUNT(*) c FROM users "
                             "WHERE created_at>=?", (since,)),
            "active_users": count(
                "SELECT COUNT(DISTINCT user_id) c FROM api_events "
                "WHERE ts>=? AND user_id!=''", (since,)),
            "workspaces": count("SELECT COUNT(*) c FROM workspaces "
                                "WHERE created_at>=?", (since,)),
            "paid_orders": count("SELECT COUNT(*) c FROM orders "
                                 "WHERE status='paid' AND created_at>=?",
                                 (since,)),
            "revenue_inr": self._net_revenue(self._all(
                "SELECT * FROM orders WHERE created_at>=?", (since,))),
            "usage_minutes": (self._one(
                "SELECT COALESCE(SUM(minutes),0) s FROM usage_events "
                "WHERE created_at>=?", (since,)) or {}).get("s", 0),
            "top_events": self._all(
                "SELECT name, COUNT(*) c FROM analytics_events "
                "WHERE ts>=? GROUP BY name ORDER BY c DESC LIMIT 20",
                (since,)),
            "top_pages": self._all(
                "SELECT page, COUNT(*) c FROM analytics_events "
                "WHERE ts>=? AND page!='' GROUP BY page ORDER BY c DESC "
                "LIMIT 20", (since,)),
            "cookie_consents": self._all(
                "SELECT analytics, marketing, COUNT(*) c "
                "FROM cookie_consents GROUP BY analytics, marketing"),
            "metrics": self.metrics(24),
        }

    def record_cookie_consent(self, user, payload, client_id=""):
        with self.lock:
            self.db.execute(
                "INSERT INTO cookie_consents VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, time.time(), (user or {}).get("id", ""),
                 str(client_id or payload.get("client_id", ""))[:64], 1,
                 1 if payload.get("analytics") else 0,
                 1 if payload.get("marketing") else 0))
            self.db.commit()
        return 201, {"ok": True, "necessary": True,
                     "analytics": bool(payload.get("analytics")),
                     "marketing": bool(payload.get("marketing"))}

    # -- logs download ------------------------------------------------------
    def logs_download(self, user, fmt="json", date=""):
        if not _valid_date(date): return 400, {"error":"date must be YYYY-MM-DD"}
        self._audit(user, "logs.download", fmt)
        if date:
            lo,hi=_day_bounds(date)
            rows = self._all("SELECT ts,method,route,status,latency_ms,user_id,workspace_id,client_id,error FROM api_events WHERE ts>=? AND ts<? ORDER BY ts DESC LIMIT 5000",(lo,hi))
        else:
            rows = self._all("SELECT ts,method,route,status,latency_ms,user_id,workspace_id,client_id,error FROM api_events ORDER BY ts DESC LIMIT 5000")
        for r in rows:
            r["date"] = _day(r["ts"]); r["time_iso"] = _iso(r["ts"])
            r["error"] = scrub(r["error"], 200)
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys())
                                    if rows else ["ts", "method", "route",
                                                  "status"])
            writer.writeheader(); writer.writerows({k:_csv_safe(v) for k,v in r.items()} for r in rows)
            return 200, {"filename": "ai-twin-logs.csv",
                         "content_type": "text/csv",
                         "content": buf.getvalue()}
        return 200, {"filename": "ai-twin-logs.json",
                     "content_type": "application/json",
                     "content": json.dumps(rows, indent=2)}

    def billing_reconciliation(self, user):
        """Durable reconciliation: billing_events vs orders vs subs."""
        self._audit(user, "billing.reconciliation")
        events=self._all("SELECT * FROM billing_events ORDER BY created_at")
        orders=self._all("SELECT * FROM orders ORDER BY created_at")
        by_key={o.get("idempotency_key"):o for o in orders if o.get("idempotency_key")}
        missing=[e["idempotency_key"] for e in events if e["idempotency_key"] not in by_key]
        orphan=[o["id"] for o in orders if o.get("idempotency_key") and o["idempotency_key"] not in {e["idempotency_key"] for e in events}]
        success_events = {"payment.captured", "order.paid", "subscription.activated",
                          "subscription.charged", "checkout.session.completed", "invoice.paid",
                          "invoice.payment_succeeded", "payment_intent.succeeded",
                          "checkout.session.async_payment_succeeded"}
        paid = [e for e in events if str(e["event"]).lower() in success_events]
        # A sale is still a historical sale after a partial/full refund.
        # Refund event mirror rows are not purchases: match only sale keys.
        paid_events = sum(round(float(e["amount_inr"] or 0) * 100) for e in paid) / 100
        paid_orders = sum(round(float(by_key[e["idempotency_key"]]["amount_inr"] or 0) * 100)
                          for e in paid if e["idempotency_key"] in by_key) / 100
        try:
            refunds=self._all("SELECT * FROM refund_requests ORDER BY created_at")
        except Exception:
            refunds=[]
        refund_processed=sum(int(r.get("amount_paise") or 0) for r in refunds if r.get("status")=="processed")
        refund_failed=[r["id"] for r in refunds if r.get("status")=="failed"]
        refund_orphan=[r["id"] for r in refunds if r.get("order_id") not in {o["id"] for o in orders} and r.get("workspace_id")!="deleted"]
        return 200, {"events":len(events),"orders":len(orders),
          "refunds":len(refunds),"refund_processed_paise":refund_processed,
          "refund_failed":refund_failed,"refund_orphan":refund_orphan,
          "missing_orders":missing,"orphan_orders":orphan,
          "paid_events_inr":paid_events,"paid_orders_inr":paid_orders,
          "net_collected_paise":round(paid_orders * 118) - refund_processed,
          "balanced": not missing and not orphan and not refund_orphan and paid_events==paid_orders}

    def retention_purge(self, user, days=90):
        """Purge telemetry past retention; audit/billing retained."""
        self._audit(user, "retention.purge", str(days))
        days=_int(days,90,1,3650); cutoff=time.time()-days*86400
        counts={}
        with self.lock:
            for table, query in (
                    ("api_events", "DELETE FROM api_events WHERE ts<?"),
                    ("error_events",
                     "DELETE FROM error_events WHERE ts<?"),
                    ("analytics_events",
                     "DELETE FROM analytics_events WHERE ts<?"),
                    ("cookie_consents",
                     "DELETE FROM cookie_consents WHERE ts<?"),
                    ("otp_codes",
                     "DELETE FROM otp_codes WHERE expires_at<?"),
                    ("feedback",
                     "DELETE FROM feedback WHERE created_at<?")):
                counts[table] = self.db.execute(
                    query, (cutoff,)).rowcount
            # Expired holds release their slot; terminal bookings and
            # delivered outbox rows past retention are deleted. Dead
            # letters are kept for operator action, never auto-purged.
            counts["bookings_expired_released"]=self.db.execute("UPDATE bookings SET status='expired',updated_at=? WHERE status='held' AND expires_at<=?",(time.time(),time.time())).rowcount
            counts["bookings"]=self.db.execute("DELETE FROM bookings WHERE status IN ('expired','cancelled') AND updated_at<?",(cutoff,)).rowcount
            counts["outbox_events"]=self.db.execute("DELETE FROM outbox_events WHERE status='delivered' AND updated_at<?",(cutoff,)).rowcount
            counts["auth_tokens"]=self.db.execute("DELETE FROM auth_tokens WHERE expires_at<?",(cutoff,)).rowcount
            counts["invites"]=self.db.execute("DELETE FROM invites WHERE expires_at<? AND accepted_at IS NULL",(cutoff,)).rowcount
            self.db.commit()
        return 200, {"ok":True,"retention_days":days,"purged":counts}

    # -- master checklist extras ---------------------------------------
    def alerts(self, user):
        self._audit(user, "alerts")
        m = self.metrics(24)
        out = []
        try:
            from .observability import evaluate_alerts
        except ImportError:
            from observability import evaluate_alerts
        for a in evaluate_alerts({"total_requests":m["requests_total"],
                "error_rate_pct":m["error_rate_pct"],
                "latency_ms":m["latency_ms"],"signin":m["signin"]}):
            if a["kind"] not in ("error_rate","signin_failures"):
                out.append(a)
        if m["error_rate_alert"]:
            out.append({"level": "critical", "kind": "error_rate",
                        "message": f"Error rate {m['error_rate_pct']}% "
                                   f">= {ERROR_RATE_TARGET_PCT}% target"})
        if m["signin"]["failed"] >= 10:
            out.append({"level": "warning", "kind": "signin_failures",
                        "message": f"{m['signin']['failed']} failed "
                                   "sign-ins in 24h"})
        urgent = (self._one("SELECT COUNT(*) c FROM support_tickets "
                            "WHERE priority='urgent' AND status IN "
                            "('open','in_progress')") or {}).get("c", 0)
        if urgent:
            out.append({"level": "warning", "kind": "urgent_tickets",
                        "message": f"{urgent} urgent open ticket(s)"})
        return 200, {"alerts": out, "metrics_24h": m}

    def audit_log(self, user):
        rows = self._all("SELECT * FROM admin_audit ORDER BY ts DESC "
                         "LIMIT 200")
        return 200, {"entries": rows}

    def list_users(self, user, q=""):
        self._audit(user, "users.list", q)
        rows = self._all(
            "SELECT id,email,display_name,created_at,deleted_at FROM users "
            "WHERE email LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\' ORDER BY created_at DESC "
            "LIMIT 200", (f"%{_like(q)}%", f"%{_like(q)}%"))
        return 200, {"users": rows}

    def export_users_csv(self, user):
        self._audit(user, "users.export")
        rows = self.list_users(user)[1]["users"]
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=["id", "email",
                                "display_name", "created_at", "deleted_at"])
        writer.writeheader(); writer.writerows({k:_csv_safe(v) for k,v in r.items()} for r in rows)
        return 200, {"filename": "ai-twin-users.csv",
                     "content_type": "text/csv", "content": buf.getvalue()}

    def suspend_user(self, user, user_id, suspend=True):
        self._audit(user, "users.suspend" if suspend else "users.restore",
                    user_id)
        with self.lock:
            row=self.db.execute("SELECT email,deleted_at FROM users WHERE id=?",(user_id,)).fetchone()
            if not row:
                return 404, {"error": "user not found"}
            if str(row[0]).endswith("@invalid"):
                return 409, {"error": "account deleted; cannot suspend/restore"}
            if user.get("id")==user_id and suspend:
                return 409, {"error": "admin cannot suspend themselves"}
            if suspend:
                self.db.execute("UPDATE users SET deleted_at=? WHERE id=?",
                                (time.time(), user_id))
                self.db.execute("UPDATE auth_tokens SET revoked_at=? "
                                "WHERE user_id=?", (time.time(), user_id))
            else:
                self.db.execute("UPDATE users SET deleted_at=NULL "
                                "WHERE id=?", (user_id,))
            self.db.commit()
        return 200, {"ok": True, "user_id": user_id, "suspended": suspend}

    def revoke_sessions(self, user, user_id):
        self._audit(user, "users.revoke_sessions", user_id)
        with self.lock:
            cur = self.db.execute(
                "UPDATE auth_tokens SET revoked_at=? WHERE user_id=? "
                "AND revoked_at IS NULL", (time.time(), user_id))
            self.db.commit()
        return 200, {"ok": True, "revoked": cur.rowcount}

    def update_order(self, user, order_id, payload):
        status = payload.get("status")
        if status not in ("paid", "refunded", "partially_refunded", "failed", "pending"):
            return 400, {"error": "invalid order status"}
        self._audit(user, "orders.update", order_id)
        with self.lock:
            cur = self.db.execute("UPDATE orders SET status=? WHERE id=?",
                                  (status, order_id))
            self.db.commit()
        if not cur.rowcount:
            return 404, {"error": "not found"}
        return 200, {"ok": True, "id": order_id, "status": status}

    def announcements(self, user=None, payload=None):
        if payload is not None:
            self._audit(user, "announcements.create")
            aid = uuid.uuid4().hex
            with self.lock:
                self.db.execute(
                    "INSERT INTO announcements VALUES(?,?,?,?,1,?)",
                    (aid, scrub(payload.get("title", ""), 160),
                     scrub(payload.get("body", ""), 1000),
                     str(payload.get("level", "info"))[:20], time.time()))
                self.db.commit()
            return 201, {"id": aid}
        return 200, {"announcements": self._all(
            "SELECT * FROM announcements WHERE active=1 "
            "ORDER BY created_at DESC LIMIT 20")}

    def flag_enabled(self, name, subject=""):
        row=self._one("SELECT * FROM feature_flags WHERE name=?",(str(name).lower(),))
        if not row or not row.get("enabled"): return False
        pct=_int(row.get("rollout_pct"),100,0,100)
        if pct>=100: return True
        if pct<=0: return False
        bucket=int(hashlib.sha256(f"{name}:{subject}".encode()).hexdigest()[:8],16)%100
        return bucket<pct
    def feature_flags(self, user=None, payload=None):
        if payload is not None:
            name = re.sub(r"[^a-z0-9_\-]", "", str(
                payload.get("name", "")).lower())[:60]
            if not name or not re.fullmatch(r"[a-z][a-z0-9_\-]{1,59}", name):
                return 400, {"error": "flag name must start with a letter (a-z0-9_-)"}
            if not isinstance(payload.get("enabled"), bool):
                return 400, {"error": "enabled must be boolean"}
            rollout=payload.get("rollout_pct",100)
            if isinstance(rollout,bool) or not isinstance(rollout,int) or not 0<=rollout<=100:
                return 400, {"error": "rollout_pct must be integer 0..100"}
            self._audit(user, "flags.update", name)
            with self.lock:
                self.db.execute(
                    "INSERT INTO feature_flags VALUES(?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled,rollout_pct=excluded.rollout_pct,description=excluded.description,updated_at=excluded.updated_at",
                    (name, 1 if payload.get("enabled") else 0, time.time(), rollout, scrub(payload.get("description",""),200)))
                self.db.commit()
            return 200, {"name": name, "enabled": payload["enabled"], "rollout_pct": rollout}
        return 200, {"flags": self._all("SELECT * FROM feature_flags ORDER BY name")}

    def system_info(self, user):
        self._audit(user, "system")
        import platform as _platform
        tables = {}
        for t, query in (
                ("users", "SELECT COUNT(*) c FROM users"),
                ("workspaces", "SELECT COUNT(*) c FROM workspaces"),
                ("api_events", "SELECT COUNT(*) c FROM api_events"),
                ("error_events", "SELECT COUNT(*) c FROM error_events"),
                ("support_tickets",
                 "SELECT COUNT(*) c FROM support_tickets"),
                ("orders", "SELECT COUNT(*) c FROM orders"),
                ("analytics_events",
                 "SELECT COUNT(*) c FROM analytics_events"),
                ("bookings", "SELECT COUNT(*) c FROM bookings"),
                ("outbox_events",
                 "SELECT COUNT(*) c FROM outbox_events"),
                ("feedback", "SELECT COUNT(*) c FROM feedback")):
            try:
                tables[t] = (self._one(query) or {}).get("c", 0)
            except Exception:
                tables[t] = 0
        sha=os.environ.get("AI_TWIN_DEPLOY_SHA","").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{7,64}", sha): sha=""
        return 200, {"deploy_sha": sha or None,
                     "python": _platform.python_version(),
                     "platform": _platform.system(),
                     "uptime_seconds": int(time.time() - self.started_at),
                     "tables": tables,
                     "error_rate_target_pct": ERROR_RATE_TARGET_PCT}


def _hash_email(email):
    return hashlib.sha256(str(email or "").lower().encode()).hexdigest()[:16]


def render_invoice_html(order):
    taxable = float(order["amount_inr"])  # plan price is ex-GST
    gst = round(taxable * 0.18, 2)
    total = round(taxable + gst, 2)
    e = lambda v: html.escape(str(v if v is not None else ""))
    date = _day(order["created_at"])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{e(order['invoice_no'])} — AI Twin invoice</title>
<style>body{{font-family:system-ui,sans-serif;margin:40px;color:#10233f}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccd6e4;
padding:10px;text-align:left}}.r{{text-align:right}}
@media print{{button{{display:none}}}}</style></head><body>
<h1>AI Twin — Tax Invoice</h1>
<p>Viswatra Technologies · Hitech City, Hyderabad, India<br>
GSTIN: to be added on registration · Invoice {e(order['invoice_no'])}
· Date {e(date)} · Status {e(order['status'])}</p>
<p>Billed to workspace: {e(order['workspace_id'])}<br>
Provider: {e(order['provider'] or '—')} · Reference:
{e(order['provider_ref'] or '—')}</p>
<table><tr><th>Description</th><th class="r">Amount (₹)</th></tr>
<tr><td>AI Twin {e(order['plan'])} plan</td><td class="r">{taxable:,.2f}</td></tr>
<tr><td>GST (18%)</td><td class="r">{gst:,.2f}</td></tr>
<tr><th>Total (incl. GST)</th><th class="r">₹{total:,.2f}</th></tr></table>
<p>Amount in INR. This is a computer-generated invoice.</p>
<button onclick="window.print()">Print / save as PDF</button>
</body></html>"""
