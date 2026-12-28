"""Multi-user SaaS layer: auth, workspaces, metering, billing hooks.

Stdlib-only. Persistence is SQLite (file or :memory:) with a
Postgres-ready schema/migration list (same table/column names; the
SQL dialect differences are isolated in ``POSTGRES_DDL``). OTP email
is sent through the real Resend API when ``RESEND_API_KEY`` and
``RESEND_FROM_EMAIL`` are configured; otherwise sending fails closed
(no fake send). Razorpay/Stripe remain interfaces with fail-closed
defaults.
"""
from __future__ import annotations

import hashlib
import ipaddress
import hmac
import base64
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
try:
    from .admin import AdminConsole, DDL as ADMIN_DDL
    from .email_templates import render as render_email
except ImportError:
    from admin import AdminConsole, DDL as ADMIN_DDL
    from email_templates import render as render_email

try:
    from .saas_helpers import (PLANS, GST_RATE, gst_breakdown, ROLES, EMAIL_RE,
        _safe_https_url, OUTBOUND_HOSTS, _NoRedirect, _is_private_host,
        _assert_outbound_url, _urlopen_no_redirect, _nested_secret, _bounded_int)
except ImportError:
    from saas_helpers import (PLANS, GST_RATE, gst_breakdown, ROLES, EMAIL_RE,
        _safe_https_url, OUTBOUND_HOSTS, _NoRedirect, _is_private_host,
        _assert_outbound_url, _urlopen_no_redirect, _nested_secret, _bounded_int)

MIGRATIONS = [
    (1, """
    CREATE TABLE IF NOT EXISTS users(
      id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
      display_name TEXT DEFAULT '', created_at REAL, deleted_at REAL);
    CREATE TABLE IF NOT EXISTS otp_codes(
      id TEXT PRIMARY KEY, email TEXT, code_hash TEXT, expires_at REAL,
      attempts INTEGER DEFAULT 0, used_at REAL);
    CREATE TABLE IF NOT EXISTS auth_tokens(
      token_hash TEXT PRIMARY KEY, user_id TEXT, expires_at REAL,
      revoked_at REAL, created_at REAL);
    CREATE TABLE IF NOT EXISTS workspaces(
      id TEXT PRIMARY KEY, name TEXT, owner_id TEXT, plan TEXT DEFAULT 'trial',
      created_at REAL, deleted_at REAL);
    CREATE TABLE IF NOT EXISTS memberships(
      workspace_id TEXT, user_id TEXT, role TEXT,
      PRIMARY KEY(workspace_id, user_id));
    CREATE TABLE IF NOT EXISTS invites(
      id TEXT PRIMARY KEY, workspace_id TEXT, email TEXT, role TEXT,
      token_hash TEXT, expires_at REAL, accepted_at REAL);
    CREATE TABLE IF NOT EXISTS tenant_config(
      workspace_id TEXT PRIMARY KEY, config_json TEXT DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS usage_events(
      id TEXT PRIMARY KEY, workspace_id TEXT, kind TEXT, minutes REAL,
      idempotency_key TEXT UNIQUE, created_at REAL, meta_json TEXT DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS subscriptions(
      workspace_id TEXT PRIMARY KEY, plan TEXT, status TEXT DEFAULT 'active',
      provider TEXT DEFAULT '', provider_ref TEXT DEFAULT '',
      current_period_end REAL);
    CREATE TABLE IF NOT EXISTS billing_events(
      id TEXT PRIMARY KEY, workspace_id TEXT, provider TEXT, event TEXT,
      amount_inr REAL, idempotency_key TEXT UNIQUE, created_at REAL);
    CREATE TABLE IF NOT EXISTS privacy_settings(
      user_id TEXT PRIMARY KEY, settings_json TEXT DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS schema_migrations(
      version INTEGER PRIMARY KEY, applied_at REAL);
    """),
]
MIGRATIONS.append((2, """
    CREATE TABLE IF NOT EXISTS checkout_orders(
      provider_ref TEXT PRIMARY KEY, workspace_id TEXT, plan TEXT,
      provider TEXT, amount_paise INTEGER, status TEXT DEFAULT 'pending',
      created_at REAL, expires_at REAL, paid_at REAL);
    CREATE TABLE IF NOT EXISTS refund_requests(
      id TEXT PRIMARY KEY, workspace_id TEXT, order_id TEXT,
      amount_paise INTEGER, reason TEXT DEFAULT '',
      status TEXT DEFAULT 'requested', idempotency_key TEXT UNIQUE,
      created_at REAL, updated_at REAL);
    ALTER TABLE billing_events ADD COLUMN payload_hash TEXT DEFAULT '';
    ALTER TABLE billing_events ADD COLUMN provider_ref TEXT DEFAULT '';
    """))
MIGRATIONS.append((3, """
    CREATE TABLE IF NOT EXISTS bookings(
      id TEXT PRIMARY KEY, workspace_id TEXT, user_id TEXT,
      slot_start REAL, slot_end REAL, status TEXT DEFAULT 'held',
      token_hash TEXT, expires_at REAL, idempotency_key TEXT UNIQUE,
      created_at REAL, updated_at REAL);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_booking_slot_active
      ON bookings(workspace_id, slot_start)
      WHERE status IN ('held','confirmed');
    CREATE UNIQUE INDEX IF NOT EXISTS idx_booking_user_slot_active
      ON bookings(user_id, slot_start)
      WHERE status IN ('held','confirmed');
    CREATE TABLE IF NOT EXISTS outbox_events(
      id TEXT PRIMARY KEY, kind TEXT, payload_json TEXT DEFAULT '{}',
      status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0,
      next_attempt_at REAL, last_error TEXT DEFAULT '',
      idempotency_key TEXT UNIQUE, created_at REAL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS feedback(
      id TEXT PRIMARY KEY, user_id TEXT, workspace_id TEXT DEFAULT '',
      rating INTEGER, message TEXT DEFAULT '', status TEXT DEFAULT 'new',
      created_at REAL);
    ALTER TABLE refund_requests ADD COLUMN failure_reason TEXT DEFAULT '';
    ALTER TABLE refund_requests ADD COLUMN provider_ref TEXT DEFAULT '';
    """))
# Postgres row-level security: tenant tables fail closed unless the
# app sets app.workspace_id (service role bypass must be explicit).
POSTGRES_RLS_DDL = """
ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspaces FORCE ROW LEVEL SECURITY;
ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships FORCE ROW LEVEL SECURITY;
ALTER TABLE tenant_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_config FORCE ROW LEVEL SECURITY;
ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_events FORCE ROW LEVEL SECURITY;
ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE subscriptions FORCE ROW LEVEL SECURITY;
ALTER TABLE billing_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE billing_events FORCE ROW LEVEL SECURITY;
ALTER TABLE checkout_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE checkout_orders FORCE ROW LEVEL SECURITY;
ALTER TABLE refund_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE refund_requests FORCE ROW LEVEL SECURITY;
ALTER TABLE bookings ENABLE ROW LEVEL SECURITY;
ALTER TABLE bookings FORCE ROW LEVEL SECURITY;
ALTER TABLE feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE feedback FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON workspaces;
CREATE POLICY tenant_isolation ON workspaces USING (id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON memberships;
CREATE POLICY tenant_isolation ON memberships USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON tenant_config;
CREATE POLICY tenant_isolation ON tenant_config USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON usage_events;
CREATE POLICY tenant_isolation ON usage_events USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON subscriptions;
CREATE POLICY tenant_isolation ON subscriptions USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON billing_events;
CREATE POLICY tenant_isolation ON billing_events USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON checkout_orders;
CREATE POLICY tenant_isolation ON checkout_orders USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON refund_requests;
CREATE POLICY tenant_isolation ON refund_requests USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON bookings;
CREATE POLICY tenant_isolation ON bookings USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON feedback;
CREATE POLICY tenant_isolation ON feedback USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON orders;
CREATE POLICY tenant_isolation ON orders USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE invites FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON invites;
CREATE POLICY tenant_isolation ON invites USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE api_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE api_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON api_events;
CREATE POLICY tenant_isolation ON api_events USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE error_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE error_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON error_events;
CREATE POLICY tenant_isolation ON error_events USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE support_tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE support_tickets FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON support_tickets;
CREATE POLICY tenant_isolation ON support_tickets USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE analytics_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON analytics_events;
CREATE POLICY tenant_isolation ON analytics_events USING (workspace_id = nullif(current_setting('app.workspace_id', true), '')) WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
ALTER TABLE ticket_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE ticket_messages FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON ticket_messages;
CREATE POLICY tenant_isolation ON ticket_messages USING (EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_messages.ticket_id AND t.workspace_id = nullif(current_setting('app.workspace_id', true), ''))) WITH CHECK (EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_messages.ticket_id AND t.workspace_id = nullif(current_setting('app.workspace_id', true), '')));
ALTER TABLE checkout_refund_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE checkout_refund_ledger FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON checkout_refund_ledger;
CREATE POLICY tenant_isolation ON checkout_refund_ledger USING (EXISTS (SELECT 1 FROM checkout_orders c WHERE c.provider_ref = checkout_refund_ledger.checkout_ref AND c.workspace_id = nullif(current_setting('app.workspace_id', true), ''))) WITH CHECK (EXISTS (SELECT 1 FROM checkout_orders c WHERE c.provider_ref = checkout_refund_ledger.checkout_ref AND c.workspace_id = nullif(current_setting('app.workspace_id', true), '')));
"""
MIGRATIONS.append((4, """
    ALTER TABLE outbox_events ADD COLUMN claimed_at REAL;
    ALTER TABLE outbox_events ADD COLUMN claim_token TEXT DEFAULT '';
    CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox_events(status,next_attempt_at);
    CREATE INDEX IF NOT EXISTS idx_booking_overlap ON bookings(slot_start,slot_end,status);
    """))
MIGRATIONS.append((5, """
    CREATE TABLE IF NOT EXISTS checkout_refund_ledger(
      checkout_ref TEXT, amount_paise INTEGER,
      idempotency_key TEXT UNIQUE, created_at REAL);
    CREATE INDEX IF NOT EXISTS idx_refund_ledger_checkout
      ON checkout_refund_ledger(checkout_ref);
    """))
MIGRATIONS.append((6, """
    ALTER TABLE outbox_events ADD COLUMN claim_idempotent INTEGER DEFAULT 0;
    """))
POSTGRES_DDL = "\n".join(d.replace("REAL", "DOUBLE PRECISION") for _, d in MIGRATIONS) + ADMIN_DDL.replace("REAL", "DOUBLE PRECISION") + POSTGRES_RLS_DDL


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _idem_key(prefix: str, raw, limit: int = 200) -> str:
    """Scoped idempotency key. Short keys keep their exact legacy form;
    over-long keys are hashed, never truncated (truncation makes two
    distinct keys that share a prefix collide)."""
    raw = str(raw or uuid.uuid4().hex)
    key = f"{prefix}:{raw}" if prefix else raw
    if len(key) <= limit:
        return key
    return f"{prefix}:sha256:{_hash(raw)}" if prefix else f"sha256:{_hash(raw)}"


def _legacy_idem_key(prefix, raw, length, canonical):
    """Recognise historic truncated keys without creating new truncations.

    The original suffix cannot be recovered, so an ambiguous match must
    never produce another charge or side effect. Callers compare payloads.
    """
    if not raw:
        return canonical
    clipped = str(raw)[:length]
    return f"{prefix}:{clipped}" if prefix else clipped


RESEND_API_URL = "https://api.resend.com/emails"


class EmailSender:
    """Real Resend sender for OTP mail; fail-closed by default.

    Sends only when both an API key and a verified ``RESEND_FROM_EMAIL``
    sender are configured. Any missing config, invalid address, HTTP
    error, timeout or network failure returns ``False`` — the caller
    surfaces "email could not be sent" and no code is ever logged.
    ``transport`` is injectable for tests: a callable taking
    ``(url, headers, payload_bytes, timeout)`` and returning an HTTP
    status int. The default transport is stdlib urllib (HTTPS only).
    """

    def __init__(self, api_key: str = "", sender: str = "",
                 sender_name: str = "", timeout: float = 10.0,
                 transport=None):
        self.api_key = (api_key or "").strip()
        self.sender = (sender or "").strip()
        self.sender_name = (sender_name or "").strip()
        self.timeout = max(1.0, min(float(timeout), 30.0))
        self._transport = transport

    @classmethod
    def from_env(cls, env=None) -> "EmailSender":
        env = os.environ if env is None else env
        return cls(
            api_key=(env.get("RESEND_API_KEY") or ""),
            sender=(env.get("RESEND_FROM_EMAIL") or ""),
            sender_name=(env.get("RESEND_FROM_NAME") or ""),
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self._from_header())

    def _from_header(self) -> str:
        sender = self.sender
        if "<" in sender and sender.endswith(">"):
            inner = sender[sender.rindex("<") + 1:-1].strip()
            return sender if EMAIL_RE.match(inner) else ""
        if not EMAIL_RE.match(sender):
            return ""
        # Display name must not be able to break the header.
        name = re.sub(r'[\r\n<>"]', "", self.sender_name).strip()
        return f"{name} <{sender}>" if name else sender

    def _post(self, headers: dict, payload: bytes) -> int:
        if self._transport is not None:
            return int(self._transport(RESEND_API_URL, headers, payload,
                                       self.timeout))
        request = urllib.request.Request(
            RESEND_API_URL, data=payload, method="POST", headers=headers)
        try:
            with _urlopen_no_redirect(request, self.timeout) as resp:
                return int(resp.status)
        except urllib.error.HTTPError as exc:
            return int(exc.code)

    def send_template(self, email: str, kind: str, idempotency_key: str = "", **vars) -> bool:
        email = str(email or "").strip().lower()
        from_header = self._from_header()
        if not (self.api_key and from_header and EMAIL_RE.match(email)):
            return False
        try:
            tpl = render_email(kind, **vars)
        except Exception:
            return False
        payload = json.dumps({"from": from_header, "to": [email],
                              "subject": tpl["subject"], "text": tpl["text"],
                              "html": tpl["html"]}).encode("utf-8")
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json",
                   "User-Agent": "ai-twin-backend/1.0"}
        if idempotency_key:
            headers["Idempotency-Key"] = str(idempotency_key)[:200]
        try:
            status = self._post(headers, payload)
        except Exception:
            return False
        return 200 <= status < 300

    def send_otp(self, email: str, code: str) -> bool:
        return self.send_template(email, "otp", code=code, expires_minutes=10)


class BillingProvider:
    name = "none"
    def create_checkout(self, workspace_id, plan, success_url="", cancel_url=""):
        return None
    def verify_webhook(self, body: bytes, signature: str) -> bool:
        return False
    def verify_refund(self, refund_ref, payment_ref, amount_paise) -> bool:
        return False

def _http_json(url, headers, data, timeout=15):
    # SAST S310 baselined (qa/sast-baseline.json) with justification:
    # both call sites pass literal https URLs (api.razorpay.com,
    # api.stripe.com), _assert_outbound_url enforces https + the
    # OUTBOUND_HOSTS allowlist + no credentials/private hosts before
    # the request is built, and _urlopen_no_redirect re-asserts and
    # never follows redirects. No user-controlled scheme can reach
    # urllib here.
    _assert_outbound_url(url)
    req = urllib.request.Request(url, data=data, method="GET" if data is None else "POST", headers=headers)
    try:
        with _urlopen_no_redirect(req, timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception:
        return 0, {}

class RazorpayProvider(BillingProvider):
    name = "razorpay"
    def __init__(self, key_id="", key_secret="", webhook_secret="", transport=None):
        self.key_id, self.key_secret = key_id, key_secret
        self.webhook_secret = webhook_secret
        self._transport = transport
    def create_checkout(self, workspace_id, plan, success_url="", cancel_url=""):
        if not (self.key_id and self.key_secret):
            return None
        amt = gst_breakdown(plan)
        payload = json.dumps({"amount": amt["amount_paise"], "currency": "INR",
            "receipt": f"{workspace_id[:20]}-{plan}",
            "notes": {"workspace_id": workspace_id, "plan": plan}}).encode()
        auth = base64.b64encode(f"{self.key_id}:{self.key_secret}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Content-Type": "application/json"}
        status, data = (self._transport("https://api.razorpay.com/v1/orders", headers, payload)
                        if self._transport else _http_json("https://api.razorpay.com/v1/orders", headers, payload))
        if status not in (200, 201) or not data.get("id"):
            return None
        return {"provider": self.name, "workspace_id": workspace_id, "plan": plan,
                "order_id": data["id"], "key_id": self.key_id, "currency": "INR",
                "status": "created", **amt}
    def verify_refund(self, refund_ref, payment_ref, amount_paise):
        if not (self.key_id and self.key_secret
                and re.fullmatch(r"rfnd_[A-Za-z0-9]+", refund_ref or "")
                and re.fullmatch(r"pay_[A-Za-z0-9]+", payment_ref or "")):
            return False
        auth = base64.b64encode(f"{self.key_id}:{self.key_secret}".encode()).decode()
        url = f"https://api.razorpay.com/v1/payments/{payment_ref}/refunds/{refund_ref}"
        status, data = (self._transport or _http_json)(url, {"Authorization": f"Basic {auth}"}, None)
        return (status == 200 and isinstance(data, dict)
                and data.get("id") == refund_ref
                and data.get("payment_id") == payment_ref
                and data.get("status") == "processed"
                and data.get("currency") == "INR"
                and data.get("amount") == amount_paise)

    def verify_webhook(self, body, signature):
        if not self.webhook_secret:
            return False
        expected = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature or "")

class StripeProvider(BillingProvider):
    name = "stripe"
    def __init__(self, secret_key="", webhook_secret="", transport=None, tolerance=300):
        self.secret_key, self.webhook_secret = secret_key, webhook_secret
        self._transport = transport
        self.tolerance = tolerance
    def create_checkout(self, workspace_id, plan, success_url="", cancel_url=""):
        if not self.secret_key or not _safe_https_url(success_url) or not _safe_https_url(cancel_url):
            return None
        amt = gst_breakdown(plan)
        import urllib.parse as _up
        form = {"mode": "payment",
                "success_url": success_url,
                "cancel_url": cancel_url,
                "line_items[0][quantity]": "1",
                "line_items[0][price_data][currency]": "inr",
                "line_items[0][price_data][unit_amount]": str(amt["amount_paise"]),
                "line_items[0][price_data][product_data][name]": f"AI Twin {plan} (incl. GST)",
                "metadata[workspace_id]": workspace_id, "metadata[plan]": plan}
        payload = _up.urlencode(form).encode()
        headers = {"Authorization": f"Bearer {self.secret_key}",
                   "Content-Type": "application/x-www-form-urlencoded"}
        status, data = (self._transport("https://api.stripe.com/v1/checkout/sessions", headers, payload)
                        if self._transport else _http_json("https://api.stripe.com/v1/checkout/sessions", headers, payload))
        if status not in (200, 201) or not data.get("url"):
            return None
        return {"provider": self.name, "workspace_id": workspace_id, "plan": plan,
                "session_id": data.get("id", ""), "checkout_url": data["url"],
                "currency": "INR", "status": "created", **amt}
    def verify_refund(self, refund_ref, payment_ref, amount_paise):
        if not (self.secret_key and re.fullmatch(r"re_[A-Za-z0-9]+", refund_ref or "")
                and re.fullmatch(r"(?:pi|ch|cs)_[A-Za-z0-9_]+", payment_ref or "")):
            return False
        transport = self._transport or _http_json
        headers = {"Authorization": f"Bearer {self.secret_key}"}
        if payment_ref.startswith("cs_"):
            status, session = transport(f"https://api.stripe.com/v1/checkout/sessions/{payment_ref}", headers, None)
            if status != 200 or not isinstance(session, dict) or session.get("id") != payment_ref:
                return False
            payment_ref = session.get("payment_intent")
            if not isinstance(payment_ref, str) or not re.fullmatch(r"pi_[A-Za-z0-9]+", payment_ref):
                return False
        status, data = transport(f"https://api.stripe.com/v1/refunds/{refund_ref}", headers, None)
        return (status == 200 and isinstance(data, dict)
                and data.get("id") == refund_ref
                and payment_ref in (data.get("payment_intent"), data.get("charge"))
                and data.get("status") == "succeeded"
                and data.get("currency") == "inr"
                and data.get("amount") == amount_paise)

    def verify_webhook(self, body, signature):
        if not self.webhook_secret or not signature:
            return False
        ts = ""
        sigs = []
        for part in signature.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() == "t":
                    ts = v.strip()
                elif k.strip() == "v1":
                    sigs.append(v.strip())
        try:
            ts_int = int(ts)
        except ValueError:
            return False
        if abs(time.time() - ts_int) > self.tolerance:
            return False
        expected = hmac.new(self.webhook_secret.encode(),
                            f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, sig) for sig in sigs)

class SaaSService:
    def __init__(self, db_path=":memory:", email_sender=None,
                 billing=None, otp_ttl=600, token_ttl=7 * 86400,
                 expose_otp_for_tests=False, admin_emails=None,
                 health_provider=None, otp_secret=None):
        # Production durability gate: SQLite is pilot-only. With
        # AI_TWIN_REQUIRE_POSTGRES=1 startup fails closed until a
        # Postgres DATABASE_URL + driver deployment is in place
        # (docs/POSTGRES-DEPLOYMENT.md); never silently run prod on SQLite.
        pg_url = db_path if str(db_path).startswith(("postgres://","postgresql://")) else os.environ.get("DATABASE_URL","")
        if os.environ.get("AI_TWIN_REQUIRE_POSTGRES") == "1" and not pg_url.startswith(("postgres://","postgresql://")):
            raise RuntimeError("Postgres required (AI_TWIN_REQUIRE_POSTGRES=1) but no Postgres DATABASE_URL configured")
        self._pg_tenant_role = os.environ.get("AI_TWIN_PG_TENANT_ROLE", "").strip()
        if os.environ.get("AI_TWIN_REQUIRE_POSTGRES") == "1" and not self._pg_tenant_role:
            raise RuntimeError("AI_TWIN_PG_TENANT_ROLE required for production PostgreSQL")
        if pg_url.startswith(("postgres://","postgresql://")):
            try:
                from .postgres import PostgresConnection
            except ImportError:
                from postgres import PostgresConnection
            self.database_engine = "postgres"
            self.db = PostgresConnection(pg_url)
            if self._pg_tenant_role:
                self.db.validate_tenant_role(self._pg_tenant_role)
        else:
            self.database_engine = "sqlite"
            self.db = sqlite3.connect(db_path, check_same_thread=False)
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()  # shared sqlite conn: all DB access serialized
        self.email_sender = email_sender or EmailSender()
        self.billing = billing or {"razorpay": RazorpayProvider(),
                                    "stripe": StripeProvider()}
        self.otp_ttl, self.token_ttl = otp_ttl, token_ttl
        self.expose_otp = expose_otp_for_tests
        self._otp_secret = (otp_secret or os.environ.get("SAAS_OTP_SECRET") or os.environ.get("OTP_HASH_SECRET") or secrets.token_hex(32)).encode()
        with self.lock:
            # schema_migrations may not exist on a fresh DB.
            self.db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at REAL)")
            applied={r[0] for r in self.db.execute("SELECT version FROM schema_migrations")}
            for version, ddl in MIGRATIONS:
                if version in applied:
                    continue
                self.db.executescript(ddl)
                self.db.execute(
                    "INSERT OR IGNORE INTO schema_migrations VALUES(?,?)",
                    (version, time.time()))
            self.db.commit()
        if self.database_engine == "postgres":
            with self.lock:
                col = self._one("SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='billing_events' AND column_name='amount_inr'")
                if col and col["data_type"] == "integer":
                    self.db.execute("ALTER TABLE billing_events ALTER COLUMN amount_inr TYPE DOUBLE PRECISION")
                self.db.commit()
        self.admin = AdminConsole(self.db, self.lock,
                                  admin_emails=admin_emails,
                                  health_provider=health_provider)
        # Backfill all historical missing keys without changing any existing
        # key. Fail closed on a collision instead of silently skipping it.
        with self.lock:
            try:
                self.db.execute("UPDATE orders SET idempotency_key='legacy:'||id WHERE idempotency_key IS NULL OR idempotency_key=''")
                self.db.execute("UPDATE billing_events SET idempotency_key='legacy:'||id WHERE idempotency_key IS NULL OR idempotency_key=''")
                self.db.execute("UPDATE usage_events SET idempotency_key='legacy:'||id WHERE idempotency_key IS NULL OR idempotency_key=''")
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

        if self.database_engine == "postgres" and self._pg_tenant_role:
            with self.lock:
                self.db.executescript(POSTGRES_RLS_DDL)
                self.db.commit()

    # -- helpers ------------------------------------------------------
    def _one(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchone()

    def _all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _user(self, token):
        if not token:
            return None
        row = self._one(
            "SELECT u.* FROM auth_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token_hash=? AND t.revoked_at IS NULL "
            "AND t.expires_at>? AND u.deleted_at IS NULL",
            (_hash(token), time.time()))
        return dict(row) if row else None

    def _member_role(self, workspace_id, user_id):
        row = self._one(
            "SELECT role FROM memberships WHERE workspace_id=? AND user_id=?",
            (workspace_id, user_id))
        return row["role"] if row else None

    def _require(self, token, workspace_id=None, min_role="member"):
        user = self._user(token)
        if not user:
            return None, (401, {"error": "unauthorized"})
        if workspace_id:
            role = self._member_role(workspace_id, user["id"])
            if not role or ROLES[role] < ROLES[min_role]:
                return None, (403, {"error": "insufficient workspace role"})
            user["_role"] = role
        return user, None

    def _otp_hash(self, email, code):
        return hmac.new(self._otp_secret, f"{email}:{code}".encode(), hashlib.sha256).hexdigest()
    # -- auth ---------------------------------------------------------
    def request_otp(self, email, client_id=""):
        email = str(email or "").strip().lower()
        if len(email)>254 or not EMAIL_RE.match(email):
            return 400, {"error": "valid email required"}
        # Per-email bucket: max 3 codes / 10 min; reissue invalidates
        # prior. Locked + pruned + size-bounded (no unbounded growth,
        # no race between concurrent requests for the same email).
        now = time.time()
        with self.lock:
            hits = getattr(self, "_otp_hits", None)
            if hits is None: hits = self._otp_hits = {}
            for k in [k for k,v in hits.items() if not v or now-max(v)>=600]:
                hits.pop(k,None)
            canon = email.split("@")[0].split("+")[0] + "@" + email.split("@",1)[1]
            bucket = "email:" + canon
            client_bucket = "client:" + str(client_id or "anon")[:64]
            client_recent = [t for t in hits.get(client_bucket, []) if now - t < 600]
            if len(client_recent) >= 20:
                return 429, {"error": "too many codes requested; try later",
                             "retry_after_seconds": int(600-(now-client_recent[0]))+1}
            recent = [t for t in hits.get(bucket, []) if now - t < 600]
            if len(recent) >= 3:
                return 429, {"error": "too many codes requested; try later",
                             "retry_after_seconds": int(600-(now-recent[0]))+1}
            if bucket not in hits and len(hits)>=10000:
                return 429, {"error": "too many codes requested; try later",
                             "retry_after_seconds": 60}
            hits[bucket] = recent + [now]
            hits[client_bucket] = client_recent + [now]
            code = f"{secrets.randbelow(1000000):06d}"
            self.db.execute("UPDATE otp_codes SET used_at=? WHERE email=? AND used_at IS NULL", (now, email))
            self.db.execute(
                "INSERT INTO otp_codes VALUES(?,?,?,?,0,NULL)",
                (uuid.uuid4().hex, email, self._otp_hash(email, code),
                 now + self.otp_ttl))
            self.db.commit()
        sent = self.email_sender.send_otp(email, code)
        if not sent and not self.expose_otp:
            # Fail closed: a code the user never received must not stay
            # valid for guessing. Invalidate it immediately.
            with self.lock:
                self.db.execute("UPDATE otp_codes SET used_at=? WHERE email=? AND used_at IS NULL", (time.time(), email))
                self.db.commit()
        out = {"ok": True, "email_sent": bool(sent),
               "expires_in": self.otp_ttl}
        if self.expose_otp:
            out["_test_code"] = code
        return 200, out

    def verify_otp(self, email, code, display_name=""):
        email = str(email or "").strip().lower()
        code = str(code or "").strip()
        display_name = re.sub(r"[\x00-\x1f\x7f]", "", str(display_name or "")).strip()[:80]
        if len(email)>254 or not EMAIL_RE.match(email) or not re.fullmatch(r"\d{6}", code):
            return 401, {"error": "invalid code"}
        with self.lock:
            row = self._one(
                "SELECT * FROM otp_codes WHERE email=? AND used_at IS NULL "
                "ORDER BY expires_at DESC", (email,))
            if not row or row["expires_at"] < time.time():
                return 401, {"error": "code expired or missing"}
            if row["attempts"] >= 5:
                return 429, {"error": "too many attempts"}
            if not hmac.compare_digest(row["code_hash"],
                                       self._otp_hash(email, code)):
                self.db.execute(
                    "UPDATE otp_codes SET attempts=attempts+1 WHERE id=?",
                    (row["id"],))
                self.db.commit()
                return 401, {"error": "invalid code"}
            user = self._one("SELECT * FROM users WHERE email=?", (email,))
            if user is not None and user["deleted_at"]:
                # Do not consume/activate anything for a deleted account;
                # burn the code so it cannot be replayed after restore.
                self.db.execute("UPDATE otp_codes SET used_at=? WHERE id=?",
                                (time.time(), row["id"]))
                self.db.commit()
                return 403, {"error": "account deleted"}
            self.db.execute("UPDATE otp_codes SET used_at=? WHERE id=?",
                            (time.time(), row["id"]))
            if user is None:
                uid = uuid.uuid4().hex
                self.db.execute(
                    "INSERT INTO users VALUES(?,?,?,?,NULL)",
                    (uid, email, display_name, time.time()))
                wid = uuid.uuid4().hex
                self.db.execute(
                    "INSERT INTO workspaces VALUES(?,?,?,'trial',?,NULL)",
                    (wid, "My workspace", uid, time.time()))
                self.db.execute("INSERT INTO memberships VALUES(?,?,'owner')",
                                (wid, uid))
                self.db.execute(
                    "INSERT INTO subscriptions VALUES(?,'trial','active','',"
                    "'',?)", (wid, time.time() + 30 * 86400))
            else:
                uid = user["id"]
            # Session/token quota: max 5 active tokens per user;
            # oldest are revoked (rotation cannot grow unbounded).
            active=[r[0] for r in self.db.execute(
                "SELECT token_hash FROM auth_tokens WHERE user_id=? AND revoked_at IS NULL AND expires_at>? ORDER BY created_at DESC",(uid,time.time()))]
            for old_hash in active[4:]:
                self.db.execute("UPDATE auth_tokens SET revoked_at=? WHERE token_hash=?",(time.time(),old_hash))
            token = secrets.token_urlsafe(32)
            self.db.execute(
                "INSERT INTO auth_tokens VALUES(?,?,?,?,?)",
                (_hash(token), uid, time.time() + self.token_ttl, None,
                 time.time()))
            self.db.commit()
            is_new = user is None
        if is_new:
            self.email_sender.send_template(email, "welcome", idempotency_key=f"welcome:{uid}", name=display_name or "there")
            self.email_sender.send_template(email, "account_created", idempotency_key=f"account:{uid}", name=display_name or "there", account_email=email)
        return 200, {"token": token, "user_id": uid,
                     "expires_in": self.token_ttl}

    def logout(self, token):
        if not token:
            return 401, {"error": "unauthorized"}
        try:
            with self.lock:
                cur = self.db.execute(
                    "UPDATE auth_tokens SET revoked_at=? WHERE token_hash=? "
                    "AND revoked_at IS NULL", (time.time(), _hash(token)))
                self.db.commit()
                revoked = cur.rowcount
        except Exception:
            return 503, {"error": "logout revocation failed; retry"}
        if not revoked:
            return 401, {"error": "session already revoked or unknown"}
        return 200, {"ok": True, "revoked": True}

    # -- workspaces / teams -------------------------------------------
    def list_workspaces(self, token):
        user, err = self._require(token)
        if err:
            return err
        return 200, {"workspaces": self._all(
            "SELECT w.*, m.role FROM workspaces w JOIN memberships m "
            "ON m.workspace_id=w.id WHERE m.user_id=? "
            "AND w.deleted_at IS NULL", (user["id"],))}

    def create_workspace(self, token, name):
        user, err = self._require(token)
        if err:
            return err
        wid = uuid.uuid4().hex
        with self.lock:
            owned=self._one("SELECT COUNT(*) c FROM workspaces WHERE owner_id=? AND deleted_at IS NULL AND plan='trial'",(user["id"],))
            if owned and owned["c"]>=1:
                return 402, {"error": "trial workspace quota reached; upgrade to create more workspaces"}
            self.db.execute(
                "INSERT INTO workspaces VALUES(?,?,?,'trial',?,NULL)",
                (wid, str(name or "Workspace")[:120], user["id"],
                 time.time()))
            self.db.execute("INSERT INTO memberships VALUES(?,?,'owner')",
                            (wid, user["id"]))
            self.db.execute(
                "INSERT INTO subscriptions VALUES(?,'trial','active','','',?)",
                (wid, time.time() + 30 * 86400))
            self.db.commit()
        return 201, {"id": wid, "name": name, "plan": "trial"}

    def invite(self, token, workspace_id, email, role="member"):
        user, err = self._require(token, workspace_id, "admin")
        if err:
            return err
        if role not in ROLES or role == "owner":
            return 400, {"error": "invalid role"}
        email = str(email or "").strip().lower()
        if not EMAIL_RE.match(email):
            return 400, {"error": "valid email required"}
        raw = secrets.token_urlsafe(24)
        with self.lock:
            ws=self._one("SELECT plan FROM workspaces WHERE id=?",(workspace_id,))
            seats=PLANS.get((ws["plan"] if ws else "trial") or "trial",PLANS["trial"])["seats"]
            used=self._one("SELECT (SELECT COUNT(*) FROM memberships WHERE workspace_id=?) + (SELECT COUNT(*) FROM invites WHERE workspace_id=? AND accepted_at IS NULL AND expires_at>?) c",(workspace_id,workspace_id,time.time()))
            already=self._one("SELECT 1 x FROM memberships m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND u.email=?",(workspace_id,email))
            if not already and used and used["c"]>=seats:
                return 402, {"error": "plan seat quota reached"}
            self.db.execute(
                "INSERT INTO invites VALUES(?,?,?,?,?,?,NULL)",
                (uuid.uuid4().hex, workspace_id, email, role, _hash(raw),
                 time.time() + 7 * 86400))
            self.db.commit()
        ws = self._one("SELECT name FROM workspaces WHERE id=?", (workspace_id,))
        sent = self.email_sender.send_template(email, "invite", inviter=user.get("display_name") or user["email"],
                                               workspace=(ws["name"] if ws else "a workspace"), role=role)
        return 201, {"invite_token": raw, "email": email, "role": role, "email_sent": bool(sent)}

    def accept_invite(self, token, invite_token):
        user, err = self._require(token)
        if err:
            return err
        with self.lock:
            row = self._one(
                "SELECT * FROM invites WHERE token_hash=? "
                "AND accepted_at IS NULL AND expires_at>?",
                (_hash(invite_token or ""), time.time()))
            if not row or row["email"] != user["email"]:
                return 403, {"error": "invite invalid for this account"}
            ws = self._one("SELECT deleted_at FROM workspaces WHERE id=?",
                           (row["workspace_id"],))
            if not ws or ws["deleted_at"]:
                return 403, {"error": "invite invalid for this account"}
            existing = self._member_role(row["workspace_id"], user["id"])
            # Never downgrade an existing (e.g. owner) membership by
            # accepting a lower-role invite.
            role = row["role"]
            if existing and ROLES.get(existing,0) >= ROLES.get(role,0):
                role = existing
            self.db.execute(
                "INSERT OR REPLACE INTO memberships VALUES(?,?,?)",
                (row["workspace_id"], user["id"], role))
            self.db.execute(
                "UPDATE invites SET accepted_at=? WHERE id=?",
                (time.time(), row["id"]))
            self.db.commit()
        return 200, {"workspace_id": row["workspace_id"],
                     "role": role}

    def members(self, token, workspace_id):
        user, err = self._require(token, workspace_id)
        if err:
            return err
        return 200, {"members": self._all(
            "SELECT u.id,u.email,u.display_name,m.role FROM memberships m "
            "JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND u.deleted_at IS NULL",
            (workspace_id,))}

    # -- tenant config / dispatch --------------------------------------
    def put_tenant_config(self, token, workspace_id, config):
        user, err = self._require(token, workspace_id, "admin")
        if err:
            return err
        if not isinstance(config, dict):
            return 400, {"error": "config must be object"}
        try:
            encoded=json.dumps(config)
        except (TypeError,ValueError):
            return 400, {"error": "config must be JSON serialisable"}
        if len(encoded)>16384:
            return 413, {"error": "config too large"}
        if _nested_secret(config):
            return 400, {"error": "secrets must not be stored in tenant config"}
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO tenant_config VALUES(?,?)",
                (workspace_id, json.dumps(config)))
            self.db.commit()
        return 200, {"ok": True}

    def dispatch_config(self, token, workspace_id):
        """Per-tenant agent dispatch: config + plan + remaining minutes."""
        user, err = self._require(token, workspace_id, "operator")
        if err:
            return err
        ws = self._one("SELECT * FROM workspaces WHERE id=?",
                       (workspace_id,))
        cfg = self._one(
            "SELECT config_json FROM tenant_config WHERE workspace_id=?",
            (workspace_id,))
        usage = self.usage_summary(workspace_id)
        return 200, {
            "workspace_id": workspace_id, "plan": ws["plan"],
            "config": json.loads(cfg["config_json"]) if cfg else {},
            "knowledge_scope": f"workspace:{workspace_id}",
            "usage": usage,
            "dispatch_allowed": usage["remaining_minutes"] > 0,
        }

    # -- metering / billing --------------------------------------------
    def usage_summary(self, workspace_id):
        ws = self._one("SELECT plan,created_at FROM workspaces WHERE id=?",
                       (workspace_id,))
        plan_name = ws["plan"] if ws else "trial"
        plan = PLANS.get(plan_name, PLANS["trial"])
        sub = self._one("SELECT current_period_end,status FROM subscriptions "
                        "WHERE workspace_id=?", (workspace_id,))
        now = time.time()
        if sub and sub["current_period_end"]:
            end = float(sub["current_period_end"])
            start = end - 30 * 86400
        else:
            end = now + 30 * 86400
            start = now - 30 * 86400
        row = self._one(
            "SELECT COALESCE(SUM(minutes),0) m FROM usage_events "
            "WHERE workspace_id=? AND created_at>=? AND created_at<?",
            (workspace_id, start, end))
        raw = float(row["m"]) if row else 0.0
        used = raw if math.isfinite(raw) else 0.0
        expired = now >= end
        return {"plan": plan_name, "included_minutes": plan["minutes"],
                "used_minutes": used,
                "remaining_minutes": 0.0 if expired else max(
                    0.0, plan["minutes"] - used),
                "period_start": start, "period_end": end,
                "period_expired": expired,
                "subscription_status": sub["status"] if sub else ""}

    def record_usage(self, token, workspace_id, minutes, kind="meeting",
                     idempotency_key=None):
        user, err = self._require(token, workspace_id, "operator")
        if err:
            return err
        if isinstance(minutes, bool):
            return 400, {"error": "minutes must be numeric"}
        try:
            minutes = float(minutes)
        except (TypeError, ValueError):
            return 400, {"error": "minutes must be numeric"}
        if not math.isfinite(minutes) or minutes <= 0 or minutes > 10000:
            return 400, {"error": "minutes out of range"}
        # Keep existing short-key format; hash overlong keys instead of
        # truncating distinct requests to the same idempotency key.
        key = _idem_key(workspace_id, idempotency_key, limit=len(workspace_id)+201)
        legacy = _legacy_idem_key(workspace_id, idempotency_key, 200, key)
        kind = str(kind)[:40]
        with self.lock:
            existing = self._one(
                "SELECT workspace_id,kind,minutes,idempotency_key FROM usage_events WHERE idempotency_key IN (?,?) "
                "ORDER BY CASE WHEN idempotency_key=? THEN 0 ELSE 1 END LIMIT 1", (key,legacy,key))
            if existing:
                if (existing["workspace_id"] != workspace_id or existing["kind"] != kind
                        or float(existing["minutes"]) != minutes):
                    return 409, {"error": "idempotency key conflict"}
                return 200, {"ok": True, "deduplicated": True,
                             "legacy_key_match": existing["idempotency_key"] != key,
                             "usage": self.usage_summary(workspace_id)}
            if self.usage_summary(workspace_id)["remaining_minutes"] < minutes:
                return 402, {"error": "plan minutes exhausted",
                             "usage": self.usage_summary(workspace_id)}
            self.db.execute(
                "INSERT INTO usage_events VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, workspace_id, str(kind)[:40], minutes,
                 key, time.time(), "{}"))
            self.db.commit()
        return 201, {"ok": True, "usage": self.usage_summary(workspace_id)}

    def checkout(self, token, workspace_id, plan, provider="razorpay",
                 success_url="", cancel_url=""):
        user, err = self._require(token, workspace_id, "owner")
        if err:
            return err
        if plan not in PLANS or plan == "trial":
            return 400, {"error": "invalid plan"}
        prov = self.billing.get(provider)
        if prov is None:
            return 400, {"error": "unknown provider"}
        if success_url and not _safe_https_url(success_url):
            return 400, {"error": "success_url must be a valid https URL"}
        if cancel_url and not _safe_https_url(cancel_url):
            return 400, {"error": "cancel_url must be a valid https URL"}
        success_url=_safe_https_url(success_url); cancel_url=_safe_https_url(cancel_url)
        try:
            result = prov.create_checkout(workspace_id, plan,
                                          success_url, cancel_url)
        except TypeError:
            result = prov.create_checkout(workspace_id, plan)
        if result is None:
            return 503, {"error": "billing not configured",
                         "provider": provider, "plan": plan,
                         **gst_breakdown(plan)}
        ref=str(result.get("order_id") or result.get("session_id") or "").strip()
        if not ref or len(ref) > 200:
            return 502, {"error": "provider returned no order reference"}
        expected_paise = gst_breakdown(plan)["amount_paise"]
        if result.get("amount_paise") is not None:
            try:
                if int(result["amount_paise"]) != expected_paise:
                    return 502, {"error": "provider checkout amount mismatch"}
            except (TypeError, ValueError):
                return 502, {"error": "provider checkout amount mismatch"}
        with self.lock:
            existing = self._one(
                "SELECT * FROM checkout_orders WHERE provider_ref=?", (ref,))
            if existing:
                # Never REPLACE: a reused/colliding provider ref must not
                # un-pay a paid order or rebind it to another tenant/plan.
                if (existing["workspace_id"] != workspace_id
                        or existing["plan"] != plan
                        or existing["provider"] != provider
                        or int(existing["amount_paise"]) != expected_paise
                        or existing["status"] != "pending"):
                    return 409, {"error": "checkout reference already exists"}
                return 200, result  # idempotent re-issue of same pending order
            self.db.execute("INSERT INTO checkout_orders VALUES(?,?,?,?,?,'pending',?,?,NULL)",
                (ref,workspace_id,plan,provider,expected_paise,time.time(),time.time()+3600))
            self.db.commit()
        return 200, result

    _SUCCESS_EVENTS = {
        "payment.captured", "order.paid", "subscription.activated",
        "subscription.charged", "checkout.session.completed",
        "invoice.paid", "invoice.payment_succeeded",
        "payment_intent.succeeded", "checkout.session.async_payment_succeeded"}
    _FAILURE_EVENTS = {
        "payment.failed", "subscription.cancelled", "subscription.halted",
        "subscription.paused", "checkout.session.expired",
        "checkout.session.async_payment_failed",
        "invoice.payment_failed", "payment_intent.payment_failed",
        "charge.failed"}
    _REFUND_EVENTS = {"refund.created", "refund.processed",
                      "charge.refunded", "payment.refunded"}

    @staticmethod
    def _webhook_fields(payload):
        """Extract workspace/plan/event/amount from flat or nested
        Razorpay/Stripe payloads. Notes/metadata are the binding."""
        p = payload or {}
        event = str(p.get("event") or p.get("type") or "")
        entity = {}
        nested = p.get("payload") or {}
        if isinstance(nested, dict):
            for key in ("payment", "order", "subscription", "refund"):
                ent = (nested.get(key) or {}).get("entity")
                if isinstance(ent, dict):
                    entity = ent
                    break
        obj = ((p.get("data") or {}).get("object")
               if isinstance(p.get("data"), dict) else None)
        if isinstance(obj, dict):
            entity = {**entity, **obj}
        notes = entity.get("notes") or entity.get("metadata") or {}
        if not isinstance(notes, dict):
            notes = {}
        workspace_id = (p.get("workspace_id") or notes.get("workspace_id")
                        or entity.get("workspace_id"))
        plan = p.get("plan") or notes.get("plan") or entity.get("plan")
        amount_paise = None
        amount_cumulative = False
        # Stripe charge.refunded: `amount` is the original charge and
        # `amount_refunded` is the cumulative refunded total so far;
        # using `amount` would turn every partial refund into a full one.
        amount_keys = ("amount_paise", "amount_total", "amount_paid",
                       "amount_received", "amount")
        if "refund" in event.lower():
            amount_keys = ("amount_refunded",) + amount_keys
        for src in (p, entity):
            for key in amount_keys:
                if src.get(key) is not None:
                    v=src[key]
                    if isinstance(v,bool) or (isinstance(v,float) and not v.is_integer()):
                        amount_paise=-1
                    else:
                        try:
                            amount_paise = int(v)
                        except (TypeError, ValueError):
                            amount_paise = -1
                    amount_cumulative = key == "amount_refunded"
                    break
            if amount_paise is not None:
                break
        amount_inr = p.get("amount_inr")
        currency = str(p.get("currency") or entity.get("currency")
                       or "INR").upper()
        ref = (p.get("provider_ref") or entity.get("id")
               or p.get("id") or "")
        payment_status = str(entity.get("payment_status")
                             or p.get("payment_status") or "")
        order_ref = str(p.get("order_id") or p.get("order_ref")
                        or entity.get("order_id") or entity.get("checkout_session_id")
                        or (entity.get("id") if event.startswith("checkout.") else "")
                        or "")
        return event, workspace_id, plan, amount_paise, amount_inr, \
            currency, str(ref), payment_status, order_ref, amount_cumulative

    def billing_webhook(self, provider, body: bytes, signature, payload):
        prov = self.billing.get(provider)
        if prov is None or not isinstance(payload, dict) or not body:
            return 400, {"error": "malformed webhook"}
        if not prov.verify_webhook(body, signature):
            return 401, {"error": "invalid webhook signature"}
        (event, workspace_id, plan, amount_paise, amount_inr,
         currency, provider_ref, payment_status, order_ref,
         amount_cumulative) = self._webhook_fields(payload)
        event_l = event.lower()
        # Razorpay refund.created only means initiated; refund.processed
        # finalizes. Counting both would double-count one refund.
        if event_l == "refund.created":
            return 200, {"ok": True, "ignored": True, "event": event}
        # Stripe async methods: completed+unpaid is pending, not failed;
        # async_payment_succeeded/failed decides. Never email/past_due yet.
        if event_l == "checkout.session.completed" \
                and payment_status and payment_status != "paid":
            return 200, {"ok": True, "ignored": True, "event": event,
                         "pending_payment": True}
        is_success = event_l in self._SUCCESS_EVENTS
        is_failure = event_l in self._FAILURE_EVENTS or "fail" in event_l
        is_refund = event_l in self._REFUND_EVENTS or "refund" in event_l
        if is_failure or is_refund:
            is_success = False
        if is_refund and event_l == "charge.refunded" and not amount_cumulative:
            return 400, {"error": "charge refund requires cumulative amount_refunded"}
        if is_refund and provider == "stripe" and not amount_cumulative:
            # Stripe charge.refunded totals are authoritative. Individual
            # notifications can overlap an aggregate and must not be added
            # to it as a second independent refund.
            return 200, {"ok": True, "ignored": True, "event": event}
        if not event or not (is_success or is_failure or is_refund):
            return 200, {"ok": True, "ignored": True, "event": event}
        if plan not in PLANS or plan == "trial" or not workspace_id:
            return 400, {"error": "workspace_id and valid paid plan required"}
        ws = self._one("SELECT id,plan FROM workspaces WHERE id=? "
                       "AND deleted_at IS NULL", (workspace_id,))
        if not ws:
            return 404, {"error": "workspace not found"}
        if currency != "INR":
            return 400, {"error": "currency must be INR"}
        expected = gst_breakdown(plan)
        if is_success and amount_paise is None and amount_inr is None:
            return 400, {"error": "amount required for paid event"}
        if is_refund and amount_paise is None:
            return 400, {"error": "refund amount in paise required"}
        if (is_success or is_refund) and not provider_ref:
            return 400, {"error": "provider reference required"}
        if amount_paise is not None:
            if is_refund:
                if amount_paise <= 0 or amount_paise > expected["amount_paise"]:
                    return 400, {"error": "amount mismatch"}
            elif amount_paise != expected["amount_paise"]:
                return 400, {"error": "amount mismatch"}
        if amount_inr is not None and not is_refund:
            try:
                if isinstance(amount_inr,bool) or not math.isfinite(float(amount_inr)):
                    return 400, {"error": "amount mismatch"}
                if abs(float(amount_inr) - expected["amount_inr"]) > 0.01 \
                        and abs(float(amount_inr)
                                - expected["amount_ex_gst_inr"]) > 0.01:
                    return 400, {"error": "amount mismatch"}
            except (TypeError, ValueError):
                return 400, {"error": "amount mismatch"}
        raw_key = str(payload.get("idempotency_key") or payload.get("id")
               or _hash(body.decode("utf-8", "ignore")))
        key = _idem_key(f"{provider}:{workspace_id}", raw_key, limit=300)
        legacy = _legacy_idem_key(f"{provider}:{workspace_id}", raw_key, 200, key)
        payload_hash = hashlib.sha256(body).hexdigest()
        order = None
        refund_amount = None
        refund_ledger_key = None
        period_end = time.time() + 30 * 86400
        activated = False
        requires_review = False
        with self.lock:
            existing = self._one("SELECT * FROM billing_events WHERE idempotency_key IN (?,?) ORDER BY CASE WHEN idempotency_key=? THEN 0 ELSE 1 END LIMIT 1", (key,legacy,key))
            if existing:
                if existing["payload_hash"] and existing["payload_hash"] != payload_hash:
                    return 409, {"error": "webhook replay with different payload"}
                return 200, {"ok": True, "deduplicated": True}
            # Subscription/order match: a paid/refund event must bind
            # to a checkout order we created (provider+workspace+plan+
            # amount), never to attacker-supplied notes alone.
            match_ref = order_ref or provider_ref
            checkout = self._one(
                "SELECT * FROM checkout_orders WHERE provider_ref=?", (match_ref,)) if match_ref else None
            if checkout and (checkout["workspace_id"] != workspace_id
                    or checkout["plan"] != plan
                    or checkout["provider"] != provider
                    or int(checkout["amount_paise"]) != expected["amount_paise"]):
                return 409, {"error": "checkout order mismatch"}
            if is_success or is_refund:
                if not checkout:
                    return 409, {"error": "no matching checkout order"}
                if is_success:
                    if checkout["status"] == "paid":
                        return 200, {"ok": True, "deduplicated": True}
                    # Late success after local expiry/failure: provider
                    # captured real money — accept + activate (never
                    # strand a paid customer). But a refunded order must
                    # never be resurrected by a replayed/late success.
                    if checkout["status"] not in ("pending", "failed", "expired"):
                        return 409, {"error": "checkout order already refunded"}
                else:
                    if checkout["status"] not in ("paid", "partially_refunded", "refunded"):
                        return 409, {"error": "refund for unpaid order"}
                    # Individual refund IDs and cumulative charge totals are
                    # different identities. A charge can emit multiple
                    # increasing amount_refunded events with the same ID.
                    if not amount_cumulative:
                        refund_ledger_key = _idem_key(f"refund:{provider}", provider_ref, limit=300)
                        prior = self._one("SELECT checkout_ref,amount_paise FROM checkout_refund_ledger WHERE idempotency_key=?", (refund_ledger_key,))
                        if prior:
                            if prior["checkout_ref"] != match_ref or int(prior["amount_paise"]) != amount_paise:
                                return 409, {"error": "refund reference conflict"}
                            return 200, {"ok": True, "deduplicated": True}
                    ledger = self._one(
                        "SELECT COALESCE(SUM(amount_paise),0) s FROM checkout_refund_ledger WHERE checkout_ref=?",
                        (match_ref,))
                    already = int(ledger["s"] or 0) if ledger else 0
                    if already == 0 and checkout["status"] in ("refunded", "partially_refunded"):
                        # Pre-ledger refund: amount unknown, fail closed
                        # rather than risk refunding more than was paid.
                        return 409, {"error": "refund already recorded; reconcile manually"}
                    if amount_cumulative:
                        if amount_paise <= already:
                            # A delayed or repeated cumulative notification is
                            # already reflected in our monotonically increasing
                            # checkout ledger.
                            return 200, {"ok": True, "deduplicated": True}
                        refund_amount = amount_paise - already
                        refund_ledger_key = _idem_key(
                            f"refund-cumulative:{provider}:{match_ref}", str(amount_paise), limit=300)
                    else:
                        refund_amount = amount_paise
                    if refund_amount <= 0 or already + refund_amount > expected["amount_paise"]:
                        return 409, {"error": "refund exceeds remaining paid amount"}
            elif checkout and checkout["status"] in (
                    "paid", "partially_refunded", "refunded", "failed"):
                # Late/duplicate failure must not downgrade a paid plan,
                # create a failed order, or email payment_failed.
                return 200, {"ok": True, "deduplicated": True, "ignored": True}
            full_refund = bool(is_refund and refund_amount is not None
                and self._one("SELECT COALESCE(SUM(amount_paise),0) s FROM checkout_refund_ledger WHERE checkout_ref=?", (match_ref,))["s"]
                + refund_amount >= expected["amount_paise"])
            order_status = ("paid" if is_success else
                            "refunded" if full_refund else
                            "partially_refunded" if is_refund else "failed")
            # Admin order this checkout paid for (for refund sync): via
            # the success billing event, else a unique paid order match.
            admin_order = None
            if is_refund:
                admin_order = self._one(
                    "SELECT o.* FROM orders o JOIN billing_events b "
                    "ON b.idempotency_key=o.idempotency_key "
                    "WHERE b.provider_ref=? AND o.workspace_id=? "
                    "AND o.status IN ('paid','partially_refunded') AND LOWER(b.event) NOT LIKE '%refund%'",
                    (match_ref, workspace_id))
                if admin_order is None:
                    cands = self._all(
                        "SELECT o.* FROM orders o WHERE o.workspace_id=? AND o.plan=? "
                        "AND o.provider=? AND o.status IN ('paid','partially_refunded') "
                        "AND NOT EXISTS (SELECT 1 FROM billing_events b WHERE b.idempotency_key=o.idempotency_key AND LOWER(b.event) LIKE '%refund%')",
                        (workspace_id, plan, provider))
                    admin_order = cands[0] if len(cands) == 1 else None
                if admin_order is None:
                    return 409, {"error": "refund purchase cannot be uniquely reconciled"}
            try:
                self.db.execute("BEGIN IMMEDIATE")
                event_amount = (expected["amount_ex_gst_inr"] if is_success else
                                round(refund_amount / 118.0, 2) if is_refund else 0)
                self.db.execute(
                    "INSERT INTO billing_events VALUES(?,?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, workspace_id, provider, event,
                     event_amount, key, time.time(), payload_hash,
                     # Success rows bind to the checkout ref so a later
                     # refund can find the paid admin order exactly.
                     match_ref if is_success else provider_ref))
                if is_success:
                    sub = self._one("SELECT plan,status,current_period_end FROM subscriptions WHERE workspace_id=?", (workspace_id,))
                    # Early same-plan renewal extends from the current
                    # period end; it must not erase already-paid days.
                    if (sub and sub["plan"] == plan and sub["status"] == "active"
                            and sub["current_period_end"]
                            and float(sub["current_period_end"]) > time.time()):
                        period_end = float(sub["current_period_end"]) + 30 * 86400
                    newer = self._one(
                        "SELECT provider_ref FROM checkout_orders WHERE workspace_id=? "
                        "AND status IN ('paid','partially_refunded') AND created_at>? "
                        "AND plan!=? LIMIT 1", (workspace_id, checkout["created_at"] or 0, plan))
                    if newer:
                        # Real payment received for an obsolete checkout.
                        # Keep it refundable and visible in billing history,
                        # but never overwrite the newer purchased plan.
                        requires_review = True
                        if sub and sub["current_period_end"]:
                            period_end = float(sub["current_period_end"])
                    else:
                        self.db.execute("UPDATE workspaces SET plan=? WHERE id=?", (plan, workspace_id))
                        self.db.execute("INSERT OR REPLACE INTO subscriptions VALUES(?,?,'active',?,?,?)",
                            (workspace_id, plan, provider, provider_ref, period_end))
                        activated = True
                    self.db.execute("UPDATE checkout_orders SET status='paid',paid_at=? WHERE provider_ref=?",
                        (time.time(), match_ref))
                elif is_refund:
                    self.db.execute(
                        "INSERT OR IGNORE INTO checkout_refund_ledger VALUES(?,?,?,?)",
                        (match_ref, refund_amount,
                         refund_ledger_key,
                         time.time()))
                    if admin_order is not None:
                        now = time.time()
                        self.db.execute(
                            "INSERT OR IGNORE INTO refund_requests(id,workspace_id,order_id,amount_paise,reason,status,idempotency_key,created_at,updated_at,failure_reason,provider_ref) "
                            "VALUES(?,?,?,?,?,'processed',?,?,?,'',?)",
                            (uuid.uuid4().hex, workspace_id, admin_order["id"],
                             refund_amount, "provider cumulative webhook" if amount_cumulative else "provider webhook",
                             _idem_key("webhook", key, limit=300), now, now,
                             provider_ref))
                        self.db.execute("UPDATE orders SET status=? WHERE id=?",
                                        (order_status, admin_order["id"]))
                    if full_refund:
                        newer=self._one("SELECT provider_ref FROM checkout_orders WHERE workspace_id=? AND status IN ('paid','partially_refunded') AND provider_ref!=? AND created_at>? LIMIT 1",(workspace_id,match_ref,checkout["created_at"] or 0))
                        if not newer:
                            self.db.execute("UPDATE workspaces SET plan='trial' WHERE id=?", (workspace_id,))
                            self.db.execute("UPDATE subscriptions SET status='refunded' WHERE workspace_id=?", (workspace_id,))
                        self.db.execute("UPDATE checkout_orders SET status='refunded' WHERE provider_ref=?", (match_ref,))
                    else:
                        self.db.execute("UPDATE checkout_orders SET status='partially_refunded' WHERE provider_ref=?", (match_ref,))
                else:
                    if checkout:
                        self.db.execute("UPDATE checkout_orders SET status='failed' WHERE provider_ref=? AND status='pending'", (match_ref,))
                    # Only a due renewal of the same plan goes past_due.
                    # A failed upgrade/downgrade attempt (or a failure
                    # before the paid period ends) must not downgrade a
                    # subscription the customer already paid for.
                    self.db.execute("UPDATE subscriptions SET status='past_due' WHERE workspace_id=? AND status='active' AND plan=? AND current_period_end IS NOT NULL AND current_period_end<=?",
                        (workspace_id, plan, time.time()))
                order_amount = expected["amount_ex_gst_inr"]
                if is_refund:
                    order_amount = round(refund_amount / 118.0, 2)
                order = self.admin.create_order(
                    workspace_id, plan, order_amount,
                    provider=provider, provider_ref=provider_ref,
                    status=order_status, idempotency_key=str(key), commit=False)
                self.db.commit()
            except Exception:
                self.db.rollback()
                return 500, {"error": "billing transaction failed"}
        owner = self._one(
            "SELECT u.email,u.display_name FROM workspaces w "
            "JOIN users u ON u.id=w.owner_id WHERE w.id=?", (workspace_id,))
        if owner:
            kind = ("receipt" if is_success else
                    "payment_failed" if is_failure else "receipt")
            mail_amount = (refund_amount / 100.0 if is_refund
                           else expected["amount_inr"])
            self.email_sender.send_template(
                owner["email"], kind, idempotency_key=f"receipt:{key}",
                name=owner["display_name"] or "there", plan=plan.title(),
                amount=f"₹{mail_amount:,.2f}",
                receipt_id=str(key)[:12],
                date=time.strftime("%d %b %Y", time.gmtime()),
                method=provider.title(),
                renewal=time.strftime("%d %b %Y", time.gmtime(period_end)))
        current = self._one("SELECT plan FROM workspaces WHERE id=?", (workspace_id,))
        return 200, {"ok": True, "event": event,
                     "activated": activated,
                     "requires_review": requires_review,
                     "plan": current["plan"] if current else plan,
                     "order": order}

    # -- refund workflow -------------------------------------------------
    def request_refund(self, token, workspace_id, order_id, amount_paise,
                       reason="", idempotency_key=None):
        user, err = self._require(token, workspace_id, "admin")
        if err: return err
        if isinstance(amount_paise,bool) or (isinstance(amount_paise,float)
                and not amount_paise.is_integer()):
            return 400, {"error":"amount_paise must be a positive integer"}
        try: amount_paise=int(amount_paise)
        except (TypeError,ValueError): return 400, {"error":"amount_paise must be a positive integer"}
        key=_idem_key(str(workspace_id), idempotency_key, limit=200)
        legacy=_legacy_idem_key(workspace_id,idempotency_key,160,key)
        with self.lock:
            existing=self._one("SELECT * FROM refund_requests WHERE idempotency_key IN (?,?) ORDER BY CASE WHEN idempotency_key=? THEN 0 ELSE 1 END LIMIT 1",(key,legacy,key))
            if existing:
                if existing["order_id"]!=order_id or int(existing["amount_paise"])!=amount_paise:
                    return 409, {"error":"idempotency key conflict"}
                return 200, {"ok":True,"deduplicated":True,"refund":existing}
            order=self._one("SELECT * FROM orders WHERE id=? AND workspace_id=?",(order_id,workspace_id))
            if (not order or order["status"] not in ("paid","partially_refunded")
                    or self._one("SELECT id FROM billing_events WHERE idempotency_key=? AND LOWER(event) LIKE '%refund%'", (order["idempotency_key"],))):
                return 409, {"error":"only an original paid purchase can be refunded"}
            paid_paise=int(round((order["amount_inr"]*1.18)*100))
            used=self._one("SELECT COALESCE(SUM(amount_paise),0) s FROM refund_requests WHERE order_id=? AND status IN ('requested','approved','processed')",(order_id,))
            if amount_paise<=0 or amount_paise>paid_paise-int(used["s"] if used else 0):
                return 400, {"error":"refund amount exceeds remaining paid amount"}
            rid=uuid.uuid4().hex; now=time.time()
            self.db.execute("INSERT INTO refund_requests(id,workspace_id,order_id,amount_paise,reason,status,idempotency_key,created_at,updated_at) VALUES(?,?,?,?,?,'requested',?,?,?)",
                (rid,workspace_id,order_id,amount_paise,str(reason or "")[:500],key,now,now))
            self.db.commit()
        return 201, {"ok":True,"refund":self._one("SELECT * FROM refund_requests WHERE id=?",(rid,))}

    def decide_refund(self, admin_user, refund_id, action, failure_reason="", provider_ref=""):
        if action not in ("approve","reject","process","fail","retry"):
            return 400, {"error":"action must be approve/reject/process/fail/retry"}
        with self.lock:
            row=self._one("SELECT * FROM refund_requests WHERE id=?",(refund_id,))
            if not row: return 404, {"error":"refund not found"}
            transitions={"requested":{"approve":"approved","reject":"rejected","fail":"failed"},
                         "approved":{"process":"processed","reject":"rejected","fail":"failed"},
                         "failed":{"retry":"requested"}}
            nxt=transitions.get(row["status"],{}).get(action)
            if not nxt: return 409, {"error":f"cannot {action} a {row['status']} refund"}
            if action=="process":
                pref=str(provider_ref or row["provider_ref"] or "").strip()
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]{5,199}", pref):
                    return 400, {"error":"provider_ref (verified provider confirmation) required to mark refund processed"}
                clash=self._one("SELECT id FROM refund_requests WHERE provider_ref=? AND status='processed' AND id!=?",(pref,refund_id))
                if clash: return 409, {"error":"provider_ref already used for another processed refund"}
            if action in ("retry","process"):
                order0=self._one("SELECT * FROM orders WHERE id=?",(row["order_id"],))
                if (not order0 or order0["status"] not in ("paid","partially_refunded")
                        or self._one("SELECT id FROM billing_events WHERE idempotency_key=? AND LOWER(event) LIKE '%refund%'", (order0["idempotency_key"],))):
                    return 409, {"error":"order no longer refundable"}
                paid0=int(round((order0["amount_inr"]*1.18)*100))
                others=self._one("SELECT COALESCE(SUM(amount_paise),0) s FROM refund_requests WHERE order_id=? AND id!=? AND status IN ('requested','approved','processed')",(row["order_id"],refund_id))
                if int(row["amount_paise"])>paid0-int(others["s"] if others else 0):
                    return 409, {"error":"refund exceeds remaining paid amount"}
                if action=="process":
                    # A cumulative notification does not identify each refund.
                    # Avoid counting a verified individual Stripe refund on top
                    # of an already-recorded aggregate without reconciliation.
                    if order0["provider"] == "stripe" and self._one(
                        "SELECT id FROM refund_requests WHERE order_id=? AND status='processed' AND (reason='provider cumulative webhook' OR (reason='provider webhook' AND SUBSTR(provider_ref,1,3)='ch_')) LIMIT 1", (row["order_id"],)):
                        return 409, {"error":"cumulative Stripe refunds must be reconciled by signed charge totals"}
                    provider = self.billing.get(order0["provider"])
                    try:
                        confirmed = bool(provider and provider.verify_refund(
                            pref, order0["provider_ref"], int(row["amount_paise"])))
                    except Exception:
                        confirmed = False
                    if not confirmed:
                        return 409, {"error":"provider refund could not be independently verified"}
            try:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("UPDATE refund_requests SET status=?,updated_at=?,failure_reason=?,provider_ref=CASE WHEN ?='' THEN provider_ref ELSE ? END WHERE id=?",(nxt,time.time(),str(failure_reason or "")[:300] if nxt=="failed" else "",str(provider_ref or "")[:200],str(provider_ref or "")[:200],refund_id))
                if nxt=="processed":
                    order=self._one("SELECT * FROM orders WHERE id=?",(row["order_id"],))
                    total=self._one("SELECT COALESCE(SUM(amount_paise),0) s FROM refund_requests WHERE order_id=? AND status='processed'",(row["order_id"],))
                    paid_paise=int(round((order["amount_inr"]*1.18)*100)) if order else 0
                    full=int(total["s"] if total else 0)>=paid_paise
                    self.db.execute("UPDATE orders SET status=? WHERE id=?",("refunded" if full else "partially_refunded",row["order_id"]))
                    # Sync the checkout + refund ledger so a later provider
                    # refund webhook for the same money cannot refund twice.
                    checkout=self._one(
                        "SELECT c.* FROM checkout_orders c JOIN billing_events b "
                        "ON b.provider_ref=c.provider_ref JOIN orders o "
                        "ON o.idempotency_key=b.idempotency_key WHERE o.id=?",
                        (row["order_id"],))
                    if checkout is None and order:
                        cands=self._all(
                            "SELECT * FROM checkout_orders WHERE workspace_id=? AND plan=? AND provider=? AND status IN ('paid','partially_refunded')",
                            (row["workspace_id"],order["plan"],order["provider"]))
                        checkout=cands[0] if len(cands)==1 else None
                    if checkout is not None:
                        self.db.execute(
                            "INSERT OR IGNORE INTO checkout_refund_ledger VALUES(?,?,?,?)",
                            (checkout["provider_ref"],int(row["amount_paise"]),
                             _idem_key(f"refund:{order['provider'] if order else ''}",
                                       pref, limit=300),time.time()))
                        self.db.execute("UPDATE checkout_orders SET status=? WHERE provider_ref=?",
                                        ("refunded" if full else "partially_refunded",
                                         checkout["provider_ref"]))
                    if full:
                        # The authoritative checkout table contains purchases,
                        # never refund mirror rows. A partial refund mirror
                        # created later must not count as a newer purchase.
                        if checkout is not None:
                            newer=self._one("SELECT provider_ref FROM checkout_orders WHERE workspace_id=? AND provider_ref!=? AND status IN ('paid','partially_refunded') AND created_at>? LIMIT 1",
                                (row["workspace_id"],checkout["provider_ref"],checkout["created_at"] or 0))
                        else:
                            # Legacy manually-created purchases may not have
                            # checkout rows. Explicitly exclude refund mirrors.
                            newer=self._one("SELECT o.id FROM orders o WHERE o.workspace_id=? AND o.id!=? AND o.status IN ('paid','partially_refunded') AND o.created_at>? AND NOT EXISTS (SELECT 1 FROM billing_events b WHERE b.idempotency_key=o.idempotency_key AND LOWER(b.event) LIKE '%refund%') LIMIT 1",
                                (row["workspace_id"],row["order_id"],order["created_at"] if order else 0))
                        if not newer:
                            self.db.execute("UPDATE workspaces SET plan='trial' WHERE id=?",(row["workspace_id"],))
                            self.db.execute("UPDATE subscriptions SET status='refunded' WHERE workspace_id=?",(row["workspace_id"],))
                self.db.commit()
            except Exception:
                self.db.rollback(); return 500, {"error":"refund transaction failed"}
        self.admin._audit(admin_user,"refunds."+action,refund_id)
        return 200, {"ok":True,"refund":self._one("SELECT * FROM refund_requests WHERE id=?",(refund_id,))}

    # -- bookings / slot reservation ----------------------------------
    def _release_expired_bookings(self, now=None):
        now = now or time.time()
        with self.lock:
            cur=self.db.execute("UPDATE bookings SET status='expired',updated_at=? WHERE status='held' AND expires_at<=?",(now,now))
            self.db.commit(); return cur.rowcount
    def _booking_token(self, booking_id):
        # Domain-separated HMAC: repeat an authenticated reserve request
        # without persisting a plaintext booking credential.
        return hmac.new(self._otp_secret, ("booking-token:" + booking_id).encode(), hashlib.sha256).hexdigest()

    def create_booking(self, token, workspace_id, slot_start, slot_end=None,
                       ttl_seconds=900, idempotency_key=None):
        user, err=self._require(token, workspace_id, "member")
        if err: return err
        if isinstance(slot_start,bool) or isinstance(slot_end,bool):
            return 400,{"error":"slot times must be epoch seconds"}
        try: start=float(slot_start)
        except (TypeError,ValueError): return 400,{"error":"slot_start must be epoch seconds"}
        try: end=float(slot_end) if slot_end is not None else start+3600
        except (TypeError,ValueError): return 400,{"error":"slot_end must be epoch seconds"}
        now=time.time()
        if not math.isfinite(start) or not math.isfinite(end) or end<=start or end-start>86400 or start<now-300 or start>now+366*86400:
            return 400,{"error":"invalid slot window"}
        ttl=_bounded_int(ttl_seconds,900,60,86400)
        key=_idem_key(workspace_id, idempotency_key, limit=200)
        legacy=_legacy_idem_key(workspace_id,idempotency_key,160,key)
        self._release_expired_bookings(now)
        with self.lock:
            existing=self._one("SELECT * FROM bookings WHERE idempotency_key IN (?,?) ORDER BY CASE WHEN idempotency_key=? THEN 0 ELSE 1 END LIMIT 1",(key,legacy,key))
            if existing:
                if (existing["user_id"]!=user["id"] or float(existing["slot_start"])!=start
                        or float(existing["slot_end"])!=end):
                    return 409,{"error":"idempotency key conflict"}
                result={"ok":True,"deduplicated":True,"booking":{k:existing[k] for k in existing.keys() if k!="token_hash"}}
                if existing["status"]=="held":
                    raw=self._booking_token(existing["id"])
                    if not hmac.compare_digest(existing["token_hash"] or "", _hash(raw)):
                        # Legacy random token or rotated secret: only the
                        # authenticated booking owner with the original key
                        # can recover it, and the old credential is revoked.
                        self.db.execute("UPDATE bookings SET token_hash=? WHERE id=? AND status='held'",(_hash(raw),existing["id"]))
                        self.db.commit()
                    result["booking_token"]=raw
                return 200,result
            # Duplicate-session guard: same user/workspace overlapping active slot.
            dup=self._one("SELECT id FROM bookings WHERE workspace_id=? AND user_id=? AND status IN ('held','confirmed') AND slot_start<? AND slot_end>?",(workspace_id,user["id"],end,start))
            if dup: return 409,{"error":"duplicate active booking for this slot","booking_id":dup["id"]}
            quota=self._one("SELECT COUNT(*) c FROM bookings WHERE workspace_id=? AND status IN ('held','confirmed') AND slot_end>?",(workspace_id,now))
            if quota and int(quota["c"])>=10: return 429,{"error":"workspace active booking quota reached"}
            uquota=self._one("SELECT COUNT(*) c FROM bookings WHERE user_id=? AND status IN ('held','confirmed') AND slot_end>?",(user["id"],now))
            if uquota and int(uquota["c"])>=5: return 429,{"error":"user active booking quota reached"}
            # Global overlap: one twin, one slot — any workspace/user.
            clash=self._one("SELECT id FROM bookings WHERE status IN ('held','confirmed') AND slot_start<? AND slot_end>?",(end,start))
            if clash: return 409,{"error":"slot already reserved"}
            bid=uuid.uuid4().hex; raw=self._booking_token(bid)
            try:
                self.db.execute("INSERT INTO bookings VALUES(?,?,?,?,?,'held',?,?,?,?,?)",
                    (bid,workspace_id,user["id"],start,end,_hash(raw),now+ttl,key,now,now))
                self.db.commit()
            except Exception:
                self.db.rollback(); return 409,{"error":"slot already reserved"}
        row=self._one("SELECT * FROM bookings WHERE id=?",(bid,))
        return 201,{"ok":True,"booking_token":raw,"booking":{k:row[k] for k in row.keys() if k!="token_hash"}}
    def booking_action(self, token, workspace_id, booking_id, action, booking_token=""):
        user, err=self._require(token, workspace_id, "member")
        if err: return err
        if action not in ("confirm","cancel","release"): return 400,{"error":"invalid booking action"}
        self._release_expired_bookings()
        with self.lock:
            row=self._one("SELECT * FROM bookings WHERE id=? AND workspace_id=?",(booking_id,workspace_id))
            if not row: return 404,{"error":"booking not found"}
            if row["user_id"]!=user["id"] and ROLES.get(user.get("_role") or "",0)<ROLES["admin"]:
                return 403,{"error":"not your booking"}
            if action=="confirm" and not booking_token:
                return 403,{"error":"booking token required to confirm"}
            if booking_token and not hmac.compare_digest(row["token_hash"] or "",_hash(booking_token)):
                return 403,{"error":"invalid booking token"}
            if action=="confirm":
                if row["status"]=="confirmed": nxt="confirmed"
                elif row["status"]!="held": return 409,{"error":f"cannot confirm a {row['status']} booking"}
                else: nxt="confirmed"
            else:
                if row["status"] not in ("held","confirmed"): return 409,{"error":f"cannot cancel a {row['status']} booking"}
                nxt="cancelled"
            self.db.execute("UPDATE bookings SET status=?,updated_at=? WHERE id=?",(nxt,time.time(),booking_id)); self.db.commit()
        row=self._one("SELECT * FROM bookings WHERE id=?",(booking_id,))
        return 200,{"ok":True,"booking":{k:row[k] for k in row.keys() if k!="token_hash"}}
    def list_bookings(self, token, workspace_id):
        user, err=self._require(token, workspace_id, "member")
        if err: return err
        self._release_expired_bookings()
        return 200,{"bookings":self._all("SELECT id,workspace_id,user_id,slot_start,slot_end,status,expires_at,created_at,updated_at FROM bookings WHERE workspace_id=? ORDER BY slot_start DESC LIMIT 200",(workspace_id,))}
    # -- feedback -------------------------------------------------------
    def submit_feedback(self, token, rating, message="", workspace_id=""):
        user, err=self._require(token)
        if err: return err
        if isinstance(rating,bool): return 400,{"error":"rating must be 1..5"}
        try: rating=int(rating)
        except (TypeError,ValueError): return 400,{"error":"rating must be 1..5"}
        if rating<1 or rating>5: return 400,{"error":"rating must be 1..5"}
        if workspace_id and not self._member_role(workspace_id,user["id"]): workspace_id=""
        fid=uuid.uuid4().hex
        with self.lock:
            self.db.execute("INSERT INTO feedback VALUES(?,?,?,?,?,'new',?)",(fid,user["id"],workspace_id or "",rating,str(message or "")[:2000],time.time())); self.db.commit()
        return 201,{"ok":True,"feedback_id":fid}
    # -- durable outbox + DLQ ------------------------------------------
    def enqueue_outbox(self, kind, payload=None, idempotency_key=None):
        kind=str(kind or "").strip()
        if not kind or len(kind)>60:
            return 400,{"error":"kind required (max 60 chars)"}
        if payload is None: payload={}
        if not isinstance(payload,dict):
            return 400,{"error":"payload must be an object"}
        if _nested_secret(payload): return 400,{"error":"secrets must not enter outbox"}
        try:
            # Normalise through JSON so replay comparison matches what
            # was stored (int keys, tuples) and non-serialisable payloads
            # fail cleanly instead of crashing the caller.
            payload=json.loads(json.dumps(payload))
        except (TypeError,ValueError):
            return 400,{"error":"payload must be JSON serialisable"}
        if len(json.dumps(payload))>16384:
            return 413,{"error":"payload too large"}
        key=_idem_key("", idempotency_key, limit=200); now=time.time()
        legacy=_legacy_idem_key("",idempotency_key,200,key)
        with self.lock:
            ex=self._one("SELECT id,status,kind,payload_json FROM outbox_events WHERE idempotency_key IN (?,?) ORDER BY CASE WHEN idempotency_key=? THEN 0 ELSE 1 END LIMIT 1",(key,legacy,key))
            if ex:
                if ex["kind"]!=kind or json.loads(ex["payload_json"] or "{}")!=payload:
                    return 409,{"error":"idempotency key conflict"}
                return 200,{"ok":True,"deduplicated":True,"outbox":{"id":ex["id"],"status":ex["status"]}}
            oid=uuid.uuid4().hex
            self.db.execute("INSERT INTO outbox_events(id,kind,payload_json,status,attempts,next_attempt_at,last_error,idempotency_key,created_at,updated_at) VALUES(?,?,?,'pending',0,?,'',?,?,?)",(oid,kind,json.dumps(payload),now,key,now,now)); self.db.commit()
        return 201,{"ok":True,"outbox_id":oid}
    def process_outbox(self, handler, max_attempts=5, limit=50, *, idempotent_handler=False):
        """Deliver due events. Only explicitly idempotent handlers may
        automatically retry an ambiguous stale claim after a worker crash."""
        now=time.time(); done=failed=dead=0
        max_attempts=_bounded_int(max_attempts,5,1,20)
        claim=uuid.uuid4().hex
        with self.lock:
            # Reclaim stale claims (>10 min: crashed worker).
            try: stale=max(60,int(os.environ.get('AI_TWIN_OUTBOX_STALE_SECONDS','600') or 600))
            except (TypeError,ValueError): stale=600
            # A stale claim means the worker died mid-delivery: that
            # attempt counts, else a crash-looping handler redelivers
            # forever and never reaches the DLQ.
            if idempotent_handler:
                # Both the original claimant and the reaper must explicitly
                # promise idempotency. Historical claims default to unsafe.
                cur=self.db.execute("UPDATE outbox_events SET attempts=attempts+1,status='dead',claim_token='',claimed_at=NULL,claim_idempotent=0,last_error='worker died mid-delivery' WHERE status='processing' AND claimed_at<? AND claim_idempotent=1 AND attempts+1>=?",(now-stale,max_attempts))
                dead+=cur.rowcount
                self.db.execute("UPDATE outbox_events SET attempts=attempts+1,status='pending',claim_token='',claimed_at=NULL,claim_idempotent=0 WHERE status='processing' AND claimed_at<? AND claim_idempotent=1 AND attempts+1<?",(now-stale,max_attempts))
            # Unknown delivery cannot be replayed automatically, even by
            # a reaper whose own handler is idempotent.
            cur=self.db.execute("UPDATE outbox_events SET attempts=attempts+1,status='dead',claim_token='',claimed_at=NULL,claim_idempotent=0,last_error='delivery outcome unknown; reconcile before retry' WHERE status='processing' AND claimed_at<?",(now-stale,))
            dead+=cur.rowcount
            ids=[r[0] for r in self.db.execute("SELECT id FROM outbox_events WHERE status IN ('pending','failed') AND next_attempt_at<=? ORDER BY created_at LIMIT ?",(now,_bounded_int(limit,50,1,500)))]
            for oid in ids:
                # Guarded claim: concurrent worker that already claimed wins;
                # never overwrite its token and double-deliver (Postgres).
                self.db.execute("UPDATE outbox_events SET status='processing',claimed_at=?,claim_token=?,claim_idempotent=? WHERE id=? AND status IN ('pending','failed')",(now,claim,int(idempotent_handler),oid))
            self.db.commit()
        rows=self._all("SELECT * FROM outbox_events WHERE claim_token=? AND status='processing'",(claim,))
        lost_claim=0
        stop=threading.Event()

        def heartbeat():
            # Extend the whole batch while a slow handler runs. A reaper
            # can reclaim only after a real gap in ownership heartbeats.
            while not stop.wait(max(1.0, stale / 3.0)):
                with self.lock:
                    if stop.is_set():
                        return
                    try:
                        self.db.execute("UPDATE outbox_events SET claimed_at=? WHERE claim_token=? AND status='processing'",(time.time(),claim))
                        self.db.commit()
                    except Exception:
                        self.db.rollback()
                        return

        lease=threading.Thread(target=heartbeat, name="outbox-lease", daemon=True) if rows else None
        if lease:
            lease.start()
        try:
            for row in rows:
                # Confirm ownership before the side effect; the heartbeat
                # cannot renew a claim that another worker invalidated.
                with self.lock:
                    cur=self.db.execute("UPDATE outbox_events SET claimed_at=? WHERE id=? AND claim_token=? AND status='processing'",(time.time(),row["id"],claim))
                    self.db.commit()
                    if cur.rowcount != 1:
                        lost_claim+=1
                        continue
                try:
                    handler(row["kind"], json.loads(row["payload_json"] or "{}"))
                except Exception as exc:
                    attempts=int(row["attempts"])+1
                    status="dead" if attempts>=max_attempts else "failed"
                    nxt=time.time()+min(3600, 30*(2**(attempts-1)))
                    with self.lock:
                        safe=re.sub(r"(?i)(bearer\s+\S+|re_[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{8,}|(?:secret|password|api[_-]?key|token)\s*[:=]\s*\S+)","[redacted]",f"{type(exc).__name__}: {exc}")[:300]
                        cur=self.db.execute("UPDATE outbox_events SET status=?,attempts=?,next_attempt_at=?,last_error=?,claim_token='',claim_idempotent=0,updated_at=? WHERE id=? AND claim_token=? AND status='processing'",(status,attempts,nxt,safe,time.time(),row["id"],claim)); self.db.commit()
                    if cur.rowcount == 1:
                        failed+=1
                        dead+=int(status=="dead")
                    else:
                        lost_claim+=1
                else:
                    with self.lock:
                        cur=self.db.execute("UPDATE outbox_events SET status='delivered',attempts=attempts+1,claim_token='',claim_idempotent=0,updated_at=? WHERE id=? AND claim_token=? AND status='processing'",(time.time(),row["id"],claim)); self.db.commit()
                    if cur.rowcount == 1:
                        done+=1
                    else:
                        # A worker that lost ownership cannot claim success.
                        # The durable row requires provider reconciliation.
                        lost_claim+=1
        finally:
            stop.set()
            if lease:
                lease.join(timeout=1)
        return {"delivered":done,"failed":failed,"dead":dead,"lost_claim":lost_claim}
    def admin_outbox(self, user, action="", outbox_id="", reconciled=False):
        self.admin._audit(user,"outbox."+(action or "list"),outbox_id)
        if action=="retry" and outbox_id:
            with self.lock:
                row=self._one("SELECT last_error FROM outbox_events WHERE id=?", (outbox_id,))
                if row and "delivery outcome unknown" in (row["last_error"] or "") and reconciled is not True:
                    return 409, {"error":"confirm provider non-delivery before retrying; reconciled=true required"}
                cur=self.db.execute("UPDATE outbox_events SET status='pending',attempts=0,next_attempt_at=?,last_error='',claim_token='',claimed_at=NULL,claim_idempotent=0,updated_at=? WHERE id=? AND status IN ('dead','failed')",(time.time(),time.time(),outbox_id)); self.db.commit()
            return (200,{"ok":True,"retried":cur.rowcount}) if cur.rowcount else (404,{"error":"dead/failed outbox event not found"})
        return 200,{"outbox":self._all("SELECT id,kind,status,attempts,next_attempt_at,last_error,created_at,updated_at FROM outbox_events ORDER BY created_at DESC LIMIT 200"),
                    "dead_letter":self._all("SELECT id,kind,attempts,last_error,created_at FROM outbox_events WHERE status='dead' ORDER BY created_at DESC LIMIT 200")}
    # -- admin / privacy -------------------------------------------------
    def admin_analytics(self, token, workspace_id):
        user, err = self._require(token, workspace_id, "admin")
        if err:
            return err
        return 200, {
            "workspace_id": workspace_id,
            "members": self._one(
                "SELECT COUNT(*) c FROM memberships WHERE workspace_id=?",
                (workspace_id,))["c"],
            "usage": self.usage_summary(workspace_id),
            "usage_by_kind": self._all(
                "SELECT kind, SUM(minutes) minutes, COUNT(*) events "
                "FROM usage_events WHERE workspace_id=? GROUP BY kind",
                (workspace_id,)),
            "billing_events": self._all(
                "SELECT provider,event,amount_inr,created_at "
                "FROM billing_events WHERE workspace_id=?",
                (workspace_id,)),
        }

    def privacy(self, token, settings=None):
        user, err = self._require(token)
        if err:
            return err
        if settings is not None:
            if not isinstance(settings,dict) or len(json.dumps(settings,default=str))>4096:
                return 400, {"error": "settings must be a small object"}
            settings={k:v for k,v in settings.items()
                      if k in ("training_opt_out","retention_days","email_notifications","analytics_opt_in")
                      and isinstance(v,(bool,int))}
            if "retention_days" in settings:
                settings["retention_days"]=_bounded_int(settings["retention_days"],90,1,3650)
            with self.lock:
                self.db.execute(
                    "INSERT OR REPLACE INTO privacy_settings VALUES(?,?)",
                    (user["id"], json.dumps(settings)))
                self.db.commit()
            return 200, {"ok": True, "settings": settings}
        row = self._one(
            "SELECT settings_json FROM privacy_settings WHERE user_id=?",
            (user["id"],))
        return 200, {"settings": json.loads(row["settings_json"])
                     if row else {"training_opt_out": True,
                                  "retention_days": 90}}

    def export_user(self, token):
        user, err = self._require(token)
        if err:
            return err
        uid = user["id"]
        ws_ids = [r["workspace_id"] for r in self._all(
            "SELECT workspace_id FROM memberships WHERE user_id=?", (uid,))]
        owned = [r["id"] for r in self._all(
            "SELECT id FROM workspaces WHERE owner_id=?", (uid,))]
        scope = sorted(set(ws_ids) | set(owned))
        # Financial records only for workspaces the user owns or admins;
        # a plain member must not export another tenant's billing.
        finance_scope=[wid for wid in scope if wid in owned or
                       ROLES.get(self._member_role(wid,uid) or "",0)>=ROLES["admin"]]
        def finance(sql):
            out=[]
            for wid in finance_scope: out+=self._all(sql,(wid,))
            return out
        def scoped(sql):
            out = []
            for wid in scope:
                out += self._all(sql, (wid,))
            return out
        tickets = self._all(
            "SELECT * FROM support_tickets WHERE user_id=?", (uid,))
        messages = []
        for t in tickets:
            messages += self._all(
                "SELECT * FROM ticket_messages WHERE ticket_id=?",
                (t["id"],))
        return 200, {
            "user": {k: user[k] for k in
                     ("id", "email", "display_name", "created_at")},
            "workspaces": self.list_workspaces(token)[1]["workspaces"],
            "memberships": self._all(
                "SELECT * FROM memberships WHERE user_id=?", (uid,)),
            "subscriptions": finance(
                "SELECT * FROM subscriptions WHERE workspace_id=?"),
            "usage_events": scoped(
                "SELECT * FROM usage_events WHERE workspace_id=?"),
            "billing_events": finance(
                "SELECT * FROM billing_events WHERE workspace_id=?"),
            "orders": finance(
                "SELECT * FROM orders WHERE workspace_id=?"),
            "invites": self._all(
                "SELECT id,workspace_id,email,role,expires_at,accepted_at "
                "FROM invites WHERE email=?", (user["email"],)),
            "tickets": tickets, "ticket_messages": messages,
            "analytics_events": self._all(
                "SELECT * FROM analytics_events WHERE user_id=?", (uid,)),
            "cookie_consents": self._all(
                "SELECT * FROM cookie_consents WHERE user_id=?", (uid,)),
            "checkout_orders": finance("SELECT provider_ref,workspace_id,plan,provider,amount_paise,status,created_at,expires_at,paid_at FROM checkout_orders WHERE workspace_id=?"),
            "refund_requests": finance("SELECT id,workspace_id,order_id,amount_paise,reason,status,provider_ref,created_at,updated_at FROM refund_requests WHERE workspace_id=?"),
            "bookings": self._all("SELECT id,workspace_id,user_id,slot_start,slot_end,status,expires_at,created_at FROM bookings WHERE user_id=?",(uid,)),
            "feedback": self._all("SELECT * FROM feedback WHERE user_id=?", (uid,)),
            "privacy": self.privacy(token)[1]["settings"],
        }

    def delete_user(self, token):
        user, err = self._require(token)
        if err:
            return err
        uid, email = user["id"], user["email"]
        with self.lock:
            owned = [r[0] for r in self.db.execute(
                "SELECT id FROM workspaces WHERE owner_id=?", (uid,))]
            for wid in owned:
                # Orders/invoices retained anonymised for tax law.
                self.db.execute(
                    "UPDATE orders SET workspace_id='deleted',user_id='',provider_ref='' "
                    "WHERE workspace_id=?", (wid,))
                self.db.execute("UPDATE checkout_orders SET workspace_id='deleted',provider_ref='deleted-'||provider_ref WHERE workspace_id=?",(wid,))
                self.db.execute("UPDATE refund_requests SET workspace_id='deleted',reason='' WHERE workspace_id=?",(wid,))
                # Explicit literal SQL per table (SAST S608).
                for query in (
                        "DELETE FROM usage_events WHERE workspace_id=?",
                        "DELETE FROM billing_events WHERE workspace_id=?",
                        "DELETE FROM tenant_config WHERE workspace_id=?",
                        "DELETE FROM invites WHERE workspace_id=?",
                        "DELETE FROM memberships WHERE workspace_id=?",
                        "DELETE FROM subscriptions WHERE workspace_id=?",
                        "DELETE FROM bookings WHERE workspace_id=?"):
                    self.db.execute(query, (wid,))
                self.db.execute(
                    "UPDATE workspaces SET deleted_at=?,plan='trial',"
                    "name='Deleted workspace' WHERE id=?",
                    (time.time(), wid))
            ticket_ids = [r[0] for r in self.db.execute(
                "SELECT id FROM support_tickets WHERE user_id=?", (uid,))]
            for tid in ticket_ids:
                self.db.execute(
                    "DELETE FROM ticket_messages WHERE ticket_id=?",
                    (tid,))
            self.db.execute(
                "DELETE FROM support_tickets WHERE user_id=?", (uid,))
            self.db.execute(
                "DELETE FROM analytics_events WHERE user_id=?", (uid,))
            self.db.execute(
                "DELETE FROM cookie_consents WHERE user_id=?", (uid,))
            self.db.execute("DELETE FROM feedback WHERE user_id=?", (uid,))
            self.db.execute("DELETE FROM bookings WHERE user_id=?", (uid,))
            self.db.execute(
                "DELETE FROM privacy_settings WHERE user_id=?", (uid,))
            self.db.execute("DELETE FROM invites WHERE email=?", (email,))
            for query in (
                    "UPDATE api_events SET user_id='',workspace_id='',"
                    "client_id='' WHERE user_id=?",
                    "UPDATE error_events SET user_id='',workspace_id='',"
                    "client_id='' WHERE user_id=?"):
                self.db.execute(query, (uid,))
            self.db.execute("UPDATE cookie_consents SET user_id='',client_id='' WHERE user_id=?", (uid,))
            self.db.execute("UPDATE admin_audit SET target='deleted' WHERE target=?", (uid,))
            self.db.execute("DELETE FROM auth_tokens WHERE user_id=?", (uid,))
            self.db.execute("DELETE FROM otp_codes WHERE email=?", (email,))
            self.db.execute(
                "UPDATE users SET deleted_at=?,email=?,display_name='' "
                "WHERE id=?",
                (time.time(), f"deleted-{uid}@invalid", uid))
            self.db.execute(
                "UPDATE auth_tokens SET revoked_at=? WHERE user_id=?",
                (time.time(), uid))
            self.db.execute("DELETE FROM memberships WHERE user_id=?",
                            (uid,))
            self.db.commit()
        return 200, {"ok": True, "deleted": True}


    def _admin_support_routes(self, method, parts, p, token, headers):
        """Admin console + support + analytics + cookie consent."""
        query = {}
        if headers:
            query = headers.get("_query") or {}
        def q(name):
            return str(p.get(name) or query.get(name) or "")
        if parts == ["errors"] and method == "POST":
            user = self._user(token)
            wid = p.get("workspace_id", "")
            if not user or not self._member_role(wid, user["id"]):
                wid = ""
            eid = self.admin.record_error(
                p.get("kind", "frontend"), p.get("message", "error"),
                route=p.get("route", ""), status=p.get("status", 0),
                user_id=(user or {}).get("id", ""),
                workspace_id=wid,
                client_id=p.get("client_id", ""))
            return 201, {"ok": True, "error_id": eid}
        if parts == ["analytics", "events"] and method == "POST":
            return self.admin.record_analytics(self._user(token), p)
        if parts == ["consent", "cookies"] and method == "POST":
            return self.admin.record_cookie_consent(self._user(token), p)
        if parts[:1] == ["support"]:
            user, err = self._require(token)
            if err:
                return err
            if parts == ["support", "tickets"] and method == "POST":
                return self.admin.create_ticket(user, p)
            if parts == ["support", "tickets"] and method == "GET":
                return self.admin.list_tickets(user)
            if len(parts) == 3 and parts[1] == "tickets":
                if method == "GET":
                    return self.admin.ticket_detail(user, parts[2])
                if method in ("POST", "PATCH"):
                    return self.admin.update_ticket(user, parts[2], p)
            return 404, {"error": "not found"}
        if parts == ["announcements"] and method == "GET":
            return self.admin.announcements()
        if parts == ["flags"] and method == "GET":
            return self.admin.feature_flags()
        if parts[:1] != ["admin"]:
            return None
        user, err = self._require(token)
        if err:
            return err
        if not self.admin.is_admin(user):
            return 403, {"error": "admin access only"}
        rest = parts[1:]
        if rest == ["overview"] and method == "GET":
            return self.admin.overview(user)
        if rest == ["metrics"] and method == "GET":
            return 200, self.admin.metrics(_bounded_int(q("window_hours"),24,1,720))
        if rest == ["errors"] and method == "GET":
            return self.admin.list_errors(user, q=q("q"), date=q("date"),
                                          state=q("state"))
        if len(rest) == 2 and rest[0] == "errors" and method in ("PATCH", "POST"):
            return self.admin.update_error(user, rest[1], p)
        if rest == ["lookup"] and method == "GET":
            return self.admin.lookup(user, q("q"))
        if rest == ["orders"] and method == "GET":
            return self.admin.list_orders(user, q=q("q"), date=q("date"))
        if len(rest) == 3 and rest[0] == "orders" and rest[2] == "invoice" and method == "GET":
            return self.admin.invoice(user, rest[1])
        if rest == ["tickets"] and method == "GET":
            return self.admin.list_tickets(user, admin=True, status=q("status"))
        if len(rest) == 2 and rest[0] == "tickets":
            if method == "GET":
                return self.admin.ticket_detail(user, rest[1], admin=True)
            if method in ("POST", "PATCH"):
                return self.admin.update_ticket(user, rest[1], p, admin=True)
        if rest == ["analytics"] and method == "GET":
            return self.admin.analytics(user, _bounded_int(q("days"),30,1,365))
        if rest == ["refunds"] and method == "GET":
            return 200, {"refunds": self._all("SELECT * FROM refund_requests ORDER BY created_at DESC LIMIT 200")}
        if len(rest)==2 and rest[0]=="refunds" and method in ("POST","PATCH"):
            return self.decide_refund(user, rest[1], str(p.get("action") or ""), p.get("failure_reason",""), p.get("provider_ref",""))
        if rest == ["outbox"] and method == "GET":
            return self.admin_outbox(user)
        if len(rest)==3 and rest[0]=="outbox" and rest[2]=="retry" and method=="POST":
            return self.admin_outbox(user,"retry",rest[1], reconciled=p.get("reconciled") is True)
        if rest == ["feedback"] and method == "GET":
            self.admin._audit(user,"feedback.list")
            return 200, {"feedback": self._all("SELECT * FROM feedback ORDER BY created_at DESC LIMIT 200")}
        if rest == ["reconciliation"] and method == "GET":
            return self.admin.billing_reconciliation(user)
        if rest == ["retention-purge"] and method == "POST":
            return self.admin.retention_purge(user, _bounded_int(p.get("days"),90,1,3650))
        if rest == ["alerts"] and method == "GET":
            return self.admin.alerts(user)
        if rest == ["audit"] and method == "GET":
            return self.admin.audit_log(user)
        if rest == ["system"] and method == "GET":
            return self.admin.system_info(user)
        if rest == ["users"] and method == "GET":
            return self.admin.list_users(user, q=q("q"))
        if rest == ["users", "export"] and method == "GET":
            return self.admin.export_users_csv(user)
        if len(rest) == 3 and rest[0] == "users" and method == "POST":
            if rest[2] == "suspend":
                return self.admin.suspend_user(user, rest[1], True)
            if rest[2] == "restore":
                return self.admin.suspend_user(user, rest[1], False)
            if rest[2] == "revoke-sessions":
                return self.admin.revoke_sessions(user, rest[1])
        if len(rest) == 2 and rest[0] == "orders" and method in ("PATCH", "POST"):
            return self.admin.update_order(user, rest[1], p)
        if rest == ["announcements"]:
            if method == "GET":
                return self.admin.announcements()
            if method == "POST":
                return self.admin.announcements(user, p)
        if rest == ["flags"]:
            if method == "GET":
                return self.admin.feature_flags()
            if method in ("POST", "PUT"):
                return self.admin.feature_flags(user, p)
        if rest == ["logs"] and method == "GET":
            return self.admin.logs_download(user, fmt=q("format") or "json",
                                            date=q("date"))
        return 404, {"error": "not found"}

    # -- HTTP-ish router ---------------------------------------------------
    def handle(self, method, parts, payload, token="", headers=None,
               raw_body=b""):
        """parts after /v1/saas"""
        if self.database_engine == "postgres" and self._pg_tenant_role:
            with self.lock:
                # Global authentication, admin, webhook and the global
                # reservation conflict check require the service identity.
                # Workspace-specific reads/writes use the tenant role.
                if (len(parts) >= 3 and parts[0] == "workspaces"
                        and not (parts[2:] == ["bookings"] and method == "POST")):
                    with self.db.tenant_scope(self._pg_tenant_role, parts[1]):
                        return self._handle_request(method, parts, payload, token, headers, raw_body)
                return self._handle_request(method, parts, payload, token, headers, raw_body)
        return self._handle_request(method, parts, payload, token, headers, raw_body)

    def _handle_request(self, method, parts, payload, token="", headers=None, raw_body=b""):
        p = payload or {}
        if parts == ["auth", "otp"] and method == "POST":
            return self.request_otp(p.get("email"), (headers or {}).get("x-remote-addr",""))
        if parts == ["auth", "verify"] and method == "POST":
            status, out = self.verify_otp(p.get("email"), p.get("code"),
                                          p.get("display_name", ""))
            self.admin.record_signin(p.get("email"), status == 200,
                                     out.get("error", ""))
            return status, out
        if parts == ["auth", "logout"] and method == "POST":
            return self.logout(token)
        if parts == ["plans"] and method == "GET":
            return 200, {"plans": PLANS}
        if parts == ["workspaces"] and method == "GET":
            return self.list_workspaces(token)
        if parts == ["workspaces"] and method == "POST":
            return self.create_workspace(token, p.get("name"))
        if parts == ["invites", "accept"] and method == "POST":
            return self.accept_invite(token, p.get("invite_token"))
        if parts == ["feedback"] and method == "POST":
            return self.submit_feedback(token, p.get("rating"), p.get("message",""), p.get("workspace_id",""))
        if parts == ["privacy"] and method in ("GET", "PUT", "POST"):
            return self.privacy(token, p.get("settings")
                                if method != "GET" else None)
        if parts == ["export"] and method == "GET":
            return self.export_user(token)
        if parts == ["account"] and method == "DELETE":
            return self.delete_user(token)
        if len(parts) >= 2 and parts[0] == "billing" \
                and parts[1] == "webhook" and method == "POST":
            provider = parts[2] if len(parts) > 2 else "razorpay"
            sig = (headers or {}).get("x-razorpay-signature") or \
                (headers or {}).get("stripe-signature") or ""
            return self.billing_webhook(provider, raw_body, sig, p)
        routed = self._admin_support_routes(method, parts, p, token, headers)
        if routed is not None:
            return routed
        if len(parts) >= 2 and parts[0] == "workspaces":
            wid, rest = parts[1], parts[2:]
            if rest == ["members"] and method == "GET":
                return self.members(token, wid)
            if rest == ["invites"] and method == "POST":
                return self.invite(token, wid, p.get("email"),
                                   p.get("role", "member"))
            if rest == ["config"] and method in ("PUT", "POST"):
                return self.put_tenant_config(token, wid, p.get("config"))
            if rest == ["dispatch"] and method == "GET":
                return self.dispatch_config(token, wid)
            if rest == ["usage"] and method == "POST":
                return self.record_usage(token, wid, p.get("minutes"),
                                         p.get("kind", "meeting"),
                                         p.get("idempotency_key"))
            if rest == ["usage"] and method == "GET":
                user, err = self._require(token, wid)
                return err or (200, self.usage_summary(wid))
            if rest == ["refunds"] and method == "POST":
                return self.request_refund(token, wid, p.get("order_id"), p.get("amount_paise"), p.get("reason",""), p.get("idempotency_key"))
            if rest == ["refunds"] and method == "GET":
                user2, err2 = self._require(token, wid, "admin")
                return err2 or (200, {"refunds": self._all("SELECT * FROM refund_requests WHERE workspace_id=? ORDER BY created_at DESC",(wid,))})
            if rest == ["checkout"] and method == "POST":
                return self.checkout(token, wid, p.get("plan"),
                                     p.get("provider", "razorpay"),
                                     p.get("success_url", ""),
                                     p.get("cancel_url", ""))
            if rest == ["analytics"] and method == "GET":
                return self.admin_analytics(token, wid)
            if rest == ["bookings"] and method == "POST":
                return self.create_booking(token, wid, p.get("slot_start"), p.get("slot_end"), p.get("ttl_seconds",900), p.get("idempotency_key"))
            if rest == ["bookings"] and method == "GET":
                return self.list_bookings(token, wid)
            if len(rest)==3 and rest[0]=="bookings" and method=="POST":
                return self.booking_action(token, wid, rest[1], str(p.get("action") or ""), p.get("booking_token",""))
        return 404, {"error": "not found"}
