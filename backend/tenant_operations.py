"""Tenant configuration, issued credentials and cost ledger operations."""
from __future__ import annotations

import hashlib
import secrets as _secrets
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

try:
    from .config import MAX_TOKEN_TTL_SECONDS
    from .security import AGENT_ROLE, AGENT_SCOPES, OPERATOR_SCOPES, Principal
    from .store import _iso, _utcnow
except ImportError:  # direct module execution
    from config import MAX_TOKEN_TTL_SECONDS
    from security import AGENT_ROLE, AGENT_SCOPES, OPERATOR_SCOPES, Principal
    from store import _iso, _utcnow

DISCLOSURE_TEXT = (
    "You are speaking with an AI representative, not a human. "
    "The session may be noted for follow-up."
)
MIN_ISSUED_TOKEN_TTL_SECONDS = 60
MAX_ISSUED_TOKEN_TTL_SECONDS = 24 * 3600
DEFAULT_ISSUED_TOKEN_TTL_SECONDS = 3600


class TenantOperations:
    """Credential/configuration/accounting operations composed into the app."""

    def _issue_token(self, principal: Principal, role: str,
                     payload: dict):
        """Issue a scoped, expiring operator/agent token (admin+).

        Plaintext is returned once; only its SHA-256 is stored, with
        tenant, optional session binding, scopes, expiry and
        revocation state checked on every request. Agent tokens must
        name a session (session/tenant-scoped by construction).
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        ttl = payload.get("ttl_seconds",
                          DEFAULT_ISSUED_TOKEN_TTL_SECONDS)
        if isinstance(ttl, bool) or not isinstance(ttl, int) \
                or not MIN_ISSUED_TOKEN_TTL_SECONDS <= ttl \
                <= MAX_ISSUED_TOKEN_TTL_SECONDS:
            return 400, {"error": "ttl_seconds must be an integer "
                                  f"{MIN_ISSUED_TOKEN_TTL_SECONDS}.."
                                  f"{MAX_ISSUED_TOKEN_TTL_SECONDS}"}
        session_id = payload.get("session_id")
        if role == AGENT_ROLE and not session_id:
            return 400, {"error": "agent tokens must be scoped to a "
                                  "session_id"}
        if session_id is not None:
            if not isinstance(session_id, str) \
                    or self.store.get(owner, "sessions",
                                      session_id) is None:
                return 404, {"error": "session not found"}
        allowed = OPERATOR_SCOPES if role == "operator" else AGENT_SCOPES
        scopes = payload.get("scopes")
        if scopes is None:
            scopes = (["control", "sessions:read", "events:write",
                       "consent:read"] if role == "operator"
                      else list(AGENT_SCOPES))
        if not isinstance(scopes, list) or not scopes or any(
                s not in allowed for s in scopes):
            return 400, {"error": f"scopes must be a non-empty subset "
                                  f"of {list(allowed)}"}
        scopes = list(dict.fromkeys(scopes))
        label = payload.get("label") or ""
        if not isinstance(label, str) or len(label) > 100:
            return 400, {"error": "label must be a string (max 100)"}
        active=[r for r in self.store.list(owner,"issued_tokens") if r.get("role")==role and not r.get("revoked_at") and not self._expired(r.get("expires_at"))]
        if len(active)>=20:
            return 429, {"error": "active token quota reached; revoke unused tokens"}
        token_id = uuid.uuid4().hex
        secret = _secrets.token_urlsafe(32)
        prefix = "opt" if role == "operator" else "agt"
        expires_at = _iso(_utcnow() + timedelta(seconds=ttl))
        record = self.store.put(owner, "issued_tokens", {
            "id": token_id, "tenant": owner, "role": role,
            "session_id": session_id, "scopes": scopes,
            "label": label, "expires_at": expires_at,
            "revoked_at": None,
            "token_hash": hashlib.sha256(
                secret.encode("utf-8")).hexdigest(),
            "issued_by_role": principal.role,
        })
        self._audit(principal, f"{role}_token.issued", "issued_tokens",
                    token_id, {"scopes": ",".join(scopes),
                               "ttl_seconds": ttl})
        return 201, {
            "token": f"{prefix}_{owner}.{token_id}.{secret}",
            "token_id": token_id, "id": token_id, "role": role,
            "tenant": owner, "session_id": session_id,
            "scopes": scopes, "label": label,
            "expires_at": expires_at, "expires_in_seconds": ttl,
            "created_at": record["created_at"],
        }

    @staticmethod
    def _public_token(record: dict) -> dict:
        return {k: record.get(k) for k in (
            "id", "tenant", "role", "session_id", "scopes", "label",
            "expires_at", "revoked_at", "created_at", "issued_by_role")}

    def _list_tokens(self, principal: Principal, role: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        tokens = [self._public_token(r) for r in self.store.list(
            principal.owner, "issued_tokens") if r.get("role") == role]
        key = "operator_tokens" if role == "operator" else "agent_tokens"
        return 200, {key: tokens, "tokens": tokens}

    def _revoke_token(self, principal: Principal, role: str,
                      token_id: str):
        """Revoke an issued token; effective on the next request."""
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(owner, "issued_tokens", token_id)
        if record is None or record.get("role") != role:
            return 404, {"error": "token not found"}
        if not record.get("revoked_at"):
            record = self.store.put(owner, "issued_tokens", {
                **record, "revoked_at": _iso(_utcnow())})
            self._audit(principal, f"{role}_token.revoked",
                        "issued_tokens", token_id)
        return 200, {"revoked": True, **self._public_token(record),
                     "token_id": token_id}

    def _tenant_config_record(self, owner: str) -> dict:
        config_id = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:32]
        record = self.store.get(owner, "tenant_config", config_id)
        defaults = {
            "id": config_id, "tenant": owner, "tenant_id": owner,
            "display_name": "", "disclosure_text": DISCLOSURE_TEXT,
            "retention_days": self.config.retention_days,
            "token_ttl_seconds": self.config.token_ttl_seconds,
            "currency": "INR", "monthly_budget_inr": None,
            "version": 0,
        }
        return {**defaults, **(record or {})}

    def _get_tenant_config(self, principal: Principal):
        blocked = self._require_store()
        if blocked:
            return blocked
        return 200, {"config": self._tenant_config_record(principal.owner),
                     **self._tenant_config_record(principal.owner)}

    def _put_tenant_config(self, principal: Principal, payload: dict):
        """Per-tenant config (admin+), whitelist-validated."""
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        current = self._tenant_config_record(owner)
        updates = {}
        if "display_name" in payload:
            value = payload["display_name"]
            if not isinstance(value, str) or len(value) > 100:
                return 400, {"error": "display_name max 100 chars"}
            updates["display_name"] = value
        if "disclosure_text" in payload:
            value = payload["disclosure_text"]
            if not isinstance(value, str) or not value.strip() \
                    or len(value) > 500:
                return 400, {"error": "disclosure_text required "
                                      "(max 500 chars)"}
            updates["disclosure_text"] = value
        for field_name, low, high in (
                ("retention_days", 1, 365),
                ("token_ttl_seconds", 60, MAX_TOKEN_TTL_SECONDS)):
            if field_name in payload:
                value = payload[field_name]
                if isinstance(value, bool) \
                        or not isinstance(value, int) \
                        or not low <= value <= high:
                    return 400, {"error": f"{field_name} must be an "
                                          f"integer {low}..{high}"}
                updates[field_name] = value
        if "monthly_budget_inr" in payload:
            value = payload["monthly_budget_inr"]
            if value is not None and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or value < 0 or value != value
                    or value in (float("inf"), float("-inf"))):
                return 400, {"error": "monthly_budget_inr must be a "
                                      "non-negative number or null"}
            updates["monthly_budget_inr"] = value
        if "currency" in payload:
            if payload["currency"] != "INR":
                return 400, {"error": "currency must be INR"}
            updates["currency"] = "INR"
        unknown = set(payload) - {
            "display_name", "disclosure_text", "retention_days",
            "token_ttl_seconds", "monthly_budget_inr", "currency"}
        if unknown:
            return 400, {"error": f"unknown config fields: "
                                  f"{sorted(unknown)}"}
        record = self.store.put(owner, "tenant_config", {
            **current, **updates, "tenant": owner, "tenant_id": owner,
            "updated_at": _iso(_utcnow()),
            "version": int(current.get("version") or 0) + 1})
        self._audit(principal, "tenant_config.updated",
                    "tenant_config", record["id"],
                    {"fields": ",".join(sorted(updates))})
        return 200, {"config": record, **record}

    def _create_cost_entry(self, principal: Principal, payload: dict):
        """Append-only per-tenant cost ledger entry (operator+).

        Amounts are stored as integer paise to avoid float drift.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        if "amount_paise" in payload:
            paise = payload["amount_paise"]
            if isinstance(paise, bool) or not isinstance(paise, int) \
                    or paise < 0:
                return 400, {"error": "amount_paise must be a "
                                      "non-negative integer"}
        elif "amount_inr" in payload or "amount" in payload:
            amount = payload.get("amount_inr", payload.get("amount"))
            if isinstance(amount, bool) \
                    or not isinstance(amount, (int, float)) \
                    or amount < 0 or amount != amount \
                    or amount in (float("inf"), float("-inf")):
                return 400, {"error": "amount_inr must be a "
                                      "non-negative number"}
            paise = int((Decimal(str(amount)) * 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            return 400, {"error": "amount_inr or amount_paise is "
                                  "required"}
        category = payload.get("category") or "other"
        if not isinstance(category, str) or not category.strip() \
                or len(category) > 64:
            return 400, {"error": "category max 64 chars"}
        description = payload.get("description") or ""
        if not isinstance(description, str) or len(description) > 500:
            return 400, {"error": "description max 500 chars"}
        session_id = payload.get("session_id")
        if session_id is not None and (
                not isinstance(session_id, str)
                or self.store.get(owner, "sessions", session_id) is None):
            return 404, {"error": "session not found"}
        quantity = payload.get("quantity")
        if quantity is not None and (
                isinstance(quantity, bool)
                or not isinstance(quantity, (int, float))
                or quantity < 0):
            return 400, {"error": "quantity must be non-negative"}
        idempotency_key = payload.get("idempotency_key")
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) \
                    or len(idempotency_key) > 200:
                return 400, {"error": "idempotency_key max 200 chars"}
            for existing in self.store.list(owner, "cost_ledger"):
                if existing.get("idempotency_key") == idempotency_key:
                    return 200, {**existing, "deduplicated": True}
        record = self.store.put(owner, "cost_ledger", {
            "tenant": owner, "category": category.strip(),
            "description": description, "session_id": session_id,
            "amount_paise": paise, "amount_inr": paise / 100,
            "currency": "INR", "quantity": quantity,
            "unit": str(payload.get("unit") or "")[:32] or None,
            "idempotency_key": idempotency_key,
            "recorded_by_role": principal.role,
        })
        self._audit(principal, "cost_ledger.created", "cost_ledger",
                    record["id"], {"amount_paise": paise,
                                   "category": category.strip()})
        return 201, record

    def _list_cost_ledger(self, principal: Principal):
        blocked = self._require_store()
        if blocked:
            return blocked
        entries = self.store.list(principal.owner, "cost_ledger")
        return 200, {"entries": entries, "cost_ledger": entries,
                     "total_paise": sum(e.get("amount_paise") or 0
                                        for e in entries)}

    def _cost_ledger_summary(self, principal: Principal):
        blocked = self._require_store()
        if blocked:
            return blocked
        entries = self.store.list(principal.owner, "cost_ledger")
        by_category: dict = {}
        for entry in entries:
            bucket = by_category.setdefault(
                entry.get("category") or "other",
                {"entries": 0, "total_paise": 0})
            bucket["entries"] += 1
            bucket["total_paise"] += entry.get("amount_paise") or 0
        for bucket in by_category.values():
            bucket["total_inr"] = bucket["total_paise"] / 100
        total_paise = sum(e.get("amount_paise") or 0 for e in entries)
        budget = self._tenant_config_record(
            principal.owner).get("monthly_budget_inr")
        return 200, {
            "tenant": principal.owner, "entries": len(entries),
            "total_paise": total_paise, "total_inr": total_paise / 100,
            "currency": "INR", "by_category": by_category,
            "monthly_budget_inr": budget,
            "remaining_budget_inr": (
                None if budget is None
                else round(budget - total_paise / 100, 2)),
        }

