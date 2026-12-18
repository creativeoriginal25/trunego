"""Focused backend, auth, security, and restart-behavior tests."""
import time
import uuid

from fastapi.testclient import TestClient

import tests  # noqa: F401 - sets DB_PATH=:memory: and TURN_PACE_SECONDS=0
from app import config, graph, rooms, store
from app.main import _RATE_BUCKETS, app


def _signup(client: TestClient, email: str = "", password: str = "correct horse") -> dict:
    email = email or f"u{uuid.uuid4().hex[:8]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "name": "Lokesh Test", "password": password})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def test_protected_routes_require_session():
    anon = TestClient(app)
    assert anon.get("/api/auth/me").json() == {"user": None}
    assert anon.get("/api/me/negotiations").status_code == 401
    assert anon.get("/api/me/negotiations/1").status_code == 401
    assert anon.get("/api/me/negotiations/1/agreement.pdf").status_code == 401
    assert anon.post("/api/auth/delete").status_code == 401
    assert anon.post("/api/rooms", json={"role": "buyer", "provider": "mock"}).status_code == 401
    assert anon.post("/api/rooms/ABCDEF/join").status_code == 401
    assert anon.post("/api/rooms/ABCDEF/save", headers={"X-Player-Token": "tok"}).status_code == 401


def test_login_rate_limiting():
    _RATE_BUCKETS.clear()
    c = TestClient(app)
    email = f"rate{uuid.uuid4().hex[:6]}@example.com"
    _signup(c, email=email)
    c.post("/api/auth/logout")
    for _ in range(15):
        r = c.post("/api/auth/login", json={"email": email, "password": "wrong password"})
        assert r.status_code == 401
    blocked = c.post("/api/auth/login", json={"email": email, "password": "wrong password"})
    assert blocked.status_code == 429
    _RATE_BUCKETS.clear()


def test_expired_sessions_are_rejected_and_cleaned():
    _RATE_BUCKETS.clear()
    c = TestClient(app)
    user = _signup(c)
    # Insert an already-expired session directly and verify user_for rejects it
    expired_tok = "expired-test-token"
    with store._lock:
        db = store._db()
        db.execute("INSERT INTO sessions VALUES (?,?,?)",
                   (store._token_hash(expired_tok), user["id"], time.time() - 10))
        db.commit()
    assert store.user_for(expired_tok) is None
    # Creating a new session prunes expired rows
    _signup(TestClient(app))
    with store._lock:
        left = store._db().execute("SELECT 1 FROM sessions WHERE token_hash=?",
                                   (store._token_hash(expired_tok),)).fetchone()
    assert left is None


def test_player_token_isolation_between_buyer_and_seller():
    _RATE_BUCKETS.clear()
    buyer, seller = TestClient(app), TestClient(app)
    _signup(buyer)
    _signup(seller)
    b = buyer.post("/api/rooms", json={"role": "buyer", "provider": "mock"}).json()
    s = seller.post(f"/api/rooms/{b['code']}/join").json()
    code = b["code"]

    # Missing header -> 422, wrong token -> 403
    assert buyer.get(f"/api/rooms/{code}").status_code == 422
    assert buyer.get(f"/api/rooms/{code}", headers={"X-Player-Token": "wrong"}).status_code == 403

    # Buyer sets up a private limit; seller cannot see buyer's limit or brief
    buyer.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": b["token"]},
               json={"mode": "ai", "limit": 42000, "brief": {"goal": "secret buyer goal"}})
    s_view = seller.get(f"/api/rooms/{code}", headers={"X-Player-Token": s["token"]}).json()
    assert "42000" not in str(s_view) and "secret buyer goal" not in str(s_view)
    assert s_view["you"]["role"] == "seller" and s_view["other"]["role"] == "buyer"


def test_server_restart_preserves_sqlite_history_but_clears_live_rooms(tmp_path, monkeypatch):
    _RATE_BUCKETS.clear()
    db_file = tmp_path / "restart.db"
    monkeypatch.setattr(config, "DB_PATH", str(db_file))
    # Swap out the cached SQLite connection without closing the shared :memory: test DB
    monkeypatch.setattr(store, "_conn", None)

    buyer = TestClient(app)
    _signup(buyer, email="restart@example.com")
    room = buyer.post("/api/rooms", json={"role": "buyer", "provider": "mock", "item": "Laptop"}).json()
    code = room["code"]
    assert len(buyer.get("/api/me/negotiations").json()["negotiations"]) == 1

    # Simulate a server restart: clear in-memory rooms/controls and reopen the temp SQLite file
    rooms.ROOMS.clear()
    graph.CONTROLS.clear()
    if store._conn is not None:
        store._conn.close()
        store._conn = None

    # Session cookie still works after restart, history is intact, but live room is gone
    assert buyer.get("/api/auth/me").json()["user"]["email"] == "restart@example.com"
    hist = buyer.get("/api/me/negotiations").json()["negotiations"]
    assert len(hist) == 1 and hist[0]["code"] == code
    assert hist[0]["live"] is False and hist[0]["token"] is None
    assert buyer.get(f"/api/rooms/{code}", headers={"X-Player-Token": room["token"]}).status_code == 404

    if store._conn is not None:
        store._conn.close()


def test_service_api_key_constant_time_and_inf_rejected(monkeypatch):
    body = {"buyer_limit": 40000, "seller_limit": 35000, "provider": "mock"}
    monkeypatch.setattr(config, "SERVICE_API_KEYS", ["secret-demo-key"])
    c = TestClient(app)
    assert c.post("/api/v1/negotiate", json=body).status_code == 401
    assert c.post("/api/v1/negotiate", json=body, headers={"X-API-Key": "wrong"}).status_code == 401
    assert c.post("/api/v1/negotiate", json=body, headers={"X-API-Key": "secret-demo-key"}).status_code == 200

    # Infinity / NaN floats rejected by Pydantic validation
    _RATE_BUCKETS.clear()
    _signup(c)
    r = c.post("/api/rooms", content=b'{"role": "buyer", "list_price": Infinity}',
               headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_passwords_are_salted_hashes_and_logout_deletes_session():
    _RATE_BUCKETS.clear()
    c1, c2 = TestClient(app), TestClient(app)
    pw = "same-strong-pass"
    u1 = _signup(c1, password=pw)
    u2 = _signup(c2, password=pw)

    with store._lock:
        db = store._db()
        r1 = db.execute("SELECT pw_hash, salt FROM users WHERE id=?", (u1["id"],)).fetchone()
        r2 = db.execute("SELECT pw_hash, salt FROM users WHERE id=?", (u2["id"],)).fetchone()

    assert r1["pw_hash"] != pw and r2["pw_hash"] != pw
    assert r1["salt"] != r2["salt"] and len(bytes.fromhex(r1["salt"])) == 16
    assert r1["pw_hash"] != r2["pw_hash"]  # same password -> different salted hash

    # Session cookie is stored hashed in SQLite, and logout removes it
    raw_cookie = c1.cookies.get("tn_session")
    assert raw_cookie
    with store._lock:
        sess = store._db().execute("SELECT token_hash FROM sessions WHERE user_id=?", (u1["id"],)).fetchone()
    assert sess and sess["token_hash"] != raw_cookie and sess["token_hash"] == store._token_hash(raw_cookie)

    assert c1.post("/api/auth/logout").status_code == 200
    assert c1.get("/api/auth/me").json() == {"user": None}
    with store._lock:
        gone = store._db().execute("SELECT 1 FROM sessions WHERE token_hash=?",
                                   (store._token_hash(raw_cookie),)).fetchone()
    assert gone is None


def test_whitespace_password_rejected_and_change_password_and_logout_all():
    _RATE_BUCKETS.clear()
    c1, c2 = TestClient(app), TestClient(app)
    email = f"pw{uuid.uuid4().hex[:6]}@example.com"
    assert c1.post("/api/auth/signup", json={"email": email, "name": "Lokesh", "password": "        "}).status_code == 422

    _signup(c1, email=email, password="old-password-123")
    assert c2.post("/api/auth/login", json={"email": email, "password": "old-password-123"}).status_code == 200

    # Signed-out change-password rejected
    assert TestClient(app).post("/api/auth/change-password",
                                json={"current_password": "old-password-123", "new_password": "new-password-456"}).status_code == 401
    # Wrong current password -> 401; same password -> 422
    assert c1.post("/api/auth/change-password",
                   json={"current_password": "wrong", "new_password": "new-password-456"}).status_code == 401
    assert c1.post("/api/auth/change-password",
                   json={"current_password": "old-password-123", "new_password": "old-password-123"}).status_code == 422

    # Valid change keeps c1 signed in, invalidates c2's session, and updates login password
    assert c1.post("/api/auth/change-password",
                   json={"current_password": "old-password-123", "new_password": "new-password-456"}).status_code == 200
    assert c1.get("/api/auth/me").json()["user"]["email"] == email
    assert c2.get("/api/auth/me").json()["user"] is None
    assert c2.post("/api/auth/login", json={"email": email, "password": "old-password-123"}).status_code == 401
    assert c2.post("/api/auth/login", json={"email": email, "password": "new-password-456"}).status_code == 200

    # logout-all invalidates all sessions for that user
    assert c1.post("/api/auth/logout-all").status_code == 200
    assert c1.get("/api/auth/me").json()["user"] is None
    assert c2.get("/api/auth/me").json()["user"] is None
