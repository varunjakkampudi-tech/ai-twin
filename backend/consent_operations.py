"""Owner-scoped consent lifecycle, revocation receipts and enforcement."""
from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import timedelta

try:
    from .store import LIVE_SESSION_STATUSES, _ID_RE, _iso, _parse_datetime, _utcnow
    from .security import Principal
except ImportError:  # direct module execution
    from store import LIVE_SESSION_STATUSES, _ID_RE, _iso, _parse_datetime, _utcnow
    from security import Principal

CONSENT_SCOPES = ("meeting", "notes")
REQUIRED_SESSION_SCOPES = frozenset(CONSENT_SCOPES)
CONSENT_REVOKED_EVENT_TYPE = "consent_revoked"
CONSENT_EXPIRED_EVENT_TYPE = "consent_expired"
CONSENT_REVOCATION_ACK_EVENT_TYPE = "consent_revocation_ack"


class ConsentOperations:
    """Consent operations composed into the backend application."""

    def _revocation_proof(self, owner: str, consent: dict) -> str:
        """HMAC proof over the revocation receipt (verifiable later
        via POST /v1/consents/{id}/revocation/verify; the key never
        leaves the backend)."""
        key = self.config.encryption_key or b""
        canonical = "|".join([
            owner, str(consent.get("id")), str(consent.get("subject")),
            str(consent.get("status")), str(consent.get("revoked_at")),
            str(consent.get("revocation_id") or "")])
        return hmac.new(
            hashlib.sha256(b"revocation-proof:" + key).digest(),
            canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    def _create_consent(self, principal: Principal, payload: dict):
        owner = principal.owner
        """Record a verified consent grant for a subject.

        Owner-authenticated (the route already required a bearer token):
        the authenticated owner is asserting this grant was verified with
        the subject. Revocation is a soft delete so the grant/revoke
        audit trail survives.
        """
        blocked = self._require_store()
        if blocked:
            return blocked
        # Studio integration sends either {subject} or {consent_subject};
        # accept both, reject if they disagree.
        subject = payload.get("subject")
        alias = payload.get("consent_subject")
        if subject is not None and alias is not None:
            if not isinstance(subject, str) or not isinstance(alias, str) \
                    or subject.strip() != alias.strip():
                return 400, {"error": "subject and consent_subject differ"}
        if subject is None:
            subject = alias
        if not isinstance(subject, str) or not subject.strip() \
                or len(subject.strip()) > 200:
            return 400, {"error": "subject is required (max 200 chars)"}
        # Omitted scopes default to the full meeting+notes grant the
        # studio flow records; provided scopes must be a valid subset.
        scopes = payload.get("scopes", list(CONSENT_SCOPES))
        if not isinstance(scopes, list) or not scopes \
                or any(not isinstance(s, str) or s not in CONSENT_SCOPES
                       for s in scopes):
            return 400, {"error": "scopes must be a non-empty subset of "
                                  f"{list(CONSENT_SCOPES)}"}
        scopes = list(dict.fromkeys(scopes))  # dedupe, keep order
        expires_at = payload.get("expires_at")
        if expires_at is not None:
            parsed = _parse_datetime(expires_at)
            if parsed is None or parsed > _utcnow()+timedelta(days=366):
                return 400, {"error": "expires_at must be an ISO-8601 datetime within 366 days"}
            expires_at = _iso(parsed)
        now = _iso(_utcnow())
        record = self.store.put(owner, "consents", {
            "subject": subject.strip(),
            "consent_subject": subject.strip(),
            "scopes": scopes,
            "status": "active",
            "verified": True,
            "granted_at": now,
            "expires_at": expires_at,
            "revoked_at": None,
            "version": 1,
        })
        self._audit(principal, "consent.created", "consents",
                    record["id"], {"scopes": ",".join(scopes)})
        # consent_id alias so studio code can pass it straight back to
        # POST /v1/sessions without renaming fields.
        return 201, {**record, "consent_id": record["id"]}

    def _revoke_consent(self, principal: Principal, consent_id: str,
                        payload: dict | None = None,
                        force_session_id: str | None = None):
        """Unified revocation (P0), one transaction.

        Revoking a grant terminates every linked live session
        (created/consented/active/paused) unless another active,
        unexpired grant still covers the subject with meeting+notes
        (a participant revoking their own session always terminates
        that session). Each terminated session gets a unique
        ``command_id`` in its ``consent_revoked`` event and
        ``revocation_ack_required`` set — independently of any
        pending takeover ack; only the agent credential can post the
        ``consent_revocation_ack`` carrying that exact command_id.
        Re-revoke is idempotent, emits no duplicate events, and
        returns the same verifiable receipt.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(owner, "consents", consent_id)
        if record is None:
            return 404, {"error": "not found"}
        affected = []
        if record.get("status") != "revoked":
            now = _iso(_utcnow())
            reason = str((payload or {}).get("reason") or "")[:200]
            record = self.store.put(owner, "consents", {
                **record, "status": "revoked", "revoked_at": now,
                "revocation_id": uuid.uuid4().hex,
                "revoked_by_role": principal.role,
                "revocation_reason": reason or None,
                "version": int(record.get("version") or 1) + 1})
            subject = record.get("subject")
            still_covered = self._active_consent(owner, subject) is not None
            for session in self.store.list(owner, "sessions"):
                linked = session.get("consent_id") == consent_id or (
                    not session.get("consent_id")
                    and session.get("consent_subject") == subject)
                current = session.get("status") or "created"
                if not linked or current not in LIVE_SESSION_STATUSES:
                    continue
                if still_covered and session["id"] != force_session_id:
                    continue
                command_id = uuid.uuid4().hex
                updated = self._sync_ack({
                    **session, "status": "terminated",
                    "termination_reason": "consent_revoked",
                    "consent_revoked_at": now,
                    "revocation_ack_required": True,
                    "pending_revocation_command_id": command_id,
                    "updated_at": now,
                    "version": int(session.get("version") or 1) + 1})
                self.store.put(owner, "sessions", updated)
                self.store.put(owner, "events", {
                    "session_id": session["id"],
                    "type": CONSENT_REVOKED_EVENT_TYPE,
                    "command_id": command_id,
                    "payload": {
                        "consent_id": consent_id,
                        "consent_subject": subject,
                        "previous_status": current,
                        "action": "terminated",
                        "command_id": command_id,
                        "requires_agent_ack": True,
                        "ack_event_type":
                            CONSENT_REVOCATION_ACK_EVENT_TYPE,
                    }})
                affected.append({"session_id": session["id"],
                                 "previous_status": current,
                                 "status": "terminated",
                                 "command_id": command_id})
            self._audit(principal, "consent.revoked", "consents",
                        consent_id,
                        {"sessions_terminated": len(affected),
                         "still_covered": still_covered})
        receipt = self._revocation_receipt_body(owner, record)
        return 200, {"revoked": True, "id": record["id"],
                     "consent_id": record["id"],
                     "subject": record.get("subject"),
                     "consent_subject": record.get("subject"),
                     "status": "revoked",
                     "revoked_at": record.get("revoked_at"),
                     "affected_sessions": affected,
                     "agent_ack_required": bool(affected),
                     "revocation_ack_required": bool(affected),
                     "receipt": receipt, **receipt}

    def _revocation_receipt_body(self, owner: str, record: dict) -> dict:
        return {
            "revocation_id": record.get("revocation_id"),
            "consent_id": record.get("id"),
            "subject": record.get("subject"),
            "status": record.get("status"),
            "revoked_at": record.get("revoked_at"),
            "revoked_by_role": record.get("revoked_by_role"),
            "proof": (self._revocation_proof(owner, record)
                      if record.get("status") == "revoked" else None),
        }

    def _revocation_receipt(self, principal: Principal, consent_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(principal.owner, "consents", consent_id)
        if record is None:
            return 404, {"error": "not found"}
        body = self._revocation_receipt_body(principal.owner, record)
        return 200, {**body, "revoked": record.get("status") == "revoked",
                     "receipt": body}

    def _verify_revocation(self, principal: Principal, consent_id: str,
                           payload: dict):
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(principal.owner, "consents", consent_id)
        if record is None:
            return 404, {"error": "not found"}
        receipt = payload.get("receipt") \
            if isinstance(payload.get("receipt"), dict) else payload
        expected = self._revocation_receipt_body(principal.owner, record)
        valid = record.get("status") == "revoked" and all(
            hmac.compare_digest(str(receipt.get(field) or ""),
                                str(expected.get(field) or ""))
            for field in ("revocation_id", "consent_id", "subject",
                          "status", "revoked_at", "proof"))
        return 200, {"valid": bool(valid), "revoked": bool(valid),
                     "consent_id": consent_id}

    def _consent_is_active(self, record, required=REQUIRED_SESSION_SCOPES):
        """Active, unexpired, and covering every required scope."""
        if not record or record.get("status") != "active":
            return False
        if not required.issubset(set(record.get("scopes") or [])):
            return False
        expires_at = record.get("expires_at")
        if expires_at is not None:
            parsed = _parse_datetime(expires_at)
            if parsed is None or parsed <= _utcnow():
                return False
        return True

    def _active_consent(self, owner: str, subject,
                        required=REQUIRED_SESSION_SCOPES):
        """The owner's active, unexpired consent for subject covering
        every required scope in a single grant, else None."""
        if not isinstance(subject, str) or not subject.strip():
            return None
        for record in self.store.iter_newest_first(owner, "consents"):
            if record.get("subject") == subject.strip() \
                    and self._consent_is_active(record, required):
                return record
        return None

    def _active_consent_by_id(self, owner: str, consent_id, subject=None):
        """Validate an explicit consent_id for session creation.

        The grant must belong to this owner, be active/unexpired and
        cover meeting+notes; when a subject is also named it must match
        the grant's subject. Any failure is None (-> 403, no oracle
        distinguishing missing from another owner's grant).
        """
        if not isinstance(consent_id, str) \
                or not _ID_RE.match(consent_id.strip()):
            return None
        record = self.store.get(owner, "consents", consent_id.strip())
        if not self._consent_is_active(record):
            return None
        if subject is not None:
            if not isinstance(subject, str) \
                    or record.get("subject") != subject.strip():
                return None
        return record

    def _session_consent_state(self, owner: str, session: dict):
        """Authoritative consent state for one session.

        Returns ``(state, consent_record_or_None)`` where state is
        active|expired|revoked|insufficient_scope|missing. The
        session's bound consent_id is authoritative; a different
        grant for the same subject only counts when it is active
        (mirroring revocation's still-covered rule), never to revive
        an expired bound grant silently — expiry of the bound grant
        with no other active grant is ``expired``.
        """
        consent_id = session.get("consent_id")
        record = self.store.get(owner, "consents", consent_id) \
            if isinstance(consent_id, str) else None
        if record is not None and self._consent_is_active(record):
            return "active", record
        covering = self._active_consent(
            owner, session.get("consent_subject"))
        if covering is not None:
            return "active", covering
        if record is None:
            return "missing", None
        if record.get("status") == "revoked":
            return "revoked", record
        if not REQUIRED_SESSION_SCOPES.issubset(
                set(record.get("scopes") or [])):
            return "insufficient_scope", record
        if record.get("expires_at") is not None and self._expired(
                record.get("expires_at")):
            return "expired", record
        return "missing", record

    def _enforce_session_consent(self, principal: Principal,
                                 session: dict):
        """Terminate a live session whose consent is no longer active.

        Emits consent_expired/consent_revoked with a unique command_id
        and sets revocation_ack_required (takeover ack untouched).
        Returns (state, session, command_id_or_None); a no-op for
        active consent or already-terminal sessions.
        """
        owner = principal.owner
        state, record = self._session_consent_state(owner, session)
        current = session.get("status") or "created"
        if state == "active" or current not in LIVE_SESSION_STATUSES:
            return state, session, None
        now = _iso(_utcnow())
        command_id = uuid.uuid4().hex
        event_type = CONSENT_EXPIRED_EVENT_TYPE if state == "expired" \
            else CONSENT_REVOKED_EVENT_TYPE
        updated = self._sync_ack({
            **session, "status": "terminated",
            "termination_reason": f"consent_{state}",
            "consent_revoked_at": now,
            "revocation_ack_required": True,
            "pending_revocation_command_id": command_id,
            "updated_at": now,
            "version": int(session.get("version") or 1) + 1})
        saved = self.store.put(owner, "sessions", updated)
        self.store.put(owner, "events", {
            "session_id": session["id"], "type": event_type,
            "command_id": command_id,
            "payload": {
                "consent_id": (record or {}).get("id")
                or session.get("consent_id"),
                "consent_subject": session.get("consent_subject"),
                "previous_status": current, "action": "terminated",
                "consent_state": state, "command_id": command_id,
                "requires_agent_ack": True,
                "ack_event_type": CONSENT_REVOCATION_ACK_EVENT_TYPE,
            }})
        self._audit(principal, f"consent.{state}_enforced", "sessions",
                    session["id"], {"from": current})
        return state, saved, command_id

    def _consent_status_body(self, principal: Principal,
                             session: dict, state=None, record=None,
                             command_id=None) -> dict:
        if state is None:
            state, record = self._session_consent_state(
                principal.owner, session)
        return {
            "session_id": session["id"],
            "session_status": session.get("status"),
            "consent_id": (record or {}).get("id")
            or session.get("consent_id"),
            "consent_subject": session.get("consent_subject"),
            "consent_status": state,
            "active": state == "active",
            "expired": state == "expired",
            "revoked": state == "revoked",
            "scopes": (record or {}).get("scopes"),
            "expires_at": (record or {}).get("expires_at"),
            "checked_at": _iso(_utcnow()),
            "command_id": command_id,
            **self._ack_fields(dict(session)),
        }

    def _consent_status(self, principal: Principal, session_id: str):
        """GET consent-status: authoritative, read-only."""
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(principal.owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        return 200, self._consent_status_body(principal, session)

    def _consent_check(self, principal: Principal, session_id: str):
        """POST consent-check: authoritative check + enforcement.

        Expired/revoked/missing consent terminates a live session and
        emits the ack-bound command event; active consent is a no-op.
        """
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(principal.owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        state, session, command_id = self._enforce_session_consent(
            principal, session)
        _, record = self._session_consent_state(principal.owner, session)
        body = self._consent_status_body(
            principal, session, state=state, record=record,
            command_id=command_id)
        body["enforced"] = command_id is not None
        return 200, body

    def _participant_consent(self, principal: Principal,
                             session_id: str, payload: dict):
        """POST participant-consent: the participant grants consent.

        Authenticated either by the session-bound participant
        credential (verifiable: hash-checked against the session) or
        by an operator+ recording a verified grant. Creates a real
        consent grant bound to this session and makes it the
        session's authoritative consent. ``action: revoke`` delegates
        to the revoke handler.
        """
        if str(payload.get("action") or "grant").lower() == "revoke":
            return self._participant_consent_revoke(
                principal, session_id, payload)
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        if (session.get("status") or "created") in (
                "completed", "terminated"):
            return 409, {"error": "session is "
                                  f"{session.get('status')}"}
        subject = payload.get("subject") \
            or payload.get("consent_subject") \
            or session.get("consent_subject")
        if not isinstance(subject, str) or not subject.strip() \
                or len(subject.strip()) > 200:
            return 400, {"error": "subject is required (max 200 chars)"}
        if principal.is_participant \
                and subject.strip() != session.get("consent_subject"):
            return 403, {"error": "participant credential is bound to "
                                  "the session consent subject"}
        scopes = payload.get("scopes", list(CONSENT_SCOPES))
        if not isinstance(scopes, list) or not scopes or any(
                not isinstance(s, str) or s not in CONSENT_SCOPES
                for s in scopes):
            return 400, {"error": "scopes must be a non-empty subset of "
                                  f"{list(CONSENT_SCOPES)}"}
        scopes = list(dict.fromkeys(scopes))
        if not REQUIRED_SESSION_SCOPES.issubset(set(scopes)):
            return 400, {"error": "participant consent must cover meeting and notes scopes"}
        expires_at = payload.get("expires_at")
        if expires_at is not None:
            parsed = _parse_datetime(expires_at)
            if parsed is None or parsed <= _utcnow() or parsed > _utcnow()+timedelta(days=366):
                return 400, {"error": "expires_at must be a future "
                                      "ISO-8601 datetime within 366 days"}
            expires_at = _iso(parsed)
        now = _iso(_utcnow())
        method = "participant_credential" if principal.is_participant \
            else "operator_recorded"
        consent = self.store.put(owner, "consents", {
            "subject": subject.strip(),
            "consent_subject": subject.strip(),
            "scopes": scopes, "status": "active", "verified": True,
            "granted_at": now, "expires_at": expires_at,
            "revoked_at": None, "version": 1,
            "source": "participant", "session_id": session_id,
            "verification_method": method,
        })
        self.store.put(owner, "participant_consents", {
            "session_id": session_id, "consent_id": consent["id"],
            "subject": subject.strip(), "scopes": scopes,
            "status": "active", "granted_at": now,
            "expires_at": expires_at, "verification_method": method,
        })
        session = self.store.put(owner, "sessions", {
            **session, "consent_id": consent["id"],
            "consent_subject": subject.strip(),
            "participant_consent_status": "granted",
            "participant_consent_at": now,
            "updated_at": now,
            "version": int(session.get("version") or 1) + 1})
        self._audit(principal, "participant_consent.granted",
                    "consents", consent["id"],
                    {"method": method, "scopes": ",".join(scopes)})
        return 201, {
            "consent_id": consent["id"], "id": consent["id"],
            "session_id": session_id, "subject": subject.strip(),
            "consent_subject": subject.strip(), "scopes": scopes,
            "status": "active", "granted_at": now,
            "expires_at": expires_at, "verification_method": method,
            "session_status": session.get("status"),
        }

    def _participant_consent_revoke(self, principal: Principal,
                                    session_id: str, payload: dict):
        """POST participant-consent/revoke: verifiable revocation.

        The participant credential (or operator+) revokes the
        session's bound consent; the session terminates even if
        another grant covers the subject, and the response carries
        the HMAC-verifiable receipt.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        consent_id = payload.get("consent_id") \
            or session.get("consent_id")
        if not isinstance(consent_id, str) \
                or not _ID_RE.match(consent_id):
            return 404, {"error": "consent not found"}
        consent = self.store.get(owner, "consents", consent_id)
        if consent is None or (
                consent.get("session_id") not in (None, session_id)
                and session.get("consent_id") != consent_id):
            return 404, {"error": "consent not found"}
        status, body = self._revoke_consent(
            principal, consent_id, payload,
            force_session_id=session_id)
        if status == 200:
            session = self.store.get(owner, "sessions", session_id)
            if session is not None:
                self.store.put(owner, "sessions", {
                    **session,
                    "participant_consent_status": "revoked",
                    "updated_at": _iso(_utcnow()),
                    "version": int(session.get("version") or 1) + 1})
            body = {**body, "session_id": session_id,
                    "verification_method":
                        "participant_credential"
                        if principal.is_participant
                        else "operator_recorded"}
        return status, body

