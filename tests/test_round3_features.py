"""Round 3 automated regression & security tests for editable forms, direct messaging,
mutually editable versioned agreements, and human intervention."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import _RATE_BUCKETS, app


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    _RATE_BUCKETS.clear()
    yield
    _RATE_BUCKETS.clear()


def _new_user(role: str, name: str) -> tuple[TestClient, dict]:
    c = TestClient(app)
    email = f"r3_{role}_{uuid.uuid4().hex[:8]}@example.com"
    r = c.post("/api/auth/signup", json={"email": email, "name": name, "password": "Password123!"})
    assert r.status_code == 200, r.text
    r2 = c.post("/api/marketplace/profile", json={"role": role, "headline": f"{role} test"})
    assert r2.status_code == 200, r2.text
    me = c.get("/api/marketplace/me").json()
    return c, me["user"]


def _setup_service(fl_client: TestClient, listed: int = 25000, floor: int = 19000, days: int = 10) -> dict:
    r = fl_client.post("/api/v2/freelancer/activate", json={
        "title": f"E-Commerce Web App {uuid.uuid4().hex[:4]}",
        "description": "Full responsive web app with payment gateway integration.",
        "category": "web-dev",
        "listed_price": listed,
        "private_min_fee": floor,
        "delivery_days": days,
        "units": 10,
        "revisions": 2,
        "support_days": 14,
        "deliverables": ["Responsive UI", "Payment gateway"],
        "optional_deliverables": ["Blog section", "SEO setup"],
    })
    assert r.status_code == 200, r.text
    return r.json()["service"]


def test_editable_manual_override_and_no_ai_prompt():
    fl, _ = _new_user("freelancer", "R3 Freelancer")
    cl, _ = _new_user("client", "R3 Client")
    svc = _setup_service(fl, listed=25000, floor=19000, days=10)

    # 1. Manual fields override extracted prompt (25000 -> 22000)
    r1 = cl.post("/api/v2/negotiate-auto", json={
        "instruction": "I need a 10-page e-commerce website within ₹25,000, delivered in 14 days.",
        "service_id": svc["id"],
        "max_budget": 22000,
        "max_days": 14,
        "priority": "balanced",
        "provider": "mock",
        "sync": True,
    })
    assert r1.status_code == 200, r1.text
    v1 = r1.json()["view"]
    assert v1["your_private_bounds"]["max_budget"] == 22000
    assert v1["your_private_bounds"]["priority"] == "balanced"
    if v1.get("proposal"):
        assert v1["proposal"]["price"] <= 22000

    # 2. Pure manual mode without natural-language prompt
    r2 = cl.post("/api/v2/negotiate-auto", json={
        "instruction": "",
        "service_id": svc["id"],
        "work_summary": "Manual Project Brief",
        "max_budget": 21500,
        "max_days": 14,
        "target_units": 9,
        "min_units": 7,
        "revisions": 2,
        "support_days": 7,
        "priority": "balanced",
        "provider": "mock",
        "sync": True,
    })
    assert r2.status_code == 200, r2.text
    assert r2.json()["view"]["your_private_bounds"]["max_budget"] == 21500

    # 3. Invalid min_units > target_units rejected
    r_bad = cl.post("/api/v2/negotiate-auto", json={
        "instruction": "",
        "work_summary": "Bad Scope",
        "max_budget": 21000,
        "target_units": 6,
        "min_units": 9,
    })
    assert r_bad.status_code == 422

    # 4. Freelancer floor never leaked in public service
    pub = cl.get(f"/api/marketplace/services/{svc['id']}").json()
    assert "19000" not in json.dumps(pub)


def test_direct_messaging_and_security():
    fl, fl_u = _new_user("freelancer", "Msg Freelancer")
    cl, cl_u = _new_user("client", "Msg Client")
    stranger, _ = _new_user("client", "Stranger User")
    svc = _setup_service(fl)

    # Self-messaging blocked
    assert fl.post("/api/messages/conversations", json={"service_id": svc["id"]}).status_code == 409

    # Client opens conversation
    c_res = cl.post("/api/messages/conversations", json={"service_id": svc["id"]})
    assert c_res.status_code == 200, c_res.text
    conv_id = c_res.json()["conversation"]["id"]

    # Client sends message with idempotency key
    m1 = cl.post(f"/api/messages/conversations/{conv_id}/messages", json={
        "message": "Can you include payment integration?",
        "client_message_id": "cid-1",
    })
    assert m1.status_code == 200 and m1.json()["deduplicated"] is False

    # Duplicate client_message_id returns same message without duplicating
    m1_dup = cl.post(f"/api/messages/conversations/{conv_id}/messages", json={
        "message": "Can you include payment integration?",
        "client_message_id": "cid-1",
    })
    assert m1_dup.status_code == 200 and m1_dup.json()["deduplicated"] is True

    # Freelancer sees unread count >= 1 and replies
    assert fl.get("/api/messages/unread-count").json()["unread_count"] >= 1
    m2 = fl.post(f"/api/messages/conversations/{conv_id}/messages", json={
        "message": "Yes, I can include it with two revisions.",
    })
    assert m2.status_code == 200

    # Unauthorized third-party returns 403
    assert stranger.get(f"/api/messages/conversations/{conv_id}").status_code == 403
    assert stranger.post(f"/api/messages/conversations/{conv_id}/messages", json={"message": "hi"}).status_code == 403

    # History persists
    hist = cl.get(f"/api/messages/conversations/{conv_id}").json()["messages"]
    assert len(hist) == 2
    assert hist[0]["sender_id"] == cl_u["id"]
    assert hist[1]["sender_id"] == fl_u["id"]


def test_mutually_editable_versioned_agreement_and_payment_lock():
    fl, _ = _new_user("freelancer", "Agr Freelancer")
    cl, _ = _new_user("client", "Agr Client")
    stranger, _ = _new_user("client", "Agr Stranger")
    svc = _setup_service(fl, listed=24000, floor=18000, days=10)

    res = cl.post("/api/v2/negotiate-auto", json={
        "service_id": svc["id"],
        "work_summary": "E-Commerce Website",
        "max_budget": 24000,
        "max_days": 14,
        "provider": "mock",
        "sync": True,
    }).json()
    nid = res["view"]["neg_id"]
    assert cl.post(f"/api/v2/negotiations/{nid}/approve-deal", json={"approved": True}).status_code == 200
    app_fl = fl.post(f"/api/v2/negotiations/{nid}/approve-deal", json={"approved": True}).json()
    pid = app_fl["project_id"]

    # Unauthorized agreement access -> 403
    assert stranger.get(f"/api/marketplace/projects/{pid}/agreement").status_code == 403

    agr1 = cl.get(f"/api/marketplace/projects/{pid}/agreement").json()["agreement"]
    orig_price = agr1["content"]["final_amount_inr"]

    # Client signs v1, then creates payment order on v1 (not yet both signed -> 409)
    assert cl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Agr Client", "consent": True, "version": 1,
    }).status_code == 200
    assert cl.post(f"/api/marketplace/projects/{pid}/payment/order").status_code == 409

    # Freelancer proposes v2 (23000, 16 days, 30 days support)
    rev2 = fl.post(f"/api/marketplace/projects/{pid}/agreement/revise", json={
        "base_version": 1,
        "final_amount_inr": 23000,
        "delivery_deadline": "16 days",
        "support_period": "30 days post-delivery",
    })
    assert rev2.status_code == 200, rev2.text
    agr2 = rev2.json()["agreement"]
    assert agr2["version"] == 2 and agr2["status"] == "pending_approval"
    assert len(agr2["signatures"]) == 0
    # Project agreed_price NOT overwritten before client approves v2!
    assert rev2.json()["project"]["agreed_price"] == orig_price

    # Signing v2 blocked while pending_approval
    assert cl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Agr Client", "consent": True, "version": 2,
    }).status_code == 409

    # Client rejects v2 -> preserves v1 as last accepted
    rej = cl.post(f"/api/marketplace/projects/{pid}/agreement/reject", json={"version": 2, "reason": "Keep 22500"})
    assert rej.status_code == 200
    assert rej.json()["last_accepted_agreement"]["version"] == 1

    # Stale base_version=1 when latest is 2 -> 409 Conflict
    assert fl.post(f"/api/marketplace/projects/{pid}/agreement/revise", json={
        "base_version": 1, "final_amount_inr": 22500,
    }).status_code == 409

    # Client proposes counter-revision v3 -> freelancer approves -> both sign -> PDF reflects v3 -> sandbox payment
    rev3 = cl.post(f"/api/marketplace/projects/{pid}/agreement/revise", json={
        "base_version": 2,
        "final_amount_inr": 22500,
        "delivery_deadline": "15 days",
        "support_period": "21 days post-delivery",
    })
    assert rev3.status_code == 200
    assert fl.post(f"/api/marketplace/projects/{pid}/agreement/approve", json={"version": 3}).status_code == 200

    assert cl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Agr Client", "consent": True, "version": 3,
    }).status_code == 200
    assert fl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Agr Freelancer", "consent": True, "version": 3,
    }).status_code == 200

    pdf_bytes = cl.get(f"/api/marketplace/projects/{pid}/agreement.pdf").content
    assert pdf_bytes.startswith(b"%PDF-")

    # Create payment order for v3, then revise to v4 -> completing v3's payment order MUST return 409!
    ord3 = cl.post(f"/api/marketplace/projects/{pid}/payment/order")
    assert ord3.status_code == 200

    assert fl.post(f"/api/marketplace/projects/{pid}/agreement/revise", json={
        "base_version": 3, "support_period": "30 days post-delivery",
    }).status_code == 200
    stale_pay = cl.post(f"/api/marketplace/projects/{pid}/payment/sandbox-complete")
    assert stale_pay.status_code == 409


def test_human_intervention_and_concurrency():
    fl, _ = _new_user("freelancer", "Int Freelancer")
    cl, _ = _new_user("client", "Int Client")
    stranger, _ = _new_user("client", "Int Stranger")
    svc = _setup_service(fl, listed=26000, floor=20000, days=10)

    r = cl.post("/api/v2/negotiations", json={
        "service_id": svc["id"],
        "work_summary": "Web Portal",
        "max_budget": 18000,
        "max_days": 14,
        "target_units": 10,
        "min_units": 7,
        "revisions": 2,
        "support_days": 7,
        "priority": "scope",
        "provider": "mock",
        "sync": True,
    })
    assert r.status_code == 200, r.text
    nid = r.json()["neg_id"]
    assert r.json()["status"] == "WAITING_FOR_CLIENT"

    # Unauthorized third party -> 403
    assert stranger.post(f"/api/v2/negotiations/{nid}/intervene", json={"max_budget": 25000}).status_code == 403

    # Unsupported free-text without structured edits -> 422
    assert cl.post(f"/api/v2/negotiations/{nid}/intervene", json={
        "instruction_text": "Make the website purple with unicorns"
    }).status_code == 422

    # Client pauses and updates budget + priority cleanly
    assert cl.post(f"/api/v2/negotiations/{nid}/pause").status_code == 200
    iv = cl.post(f"/api/v2/negotiations/{nid}/intervene", json={
        "max_budget": 23500,
        "priority": "price",
        "instruction_text": "Do not increase my budget. Try reducing optional pages.",
        "sync": True,
    })
    assert iv.status_code == 200, iv.text
    iv_view = iv.json()
    assert iv_view["instruction_revision"] >= 2
    assert iv_view["your_private_bounds"]["max_budget"] == 23500

    # Opponent never sees client's private budget or instruction in freelancer's view
    fl_view = fl.get(f"/api/v2/negotiations/{nid}").json()
    assert "max_budget" not in fl_view["your_private_bounds"]
    assert "23500" not in json.dumps(fl_view["your_private_bounds"])
