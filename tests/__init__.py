import os

os.environ["TURN_PACE_SECONDS"] = "0"  # tests do not wait between turns
os.environ["DB_PATH"] = ":memory:"  # accounts and history: a fresh database per test run
os.environ["LLM_PROVIDER"] = "mock"  # keep automated pytest isolated and offline
os.environ["GEMINI_BACKUP_API_KEYS"] = ""


def signed_in_client():
    """A test client with a fresh signed-in account: rooms need an account."""
    import uuid

    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": f"t{uuid.uuid4().hex[:10]}@example.com",
                                         "name": "Test Player", "password": "correct horse"})
    assert r.status_code == 200, r.text
    return c
