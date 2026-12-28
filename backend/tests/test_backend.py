"""Backend bridge tests: no network, no real keys, fake LiveKit minter.

unittest-style so they run with the agent venv python alone (no pytest in
that venv); pytest also collects them. From repo root:
    agent/.venv/bin/python -m unittest backend.tests.test_backend -v
    agent/.venv/bin/python backend/tests/test_backend.py
"""
import base64
import http.client
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import (  # noqa: E402
    BackendApp, BackendConfig, ConfigError, EncryptedStore,
    livekit_token_minter, load_encryption_key, make_handler,
)

TOKEN_A = "test-token-owner-a-0123456789"
TOKEN_B = "test-token-owner-b-0123456789"
# Separate agent service credential (audit 2026-12-28): the only
# credential that may confirm disclosure playback.
AGENT_TOKEN = "test-agent-token-a-0123456789"
AGENT_TOKEN_B = "test-agent-token-b-0123456789"
KEY = bytes(range(32))


class FakeMinter:
    def __init__(self):
        self.calls = []

    def __call__(self, *, room, identity, name, metadata, ttl_seconds):
        self.calls.append({"room": room, "identity": identity, "name": name,
                           "metadata": metadata, "ttl_seconds": ttl_seconds})
        return f"fake-jwt-for-{identity}"


def make_app(tmp_path, minter=None, **overrides):
    config = BackendConfig(
        tokens={TOKEN_A: "owner-a", TOKEN_B: "owner-b"},
        agent_tokens={AGENT_TOKEN: "owner-a", AGENT_TOKEN_B: "owner-b"},
        encryption_key=KEY,
        data_dir=tmp_path / "data",
        livekit_url="wss://example.livekit.cloud",
        **overrides,
    )
    return BackendApp(config, token_minter=minter if minter is not None
                      else FakeMinter())


def call(app, method, path, token=TOKEN_A, payload=None, raw=None):
    headers = {"authorization": f"Bearer {token}"} if token else {}
    body = raw if raw is not None else (
        json.dumps(payload).encode() if payload is not None else b"")
    return app.handle(method, path, headers, body)


CONSENT_SUBJECT = "subject-1"


def grant_consent(app, subject=CONSENT_SUBJECT, token=TOKEN_A, **extra):
    status, consent = call(
        app, "POST", "/v1/consents", token=token,
        payload={"subject": subject, "scopes": ["meeting", "notes"],
                 **extra})
    assert status == 201, consent
    return consent


def create_session(app, token=TOKEN_A, subject=CONSENT_SUBJECT, **payload):
    grant_consent(app, subject=subject, token=token)
    return call(app, "POST", "/v1/sessions", token=token,
                payload={"consent_subject": subject, **payload})


# -- config / fail-closed ---------------------------------------------------

def check_health_reports_configuration_without_auth(tmp_path):
    status, body = call(make_app(tmp_path), "GET", "/health", token=None)
    assert status == 200
    assert body["auth_configured"] and body["storage_configured"]
    assert body["livekit_configured"]


def check_no_tokens_configured_fails_closed(tmp_path):
    app = BackendApp(BackendConfig(tokens={}, encryption_key=KEY,
                                   data_dir=tmp_path))
    status, _ = call(app, "GET", "/v1/notes", token=TOKEN_A)
    assert status == 503
    status, body = call(app, "GET", "/health", token=None)
    assert status == 200 and body["auth_configured"] is False


def check_missing_and_wrong_token_rejected(tmp_path):
    app = make_app(tmp_path)
    assert call(app, "GET", "/v1/notes", token=None)[0] == 401
    assert call(app, "GET", "/v1/notes", token="wrong-token-0123456789")[0] == 401
    status, _ = app.handle("GET", "/v1/notes",
                           {"authorization": TOKEN_A}, b"")  # no Bearer prefix
    assert status == 401


def check_no_encryption_key_refuses_storage(tmp_path):
    app = BackendApp(BackendConfig(tokens={TOKEN_A: "owner-a"},
                                   encryption_key=None, data_dir=tmp_path),
                     token_minter=FakeMinter())
    assert call(app, "POST", "/v1/notes",
                payload={"title": "t", "body": "b"})[0] == 503
    assert call(app, "POST", "/v1/sessions", payload={})[0] == 503
    assert not list(tmp_path.rglob("*.enc"))  # nothing written, no plaintext


def check_no_livekit_configured_session_503(tmp_path):
    app = BackendApp(BackendConfig(tokens={TOKEN_A: "owner-a"},
                                   encryption_key=KEY, data_dir=tmp_path))
    assert call(app, "POST", "/v1/sessions", payload={})[0] == 503


def check_env_config_parsing_and_validation():
    key_b64 = base64.b64encode(KEY).decode()
    cfg = BackendConfig.from_env({
        "BACKEND_TOKENS_JSON": json.dumps({TOKEN_A: "owner-a"}),
        "BACKEND_ENCRYPTION_KEY": key_b64,
        "BACKEND_TOKEN_TTL_SECONDS": "99999",
    })
    assert cfg.tokens == {TOKEN_A: "owner-a"}
    assert cfg.encryption_key == KEY
    assert cfg.token_ttl_seconds == 3600  # capped
    single = BackendConfig.from_env({"BACKEND_API_TOKEN": TOKEN_B,
                                     "BACKEND_OWNER_ID": "solo"})
    assert single.tokens == {TOKEN_B: "solo"}
    for bad in ({"BACKEND_TOKENS_JSON": "not json"},
                {"BACKEND_TOKENS_JSON": json.dumps({"short": "owner-a"})},
                {"BACKEND_TOKENS_JSON": json.dumps({TOKEN_A: "../escape"})},
                {"BACKEND_API_TOKEN": "short"},
                {"BACKEND_ENCRYPTION_KEY": "!!!not-base64!!!"},
                {"BACKEND_RETENTION_DAYS": "0"}):
        try:
            BackendConfig.from_env(bad)
        except ConfigError:
            continue
        raise AssertionError(f"expected ConfigError for {bad}")


def check_load_encryption_key_rejects_wrong_length():
    try:
        load_encryption_key(base64.b64encode(b"too short").decode())
    except ConfigError:
        return
    raise AssertionError("expected ConfigError")


# -- sessions / LiveKit minting ----------------------------------------------

def check_create_session_mints_scoped_token_with_disclosure(tmp_path):
    minter = FakeMinter()
    app = make_app(tmp_path, minter=minter)
    status, body = create_session(app, display_name="Guest One",
                                  purpose="intro call")
    assert status == 201
    assert body["participant_token"].startswith("fake-jwt-for-participant-")
    assert body["room"].startswith("ai-twin-")
    assert body["expires_in_seconds"] == 600
    assert "AI representative" in body["disclosure"]
    (mint_call,) = minter.calls
    assert mint_call["room"] == body["room"]
    assert mint_call["identity"] == body["identity"]
    assert mint_call["ttl_seconds"] == 600
    assert mint_call["metadata"]["ai_disclosure"] is True
    assert mint_call["metadata"]["session_id"] == body["session_id"]
    assert mint_call["metadata"]["consent_subject"] == CONSENT_SUBJECT
    assert mint_call["metadata"]["room"] == body["room"]
    assert mint_call["metadata"]["identity"] == body["identity"]
    assert body["status"] == "created"
    assert body["disclosure_given"] is False  # until playback confirmed
    # Session is persisted (encrypted) and listed for the owner.
    status, listing = call(app, "GET", "/v1/sessions")
    assert status == 200 and len(listing["sessions"]) == 1
    assert listing["sessions"][0]["purpose"] == "intro call"
    assert listing["sessions"][0]["disclosure_given"] is False
    assert listing["sessions"][0]["consent_subject"] == CONSENT_SUBJECT


def check_session_events_ingest_and_list(tmp_path):
    app = make_app(tmp_path)
    _, session = create_session(app)
    sid = session["session_id"]
    status, event = call(app, "POST", f"/v1/sessions/{sid}/events",
                         payload={"type": "disclosure.given",
                                  "payload": {"channel": "voice"}})
    assert status == 201 and event["type"] == "disclosure.given"
    status, listing = call(app, "GET", f"/v1/sessions/{sid}/events")
    assert status == 200
    assert [e["type"] for e in listing["events"]] == ["disclosure.given"]
    assert listing["events"][0]["payload"] == {"channel": "voice"}


def check_event_validation(tmp_path):
    app = make_app(tmp_path)
    _, session = create_session(app)
    sid = session["session_id"]
    assert call(app, "POST", f"/v1/sessions/{sid}/events",
                payload={"type": "Bad Type!"})[0] == 400
    assert call(app, "POST", f"/v1/sessions/{sid}/events",
                payload={"type": "ok", "payload": [1, 2]})[0] == 400
    assert call(app, "POST", "/v1/sessions/" + "0" * 32 + "/events",
                payload={"type": "ok"})[0] == 404


# -- notes / knowledge encryption --------------------------------------------

def check_notes_and_knowledge_roundtrip_encrypted_at_rest(tmp_path):
    app = make_app(tmp_path)
    secret_body = "client asked about pricing follow-up SECRET-MARKER"
    status, note = call(app, "POST", "/v1/notes",
                        payload={"title": "Call notes", "body": secret_body})
    assert status == 201
    status, fetched = call(app, "GET", f"/v1/notes/{note['id']}")
    assert status == 200 and fetched["body"] == secret_body
    status, kb = call(app, "POST", "/v1/knowledge",
                      payload={"title": "Hours", "body": "Mon-Fri 9-6"})
    assert status == 201
    assert call(app, "GET", "/v1/knowledge")[1]["knowledge"][0]["title"] == "Hours"
    # Nothing on disk contains the plaintext body or title.
    for path in (tmp_path / "data").rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert b"SECRET-MARKER" not in content
            assert b"Call notes" not in content
            assert oct(path.stat().st_mode)[-3:] == "600"


def check_note_validation_and_delete(tmp_path):
    app = make_app(tmp_path)
    assert call(app, "POST", "/v1/notes", payload={"title": "", "body": "x"})[0] == 400
    assert call(app, "POST", "/v1/notes", payload={"title": "t"})[0] == 400
    _, note = call(app, "POST", "/v1/notes", payload={"title": "t", "body": "b"})
    assert call(app, "DELETE", f"/v1/notes/{note['id']}")[0] == 200
    assert call(app, "GET", f"/v1/notes/{note['id']}")[0] == 404
    assert call(app, "DELETE", f"/v1/notes/{note['id']}")[0] == 404


def check_tampered_or_transplanted_record_is_absent(tmp_path):
    store = EncryptedStore(tmp_path / "data", KEY)
    record = store.put("owner-a", "notes", {"title": "t", "body": "b"})
    path = next((tmp_path / "data").rglob("*.json.enc"))
    envelope = json.loads(path.read_text())
    raw = bytearray(base64.b64decode(envelope["ciphertext"]))
    raw[0] ^= 0xFF
    envelope["ciphertext"] = base64.b64encode(bytes(raw)).decode()
    path.write_text(json.dumps(envelope))
    assert store.get("owner-a", "notes", record["id"]) is None
    # Wrong key also yields absence, not plaintext or a crash.
    store2 = EncryptedStore(tmp_path / "data", bytes(reversed(range(32))))
    assert store2.get("owner-a", "notes", record["id"]) is None


# -- tenant isolation ---------------------------------------------------------

def check_cross_owner_access_denied_everywhere(tmp_path):
    app = make_app(tmp_path)
    _, session = create_session(app)
    sid = session["session_id"]
    _, note = call(app, "POST", "/v1/notes",
                   payload={"title": "private", "body": "owner-a only"})
    call(app, "POST", f"/v1/sessions/{sid}/events",
         payload={"type": "note.taken", "payload": {}})
    # Owner B sees empty lists and 404s (no existence oracle) for A's ids.
    assert call(app, "GET", "/v1/sessions", token=TOKEN_B)[1]["sessions"] == []
    assert call(app, "GET", "/v1/notes", token=TOKEN_B)[1]["notes"] == []
    assert call(app, "GET", f"/v1/sessions/{sid}", token=TOKEN_B)[0] == 404
    assert call(app, "GET", f"/v1/notes/{note['id']}", token=TOKEN_B)[0] == 404
    assert call(app, "GET", f"/v1/sessions/{sid}/events", token=TOKEN_B)[0] == 404
    assert call(app, "POST", f"/v1/sessions/{sid}/events", token=TOKEN_B,
                payload={"type": "x"})[0] == 404
    assert call(app, "DELETE", f"/v1/notes/{note['id']}", token=TOKEN_B)[0] == 404
    assert call(app, "POST", "/v1/notes", token=TOKEN_B,
                payload={"title": "t", "body": "b", "session_id": sid})[0] == 404
    # A's data is untouched by B's attempts.
    assert call(app, "GET", f"/v1/notes/{note['id']}")[0] == 200


def check_path_traversal_ids_rejected(tmp_path):
    app = make_app(tmp_path)
    for bad in ("..%2f..%2fetc", "..", "not-an-id"):
        assert call(app, "GET", f"/v1/notes/{bad}")[0] in (400, 404)


# -- retention ----------------------------------------------------------------

def check_retention_cleanup_deletes_only_expired_own_records(tmp_path):
    app = make_app(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(
        timespec="seconds")
    app.store.put("owner-a", "notes",
                  {"title": "old", "body": "x", "created_at": old})
    app.store.put("owner-b", "notes",
                  {"title": "old-b", "body": "x", "created_at": old})
    _, fresh = call(app, "POST", "/v1/notes",
                    payload={"title": "fresh", "body": "y"})
    status, result = call(app, "POST", "/v1/retention/cleanup",
                          payload={"retention_days": 30})
    assert status == 200
    assert result["deleted"]["notes"] == 1 and result["total"] == 1
    assert [n["id"] for n in call(app, "GET", "/v1/notes")[1]["notes"]] == [fresh["id"]]
    # Owner B's expired record survives A's cleanup (owner-scoped).
    assert len(call(app, "GET", "/v1/notes", token=TOKEN_B)[1]["notes"]) == 1
    assert call(app, "POST", "/v1/retention/cleanup",
                payload={"retention_days": 0})[0] == 400


# -- request hygiene ------------------------------------------------------------

def check_body_size_and_json_validation(tmp_path):
    app = make_app(tmp_path)
    assert call(app, "POST", "/v1/notes", raw=b"x" * (64 * 1024 + 1))[0] == 413
    assert call(app, "POST", "/v1/notes", raw=b"not json")[0] == 400
    assert call(app, "POST", "/v1/notes", raw=b"[1,2]")[0] == 400


def check_unknown_route_and_method(tmp_path):
    app = make_app(tmp_path)
    assert call(app, "GET", "/v1/nope")[0] == 404
    assert call(app, "GET", "/admin")[0] == 404
    assert call(app, "DELETE", "/v1/sessions")[0] == 405


def check_rate_limit_per_owner(tmp_path):
    app = make_app(tmp_path, rate_limit_per_minute=3)
    for _ in range(3):
        assert call(app, "GET", "/v1/notes")[0] == 200
    assert call(app, "GET", "/v1/notes")[0] == 429
    # Other owner has its own budget.
    assert call(app, "GET", "/v1/notes", token=TOKEN_B)[0] == 200


def check_real_http_server_roundtrip(tmp_path):
    app = make_app(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.getheader("Cache-Control") == "no-store"
        assert json.loads(resp.read())["status"] == "ok"
        conn.request("POST", "/v1/notes",
                     body=json.dumps({"title": "t", "body": "b"}),
                     headers={"Authorization": f"Bearer {TOKEN_A}",
                              "Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 201
        note_id = json.loads(resp.read())["id"]
        conn.request("GET", f"/v1/notes/{note_id}",
                     headers={"Authorization": f"Bearer {TOKEN_B}"})
        resp = conn.getresponse()
        assert resp.status == 404  # cross-owner over real HTTP too
        resp.read()
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def check_real_livekit_minter_produces_scoped_jwt_offline():
    # Dummy credentials only; minting is local JWT signing, no network.
    config = BackendConfig(livekit_api_key="dummy-key",
                           livekit_api_secret="dummy-secret-for-tests-only")
    token = livekit_token_minter(config)(
        room="ai-twin-abc", identity="participant-abc", name="Guest",
        metadata={"ai_disclosure": True}, ttl_seconds=600)
    header, payload, _sig = token.split(".")
    pad = lambda seg: seg + "=" * (-len(seg) % 4)  # noqa: E731
    claims = json.loads(base64.urlsafe_b64decode(pad(payload)))
    assert claims["sub"] == "participant-abc"
    assert claims["video"]["room"] == "ai-twin-abc"
    assert claims["video"]["roomJoin"] is True
    assert claims["exp"] - claims["nbf"] <= 600
    assert json.loads(claims["metadata"])["ai_disclosure"] is True
    assert "dummy-secret" not in token


# -- unittest adapter (each check_* gets a fresh temp dir) -------------------
import inspect  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402


class BackendTests(unittest.TestCase):
    pass


def _make_test(fn):
    def run(self):
        if "tmp_path" in inspect.signature(fn).parameters:
            with tempfile.TemporaryDirectory() as tmp:
                fn(Path(tmp))
        else:
            fn()
    return run


for _name, _fn in list(globals().items()):
    if _name.startswith("check_") and callable(_fn):
        setattr(BackendTests, "test_" + _name[len("check_"):], _make_test(_fn))


if __name__ == "__main__":
    unittest.main(verbosity=2)
