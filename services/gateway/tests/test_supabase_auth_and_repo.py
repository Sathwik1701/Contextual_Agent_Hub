from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import sys
from pathlib import Path
from typing import Any, Dict, List

import jwt
import pytest
from fastapi.testclient import TestClient

VOICE_AGENT_ROOT = Path(__file__).resolve().parent.parent
if str(VOICE_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(VOICE_AGENT_ROOT))

from backend.config import settings as cf_settings  # noqa: E402
from backend.db import session_repository  # noqa: E402
from backend.db import supabase_client  # noqa: E402
from backend.main import app as cf_app  # noqa: E402


TEST_JWT_SECRET = "test-supabase-jwt-secret-with-at-least-32-bytes"
TEST_USER_ID = "11111111-2222-3333-4444-555555555555"


def _make_jwt(
    *,
    sub: str = TEST_USER_ID,
    aud: str = "authenticated",
    secret: str = TEST_JWT_SECRET,
    exp_delta_sec: int = 3600,
    email: str = "user@example.com",
) -> str:
    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        "aud": aud,
        "exp": int((now + timedelta(seconds=exp_delta_sec)).timestamp()),
        "iat": int(now.timestamp()),
        "email": email,
    }
    if sub:
        payload["sub"] = sub
    return jwt.encode(payload, secret, algorithm="HS256")


def test_protected_endpoints_require_valid_supabase_jwt(monkeypatch):
    cf_app.dependency_overrides.clear()
    monkeypatch.setattr(cf_settings, "SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setattr(cf_settings, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(cf_settings, "SUPABASE_ANON_KEY", "sb_publishable_test")
    monkeypatch.setattr(cf_settings, "USE_SUPABASE_DB", True)

    client = TestClient(cf_app)

    # Health check stays public
    health = client.get("/api/health")
    assert health.status_code == 200

    # Missing Authorization header -> 401 across all protected routers
    assert client.get("/api/sessions").status_code == 401
    assert client.post("/api/sessions", json={"title": "Test"}).status_code == 401
    assert client.post("/api/chat/message", json={"session_id": "s1", "text": "Hi"}).status_code == 401
    assert client.get(f"/api/research/session/{TEST_USER_ID}").status_code == 401
    assert client.get("/api/knowledge/documents").status_code == 401
    assert client.get("/api/rag/test", params={"q": "test"}).status_code == 401

    # Invalid signature, wrong audience, expired, missing sub -> 401
    bad_sig = _make_jwt(secret="wrong-secret-with-at-least-32-bytes!!")
    bad_aud = _make_jwt(aud="anon")
    expired = _make_jwt(exp_delta_sec=-60)
    missing_sub = _make_jwt(sub="")

    for bad_token in (bad_sig, bad_aud, expired, missing_sub, "not-even-a-jwt"):
        resp = client.get("/api/sessions", headers={"Authorization": f"Bearer {bad_token}"})
        assert resp.status_code == 401, f"Expected 401 for token case, got {resp.status_code}"

    # Non-Bearer scheme -> 401
    assert client.get("/api/sessions", headers={"Authorization": "Basic abc123"}).status_code == 401


def test_request_scoped_supabase_client_uses_client_options_without_shared_mutation(monkeypatch):
    monkeypatch.setattr(cf_settings, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(cf_settings, "SUPABASE_ANON_KEY", "sb_publishable_test")

    recorded_calls = []

    def fake_create_client(url, key, options=None):
        recorded_calls.append({"url": url, "key": key, "options": options})
        return SimpleNamespace(url=url, key=key, options=options)

    monkeypatch.setattr(supabase_client, "create_client", fake_create_client)

    c1 = supabase_client.get_supabase_client("jwt-user-a")
    c2 = supabase_client.get_supabase_client("jwt-user-b")

    assert c1 is not c2
    assert len(recorded_calls) == 2
    assert c1.options.headers["Authorization"] == "Bearer jwt-user-a"
    assert c2.options.headers["Authorization"] == "Bearer jwt-user-b"
    assert c1.options.auto_refresh_token is False
    assert c1.options.persist_session is False
    assert c1.options.httpx_client is c2.options.httpx_client


def test_get_current_user_caches_verified_tokens_briefly(monkeypatch):
    from fastapi.security import HTTPAuthorizationCredentials
    import backend.auth as auth_mod

    monkeypatch.setattr(cf_settings, "SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setattr(cf_settings, "SUPABASE_URL", "https://example.supabase.co")

    with auth_mod._token_cache_lock:
        auth_mod._token_cache.clear()

    token = _make_jwt(sub="cache-user-1", email="cache@example.com")
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    calls = 0
    orig_verify = auth_mod._verify_supabase_jwt_with_exp

    def counting_verify(raw_tok: str):
        nonlocal calls
        calls += 1
        return orig_verify(raw_tok)

    monkeypatch.setattr(auth_mod, "_verify_supabase_jwt_with_exp", counting_verify)

    u1 = auth_mod.get_current_user(creds)
    u2 = auth_mod.get_current_user(creds)

    assert u1.user_id == "cache-user-1"
    assert u2.user_id == "cache-user-1"
    assert calls == 1


class _FakeTableQuery:
    def __init__(self, store: Dict[str, List[Dict[str, Any]]], table: str):
        self.store = store
        self.table = table
        self._op = "select"
        self._payload: Any = None
        self._filters: List[Any] = []
        self._order: List[tuple[str, bool]] = []
        self._limit: int | None = None
        self._count_mode: str | None = None

    def select(self, _cols="*", count=None):
        self._op = "select"
        self._count_mode = count
        return self

    def insert(self, payload: Dict[str, Any]):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload: Dict[str, Any]):
        self._op = "update"
        self._payload = payload
        return self

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, col: str, val: Any):
        self._filters.append(lambda row: row.get(col) == val)
        return self

    def neq(self, col: str, val: Any):
        self._filters.append(lambda row: row.get(col) != val)
        return self

    def in_(self, col: str, vals: List[Any]):
        allowed = set(vals)
        self._filters.append(lambda row: row.get(col) in allowed)
        return self

    def gte(self, col: str, val: Any):
        self._filters.append(lambda row: str(row.get(col) or "") >= str(val))
        return self

    def order(self, col: str, desc: bool = False):
        self._order.append((col, desc))
        return self

    def limit(self, n: int):
        self._limit = n
        return self

    def _matches(self, row: Dict[str, Any]) -> bool:
        return all(fn(row) for fn in self._filters)

    def execute(self):
        rows = self.store.setdefault(self.table, [])
        now_iso = datetime.now(timezone.utc).isoformat()

        if self._op == "insert":
            rec = dict(self._payload)
            rec.setdefault("created_at", now_iso)
            rec.setdefault("updated_at", now_iso)
            if self.table == "messages" and "id" not in rec:
                rec["id"] = len(rows) + 1
            rows.append(rec)
            return SimpleNamespace(data=[dict(rec)], count=1)

        if self._op == "update":
            updated = []
            for row in rows:
                if self._matches(row):
                    row.update(dict(self._payload))
                    row.setdefault("updated_at", now_iso)
                    updated.append(dict(row))
            return SimpleNamespace(data=updated, count=len(updated))

        if self._op == "delete":
            kept = []
            deleted = []
            for row in rows:
                if self._matches(row):
                    deleted.append(dict(row))
                else:
                    kept.append(row)
            self.store[self.table] = kept
            return SimpleNamespace(data=deleted, count=len(deleted))

        matched = [dict(r) for r in rows if self._matches(r)]
        for col, is_desc in reversed(self._order):
            matched.sort(key=lambda r: r.get(col) or "", reverse=is_desc)
        total = len(matched)
        if self._limit is not None:
            matched = matched[: self._limit]
        return SimpleNamespace(data=matched, count=total if self._count_mode == "exact" else None)


class _FakeSupabaseClient:
    def __init__(self, store: Dict[str, List[Dict[str, Any]]]):
        self.store = store

    def table(self, name: str) -> _FakeTableQuery:
        return _FakeTableQuery(self.store, name)


def test_supabase_session_repository_and_authenticated_router(monkeypatch):
    cf_app.dependency_overrides.clear()
    store: Dict[str, List[Dict[str, Any]]] = {"sessions": [], "messages": [], "research_drafts": []}
    tokens_seen: List[str | None] = []

    def fake_get_client(access_token=None):
        tokens_seen.append(access_token)
        return _FakeSupabaseClient(store)

    monkeypatch.setattr(cf_settings, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(cf_settings, "SUPABASE_ANON_KEY", "sb_publishable_test")
    monkeypatch.setattr(cf_settings, "SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setattr(cf_settings, "USE_SUPABASE_DB", True)
    monkeypatch.setattr(session_repository, "get_supabase_client", fake_get_client)

    valid_jwt = _make_jwt()
    auth_headers = {"Authorization": f"Bearer {valid_jwt}"}
    client = TestClient(cf_app)

    # 1. Create & list session via /api/sessions protected by JWT + Supabase repo
    created = client.post("/api/sessions", json={"title": "Supabase Session"}, headers=auth_headers)
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    assert store["sessions"][0]["user_id"] == TEST_USER_ID

    listed = client.get("/api/sessions", headers=auth_headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["id"] == sid

    # 2. Persist & retrieve messages
    session_repository.create_message(
        sid, "user", "Hello Supabase", user_id=TEST_USER_ID, access_token=valid_jwt
    )
    session_repository.create_message(
        sid, "assistant", "Hi there!", intent_used="DIRECT_CONVERSATION", user_id=TEST_USER_ID, access_token=valid_jwt
    )
    msgs = client.get(f"/api/sessions/{sid}/messages", headers=auth_headers)
    assert msgs.status_code == 200
    assert [m["role"] for m in msgs.json()] == ["user", "assistant"]
    assert session_repository.load_recent_history(sid, limit=1, access_token=valid_jwt) == [
        {"role": "assistant", "content": "Hi there!"}
    ]

    # 3. Research draft creation, optimistic lock, and document delete reset
    draft = session_repository.create_research_draft(
        sid, "Test Topic", "hash123", "technical", user_id=TEST_USER_ID, access_token=valid_jwt
    )
    locked = session_repository.update_research_draft(
        draft.id,
        {"status": "INGESTING", "saved_document_id": "doc-1"},
        expected_statuses=("GENERATED", "AWAITING_USER_REVIEW"),
        session_id=sid,
        access_token=valid_jwt,
    )
    assert locked is not None and locked.status == "INGESTING"

    # Second concurrent lock attempt from stale state must fail cleanly
    conflict_lock = session_repository.update_research_draft(
        draft.id,
        {"status": "INGESTING"},
        expected_statuses=("GENERATED",),
        session_id=sid,
        access_token=valid_jwt,
    )
    assert conflict_lock is None

    # Every call propagated the verified user's Bearer token
    assert all(tok == valid_jwt for tok in tokens_seen)

    # 4. Delete session
    deleted = client.delete(f"/api/sessions/{sid}", headers=auth_headers)
    assert deleted.status_code == 200
    assert store["sessions"] == []


def test_es256_jwks_verification_and_detailed_401_errors(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import ec
    from fastapi import HTTPException
    import backend.auth as auth_mod

    monkeypatch.setattr(cf_settings, "SUPABASE_URL", "https://example.supabase.co")

    priv_key = ec.generate_private_key(ec.SECP256R1())
    pub_key = priv_key.public_key()
    wrong_pub_key = ec.generate_private_key(ec.SECP256R1()).public_key()

    now = datetime.now(timezone.utc)
    es_token = jwt.encode(
        {
            "sub": TEST_USER_ID,
            "aud": "authenticated",
            "email": "es256@example.com",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        priv_key,
        algorithm="ES256",
        headers={"kid": "kid-es256-1"},
    )

    class _FakeJWKClient:
        def __init__(self, key):
            self._key = key

        def get_signing_key_from_jwt(self, _token):
            return SimpleNamespace(key=self._key)

    auth_mod._get_jwk_client.cache_clear()
    monkeypatch.setattr(auth_mod, "_get_jwk_client", lambda _url: _FakeJWKClient(pub_key))

    verified = auth_mod.verify_supabase_jwt(es_token)
    assert verified.user_id == TEST_USER_ID
    assert verified.email == "es256@example.com"

    # Signature mismatch logs and includes exact reason instead of silent generic swallowing
    monkeypatch.setattr(auth_mod, "_get_jwk_client", lambda _url: _FakeJWKClient(wrong_pub_key))
    with pytest.raises(HTTPException) as exc_info:
        auth_mod.verify_supabase_jwt(es_token)
    assert exc_info.value.status_code == 401
    assert "InvalidSignatureError" in exc_info.value.detail


def test_multitenant_isolation_auto_naming_and_cascade_delete(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import backend.database as db_mod
    from backend.database import Base
    from backend.models import Message, ResearchDraft, Session as ChatSession

    cf_app.dependency_overrides.clear()
    db_file = tmp_path / "isolation_test.db"
    test_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    db_mod.attach_sqlite_pragmas(test_engine)
    Base.metadata.create_all(bind=test_engine)
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(db_mod, "engine", test_engine)
    monkeypatch.setattr(db_mod, "SessionLocal", TestSessionLocal)
    cf_app.dependency_overrides[db_mod.get_db] = override_get_db

    monkeypatch.setattr(cf_settings, "USE_SUPABASE_DB", False)
    monkeypatch.setattr(cf_settings, "MOCK_MODE", True)
    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(cf_settings, "SUPABASE_JWT_SECRET", TEST_JWT_SECRET)

    user_a_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user_b_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    headers_a = {"Authorization": f"Bearer {_make_jwt(sub=user_a_id, email='a@example.com')}"}
    headers_b = {"Authorization": f"Bearer {_make_jwt(sub=user_b_id, email='b@example.com')}"}

    with TestClient(cf_app) as client:
        # User A creates session with frontend default title "New Session"
        res_a = client.post("/api/sessions", json={"title": "New Session"}, headers=headers_a)
        assert res_a.status_code == 201
        sid_a = res_a.json()["id"]

        # First chat message auto-names "New Session" cleanly
        chat_res = client.post(
            "/api/chat/message",
            json={"session_id": sid_a, "text": "Hello there, how does my RAG pipeline rank results?", "stream": False},
            headers=headers_a,
        )
        assert chat_res.status_code == 200, chat_res.text

        sessions_a = client.get("/api/sessions", headers=headers_a).json()
        assert len(sessions_a) == 1
        assert sessions_a[0]["title"] != "New Session"
        assert sessions_a[0]["title"].startswith("Hello there")

        # User B cannot list, read, chat into, list drafts of, or delete User A's session
        assert client.get("/api/sessions", headers=headers_b).json() == []
        assert client.get(f"/api/sessions/{sid_a}/messages", headers=headers_b).status_code == 404
        assert client.post(
            "/api/chat/message",
            json={"session_id": sid_a, "text": "Unauthorized probe", "stream": False},
            headers=headers_b,
        ).status_code == 404
        assert client.get(f"/api/research/session/{sid_a}", headers=headers_b).status_code == 404
        assert client.delete(f"/api/sessions/{sid_a}", headers=headers_b).status_code == 404

        # Seed a research draft for User A's session and verify cascade deletion removes messages & drafts
        session_repository.create_research_draft(
            sid_a,
            "Cascade Check",
            "hash-cascade",
            "technical",
            user_id=user_a_id,
        )
        del_res = client.delete(f"/api/sessions/{sid_a}", headers=headers_a)
        assert del_res.status_code == 200

        with TestSessionLocal() as db:
            assert db.query(ChatSession).filter(ChatSession.id == sid_a).count() == 0
            assert db.query(Message).filter(Message.session_id == sid_a).count() == 0
            assert db.query(ResearchDraft).filter(ResearchDraft.session_id == sid_a).count() == 0

    cf_app.dependency_overrides.clear()
