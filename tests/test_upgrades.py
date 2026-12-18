"""Accounts and history, the signed agreement, documents for the agents and the document assistant."""
import base64
import io
import time
import zipfile

from fastapi.testclient import TestClient

from tests import signed_in_client

from app import config, documents
from app.agents.negotiator import _brief_text
from app.main import app
from tests.test_rooms import h, make_room, wait_idle

client = signed_in_client()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def signup(c: TestClient, email: str, name="Asha Rao", password="correct horse"):
    r = c.post("/api/auth/signup", json={"email": email, "name": name, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def ai_deal(c_buyer=client, c_seller=client, approve=False):
    """A mock AI-vs-AI game that ends in a deal (buyer max 40k, seller min 35k)."""
    a = c_buyer.post("/api/rooms", json={"role": "buyer", "provider": "mock"}).json()
    b = c_seller.post(f"/api/rooms/{a['code']}/join").json()
    code, t = a["code"], {"buyer": a["token"], "seller": b["token"]}
    for role, limit in (("buyer", 40000), ("seller", 35000)):
        r = client.post(f"/api/rooms/{code}/setup", headers=h(t[role]),
                        json={"mode": "ai", "limit": limit, "ready": True})
        assert r.status_code == 200, r.text
    v = wait_idle(code, t["buyer"])
    assert v["status"] == "finished"
    return code, t, v


# ------------------------------------------------------------ accounts ---
def test_signup_login_logout_and_errors():
    c = TestClient(app)
    assert c.get("/api/auth/me").json() == {"user": None}
    user = signup(c, "Asha@Example.com")
    assert user["email"] == "asha@example.com"
    assert c.get("/api/auth/me").json()["user"]["name"] == "Asha Rao"
    assert c.post("/api/auth/signup", json={"email": "asha@example.com", "name": "X", "password": "12345678"}).status_code == 409
    assert c.post("/api/auth/signup", json={"email": "bad", "name": "X", "password": "12345678"}).status_code == 422
    assert c.post("/api/auth/signup", json={"email": "b@example.com", "name": "X", "password": "short"}).status_code == 422
    c.post("/api/auth/logout")
    assert c.get("/api/auth/me").json()["user"] is None
    assert c.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong pass"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "asha@example.com", "password": "correct horse"}).status_code == 200
    assert c.get("/api/me/negotiations").status_code == 200
    assert TestClient(app).get("/api/me/negotiations").status_code == 401  # not signed in


def test_history_saves_rooms_reports_and_agreements_per_user():
    buyer, seller = TestClient(app), TestClient(app)
    signup(buyer, "buyer@example.com")
    signup(seller, "seller@example.com", name="Ravi K")
    code, t, v = ai_deal(buyer, seller)
    mine = buyer.get("/api/me/negotiations").json()["negotiations"]
    rec = next(n for n in mine if n["code"] == code)
    assert rec["role"] == "buyer" and rec["outcome"] == "deal" and rec["live"] and rec["token"] == t["buyer"]
    assert rec["agreement_status"] == "awaiting"
    full = buyer.get(f"/api/me/negotiations/{rec['id']}").json()
    assert full["report"]["outcome"] == "deal" and full["agreement"]["price"] == full["report"]["final_price"]
    theirs = seller.get("/api/me/negotiations").json()["negotiations"]
    assert any(n["code"] == code and n["role"] == "seller" for n in theirs)
    assert seller.get(f"/api/me/negotiations/{rec['id']}").status_code == 404  # not their record


def test_rooms_need_an_account():
    anon = TestClient(app)
    assert anon.post("/api/rooms", json={"role": "buyer", "provider": "mock"}).status_code == 401
    code, _ = make_room()
    assert anon.post(f"/api/rooms/{code}/join").status_code == 401


def test_saving_a_room_to_another_signed_in_account():
    code, t = make_room()
    c = TestClient(app)
    signup(c, "late@example.com")
    assert c.post(f"/api/rooms/{code}/save", headers=h(t["buyer"])).status_code == 200
    assert any(n["code"] == code for n in c.get("/api/me/negotiations").json()["negotiations"])


def test_delete_account_removes_history():
    c = TestClient(app)
    signup(c, "gone@example.com")
    ai_deal(c)
    assert c.post("/api/auth/delete").status_code == 200
    assert c.post("/api/auth/login", json={"email": "gone@example.com", "password": "correct horse"}).status_code == 401


# ----------------------------------------------------------- agreement ---
def test_agreement_is_made_after_a_deal_and_both_sides_sign():
    code, t, v = ai_deal()
    a = v["agreement"]
    assert a["status"] == "awaiting" and a["price"] == [e for e in v["events"] if e["type"] == "report"][0]["report"]["final_price"]
    assert len(a["hash"]) == 64 and any("₹" in c for c in a["clauses"])
    r = client.post(f"/api/rooms/{code}/sign", headers=h(t["buyer"]), json={"name": "Asha Rao", "agree": False})
    assert r.status_code == 422  # must tick the box
    r = client.post(f"/api/rooms/{code}/sign", headers=h(t["buyer"]), json={"name": "Asha Rao", "agree": True})
    assert r.status_code == 200 and r.json()["agreement"]["status"] == "awaiting"
    assert client.post(f"/api/rooms/{code}/sign", headers=h(t["buyer"]), json={"name": "Asha Rao", "agree": True}).status_code == 422
    r = client.post(f"/api/rooms/{code}/sign", headers=h(t["seller"]), json={"name": "Ravi K", "agree": True})
    signed = r.json()["agreement"]
    assert signed["status"] == "signed" and signed["signatures"]["seller"]["hash"] == a["hash"]
    assert client.get(f"/api/rooms/{code}", headers=h(t["buyer"])).json()["agreement"]["status"] == "signed"
    pdf = client.get(f"/api/rooms/{code}/agreement.pdf", headers=h(t["seller"]))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
    assert client.get(f"/api/rooms/{code}/agreement.pdf", headers=h("not-a-player")).status_code == 403


def test_no_agreement_without_a_deal():
    code, t = make_room()
    client.post(f"/api/rooms/{code}/setup", headers=h(t["buyer"]), json={"mode": "ai", "limit": 30000, "ready": True})
    client.post(f"/api/rooms/{code}/setup", headers=h(t["seller"]), json={"mode": "ai", "limit": 45000, "ready": True})
    v = wait_idle(code, t["buyer"])
    assert v["status"] == "finished" and v["agreement"] is None
    assert client.post(f"/api/rooms/{code}/sign", headers=h(t["buyer"]), json={"name": "Asha", "agree": True}).status_code == 409


# ----------------------------------------------------------- documents ---
def docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def test_extract_text_from_txt_docx_and_pdf():
    assert "monthly rent" in documents.extract("a.txt", b"The monthly rent is due on the 5th of each month.")
    assert "security deposit" in documents.extract("b.docx", docx_bytes("The security deposit is two months of rent."))
    from app.agreement import build, pdf
    raw = pdf(build("ABC123", "2BHK flat", {"buyer": "Tenant", "seller": "Landlord"}, "Monthly rent", 25000, {"Deposit": "2 months"}))
    assert "Landlord" in documents.extract("c.pdf", raw)
    for bad in (("x.exe", b"MZ" * 20), ("empty.txt", b"   ")):
        try:
            documents.extract(*bad)
            raise AssertionError("should have failed")
        except documents.DocError:
            pass


def test_documents_go_only_to_their_own_agent():
    code, t = make_room()
    doc = {"name": "proposal.txt", "data": b64(b"Proposal: delivery within 7 days, payment 50% in advance.")}
    r = client.post(f"/api/rooms/{code}/documents", headers=h(t["buyer"]), json=doc)
    assert r.status_code == 200 and r.json()["documents"][0]["name"] == "proposal.txt"
    mine = client.get(f"/api/rooms/{code}", headers=h(t["buyer"])).json()
    theirs = client.get(f"/api/rooms/{code}", headers=h(t["seller"])).json()
    assert mine["you"]["documents"][0]["name"] == "proposal.txt"
    assert theirs["you"]["documents"] == [] and "proposal" not in str(theirs)
    from app import rooms
    cfg = rooms._graph_config(rooms.ROOMS[code])
    assert "50% in advance" in cfg["buyer_brief"]["documents"][0]["text"] and cfg["seller_brief"]["documents"] == []
    assert client.post(f"/api/rooms/{code}/documents/remove", headers=h(t["buyer"]), json={"index": 0}).json()["documents"] == []
    too_big = {"name": "big.txt", "data": b64(b"x" * (documents.MAX_BYTES + 1))}
    assert client.post(f"/api/rooms/{code}/documents", headers=h(t["buyer"]), json=too_big).status_code == 422


def test_document_text_reaches_the_prompt():
    class Ctx:
        brief = {"documents": [{"name": "contract.txt", "text": "Payment in two instalments."}]}
        term_names = []
    text = _brief_text(Ctx())
    assert "contract.txt" in text and "two instalments" in text


def test_assistant_keyword_scan_without_ai_key(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "mock")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    monkeypatch.setattr(config, "GEMINI_BACKUP_API_KEYS", [])
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    text = ("The tenant shall pay a monthly rent of Rs 25,000 by the 5th. A late fee of 2% applies. "
            "The landlord may terminate the lease without notice if rent is unpaid. The tenant must keep the flat clean.")
    r = client.post("/api/assistant", json={"name": "lease.txt", "data": b64(text.encode()), "question": "Can I leave early?"})
    out = r.json()
    assert r.status_code == 200 and out["by_ai"] is False
    assert any("late fee" in s for s in out["concerns"]) and any("rent" in s for s in out["payments"])
    assert out["answer"]
    assert client.post("/api/assistant", json={"text": "too short"}).status_code == 422
