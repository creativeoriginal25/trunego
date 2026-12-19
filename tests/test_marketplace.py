"""End-to-end tests for TruWork freelance marketplace, e-agreements, and Razorpay sandbox."""
import hashlib
import hmac
import json
import time
import uuid

from fastapi.testclient import TestClient

import tests  # noqa: F401 - sets DB_PATH=:memory: and TURN_PACE_SECONDS=0
from app import payments
from app.main import _RATE_BUCKETS, app


def _new_user(role: str, name: str) -> TestClient:
    _RATE_BUCKETS.clear()
    c = TestClient(app)
    email = f"{role}_{uuid.uuid4().hex[:8]}@example.com"
    assert c.post("/api/auth/signup", json={"email": email, "name": name, "password": "strong-password-1"}).status_code == 200
    assert c.post("/api/marketplace/profile", json={"role": role, "headline": f"{role} pro"}).status_code == 200
    return c


def _wait_room_done(client: TestClient, code: str, token: str, timeout: float = 15.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        v = client.get(f"/api/rooms/{code}", headers={"X-Player-Token": token}).json()
        if v["status"] == "finished":
            return v
        time.sleep(0.05)
    raise AssertionError("TruNego room did not finish in time")


def test_marketplace_page_and_seed_services():
    c = TestClient(app)
    assert c.get("/marketplace").status_code == 200
    svcs = c.get("/api/marketplace/services").json()["services"]
    assert len(svcs) >= 6
    assert c.get("/api/marketplace/services?category=web-dev").json()["services"]


def test_role_enforcement():
    client = _new_user("client", "Client One")
    freelancer = _new_user("freelancer", "Freelancer One")

    # Client cannot publish a service
    r = client.post("/api/marketplace/services", json={
        "title": "Should Fail", "category": "web-dev", "description": "Not allowed for client role.",
        "base_price": 10000, "delivery_days": 5,
    })
    assert r.status_code == 403

    # Freelancer publishes a service, but cannot initiate negotiation as a client
    s = freelancer.post("/api/marketplace/services", json={
        "title": "FastAPI Backend API", "category": "web-dev", "description": "Complete FastAPI service with tests.",
        "base_price": 20000, "delivery_days": 7, "revisions": 3, "support_days": 14,
    })
    assert s.status_code == 200
    sid = s.json()["service"]["id"]
    assert freelancer.post(f"/api/marketplace/services/{sid}/negotiate", json={}).status_code == 403


def test_full_end_to_end_marketplace_negotiation_agreement_and_payment():
    client = _new_user("client", "Ananya Client")
    freelancer = _new_user("freelancer", "Rohan Freelancer")
    intruder = _new_user("client", "Intruder User")

    # 1. Freelancer publishes service
    svc = freelancer.post("/api/marketplace/services", json={
        "title": "Custom SaaS Dashboard", "category": "web-dev",
        "description": "Full-stack React + FastAPI dashboard with auth and analytics.",
        "base_price": 30000, "delivery_days": 10, "revisions": 3, "support_days": 14,
        "deliverables": ["Frontend", "Backend", "Tests"],
    }).json()["service"]

    # 2. Client initiates TruNego negotiation
    neg = client.post(f"/api/marketplace/services/{svc['id']}/negotiate", json={"provider": "mock"}).json()
    pid, code, c_tok = neg["project"]["id"], neg["room_code"], neg["room_token"]

    # 3. Freelancer joins from another client
    joined = freelancer.post(f"/api/marketplace/projects/{pid}/join-negotiation").json()
    f_tok = joined["room_token"]

    # 4. Both submit private requirements (client max 26000, freelancer min 22000)
    assert client.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": c_tok}, json={
        "mode": "ai", "limit": 26000, "persona": "friendly", "ready": True,
        "brief": {"terms": {"Scope": {"want": "Dashboard + API", "priority": "must"}}},
    }).status_code == 200
    assert freelancer.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": f_tok}, json={
        "mode": "ai", "limit": 22000, "persona": "friendly", "ready": True,
        "brief": {"terms": {"Delivery deadline": {"want": "10 days", "priority": "important"}}},
    }).status_code == 200

    _wait_room_done(client, code, c_tok)
    synced = client.post(f"/api/marketplace/projects/{pid}/sync").json()["project"]
    assert synced["status"] == "negotiation_completed"
    assert synced["negotiation_outcome"] == "deal"
    assert 22000 <= synced["agreed_price"] <= 26000

    # Confidential limits must NOT be disclosed in marketplace fairness_summary
    fair_text = json.dumps(synced["fairness_summary"])
    assert "26000" not in fair_text and "22000" not in fair_text
    assert "nash_point" not in synced["fairness_summary"]
    assert "low" not in synced["fairness_summary"]

    # 5. Mutual deal approval -> E-Agreement generated
    r1 = client.post(f"/api/marketplace/projects/{pid}/approve-deal", json={"approved": True}).json()["project"]
    assert r1["status"] == "negotiation_completed"  # still waiting on freelancer
    r2 = freelancer.post(f"/api/marketplace/projects/{pid}/approve-deal", json={"approved": True}).json()["project"]
    assert r2["status"] == "agreement_generated"
    agr = r2["agreement"]
    assert agr["version"] == 1 and agr["status"] == "pending_signatures"

    # Payment is blocked before both parties sign
    assert client.post(f"/api/marketplace/projects/{pid}/payment/order").status_code == 409

    # 6. Agreement signing + consent validation + PDF
    assert client.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Ananya Client", "consent": False, "version": 1,
    }).status_code == 422
    assert client.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Ananya Client", "consent": True, "version": 1,
    }).status_code == 200
    signed = freelancer.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={
        "typed_name": "Rohan Freelancer", "consent": True, "version": 1,
    }).json()
    assert signed["agreement"]["status"] == "signed"
    assert signed["project"]["status"] == "agreement_signed"

    pdf_resp = client.get(f"/api/marketplace/projects/{pid}/agreement.pdf")
    assert pdf_resp.status_code == 200 and pdf_resp.content.startswith(b"%PDF")

    # Intruder cannot access project, agreement, or PDF
    assert intruder.get(f"/api/marketplace/projects/{pid}").status_code == 403
    assert intruder.get(f"/api/marketplace/projects/{pid}/agreement.pdf").status_code == 403

    # 7. Payment order -> invalid signature -> cancel -> valid verify -> duplicate webhook idempotency
    order = client.post(f"/api/marketplace/projects/{pid}/payment/order").json()
    assert order["amount_paise"] == int(round(synced["agreed_price"] * 100))
    assert order["currency"] == "INR" and order["sandbox"] is True

    # Invalid signature rejected
    bad_verify = client.post(f"/api/marketplace/projects/{pid}/payment/verify", json={
        "razorpay_order_id": order["order_id"],
        "razorpay_payment_id": "pay_fake_123",
        "razorpay_signature": "bad-signature-value",
    })
    assert bad_verify.status_code == 400

    # Cancelled payment recorded cleanly
    cancelled = client.post(f"/api/marketplace/projects/{pid}/payment/fail", json={
        "order_id": order["order_id"], "reason": "cancelled",
    }).json()["project"]
    assert cancelled["status"] == "payment_cancelled"

    # Fresh order + valid HMAC signature verification
    order2 = client.post(f"/api/marketplace/projects/{pid}/payment/order").json()
    pay_id = "pay_test_valid_001"
    valid_sig = payments.sign_payload(order2["order_id"], pay_id)
    verified = client.post(f"/api/marketplace/projects/{pid}/payment/verify", json={
        "razorpay_order_id": order2["order_id"],
        "razorpay_payment_id": pay_id,
        "razorpay_signature": valid_sig,
    }).json()
    assert verified["project"]["status"] == "project_confirmed"

    # Receipt available
    receipt = client.get(f"/api/marketplace/projects/{pid}/receipt").json()
    assert receipt["status"] == "paid" and receipt["sandbox"] is True

    # Webhook signature validation + duplicate event idempotency
    wh_body = json.dumps({"id": "evt_1001", "event": "payment.captured", "payload": {"payment": {"entity": {
        "id": pay_id, "order_id": order2["order_id"], "amount": order2["amount_paise"], "currency": "INR",
    }}}}).encode()
    assert client.post("/api/marketplace/webhooks/razorpay", content=wh_body,
                       headers={"X-Razorpay-Signature": "wrong"}).status_code == 400
    wh_sig = hmac.new(payments._webhook_secret().encode(), wh_body, hashlib.sha256).hexdigest()
    assert client.post("/api/marketplace/webhooks/razorpay", content=wh_body,
                       headers={"X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_1001"}).json()["duplicate"] is False
    assert client.post("/api/marketplace/webhooks/razorpay", content=wh_body,
                       headers={"X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_1001"}).json()["duplicate"] is True

    # Both dashboards reflect project_confirmed & never leak other party's room token
    c_dash = client.get("/api/marketplace/projects").json()["projects"]
    f_dash = freelancer.get("/api/marketplace/projects").json()["projects"]
    assert any(p["id"] == pid and p["status"] == "project_confirmed" and p["your_room_token"] == c_tok for p in c_dash)
    assert any(p["id"] == pid and p["status"] == "project_confirmed" and p["your_room_token"] == f_tok for p in f_dash)


def test_agreement_revision_requires_fresh_signatures():
    client = _new_user("client", "Client Rev")
    freelancer = _new_user("freelancer", "Freelancer Rev")
    svc = freelancer.post("/api/marketplace/services", json={
        "title": "Logo Design", "category": "graphic-design", "description": "Custom vector logo package.",
        "base_price": 8000, "delivery_days": 4,
    }).json()["service"]
    neg = client.post(f"/api/marketplace/services/{svc['id']}/negotiate", json={"provider": "mock"}).json()
    pid, code, c_tok = neg["project"]["id"], neg["room_code"], neg["room_token"]
    f_tok = freelancer.post(f"/api/marketplace/projects/{pid}/join-negotiation").json()["room_token"]
    client.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": c_tok}, json={"mode": "ai", "limit": 8000, "ready": True})
    freelancer.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": f_tok}, json={"mode": "ai", "limit": 6000, "ready": True})
    _wait_room_done(client, code, c_tok)
    client.post(f"/api/marketplace/projects/{pid}/sync")
    client.post(f"/api/marketplace/projects/{pid}/approve-deal", json={"approved": True})
    freelancer.post(f"/api/marketplace/projects/{pid}/approve-deal", json={"approved": True})

    # Client signs v1, then freelancer proposes v2 -> awaits mutual approval first, then fresh signatures
    client.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "Client Rev", "consent": True, "version": 1})
    rev = freelancer.post(f"/api/marketplace/projects/{pid}/agreement/revise", json={"terms": {"Revisions": "5 rounds"}}).json()
    assert rev["agreement"]["version"] == 2
    assert rev["agreement"]["signatures"] == []
    assert rev["agreement"]["status"] == "pending_approval"
    app_c = client.post(f"/api/marketplace/projects/{pid}/agreement/approve", json={"version": 2}).json()
    assert app_c["agreement"]["status"] == "pending_signatures"
    assert app_c["agreement"]["signatures"] == []


def test_two_sessions_private_brief_role_mapping_and_auto_start():
    client = _new_user("client", "Client Session")
    freelancer = _new_user("freelancer", "Freelancer Session")
    svc = freelancer.post("/api/marketplace/services", json={
        "title": "Web Portal MVP", "category": "web-dev",
        "description": "Full-stack web portal with TruNego integration.",
        "base_price": 25000, "delivery_days": 10, "revisions": 3, "support_days": 14,
    }).json()["service"]

    neg = client.post(f"/api/marketplace/services/{svc['id']}/negotiate", json={"provider": "mock"}).json()
    pid, code, c_tok = neg["project"]["id"], neg["room_code"], neg["room_token"]
    assert neg["project"]["your_role"] == "client" and neg["project"]["room_role"] == "buyer"

    joined = freelancer.post(f"/api/marketplace/projects/{pid}/join-negotiation").json()
    f_tok = joined["room_token"]
    assert joined["room_role"] == "seller" and joined["project"]["room_role"] == "seller"
    assert c_tok != f_tok

    # Verify X-Player-Token maps to buyer for client and seller for freelancer
    assert client.get(f"/api/rooms/{code}", headers={"X-Player-Token": c_tok}).json()["you"]["role"] == "buyer"
    assert freelancer.get(f"/api/rooms/{code}", headers={"X-Player-Token": f_tok}).json()["you"]["role"] == "seller"

    # Buyer max validation and seller min validation enforced separately
    assert client.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": c_tok}, json={
        "mode": "ai", "limit": 26000, "ready": True, "brief": {"opening": 27000},
    }).status_code == 422
    assert freelancer.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": f_tok}, json={
        "mode": "ai", "limit": 22000, "ready": True, "brief": {"opening": 21000},
    }).status_code == 422

    # Submit exact test values -> negotiation starts automatically when both are ready
    r_client = client.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": c_tok}, json={
        "mode": "ai", "limit": 26000, "persona": "friendly", "ready": True,
        "brief": {"opening": 20000, "target": 23000},
    })
    assert r_client.status_code == 200 and r_client.json()["status"] == "lobby"

    r_free = freelancer.post(f"/api/rooms/{code}/setup", headers={"X-Player-Token": f_tok}, json={
        "mode": "ai", "limit": 22000, "persona": "friendly", "ready": True,
        "brief": {"opening": 25000, "target": 24500},
    })
    assert r_free.status_code == 200 and r_free.json()["status"] in ("running", "finished")

    done = _wait_room_done(client, code, c_tok)
    assert done["status"] == "finished"
    synced = client.post(f"/api/marketplace/projects/{pid}/sync").json()["project"]
    assert synced["status"] == "negotiation_completed"
    assert synced["negotiation_outcome"] == "deal"
    assert 22000 <= synced["agreed_price"] <= 26000
    # Verify coarse privacy-safe fairness summary
    fs = synced["fairness_summary"]
    assert fs["fairness_band"] in ("High balance", "Moderate balance", "Asymmetric", "Not applicable")
    for forbidden in ("fairness_score", "nash_point", "distance_from_nash", "buyer_share_pct", "seller_share_pct", "zopa", "briefs"):
        assert forbidden not in fs


def test_hard_numerical_constraints_guardrails_and_incompatible_no_deal():
    from app import graph
    from app.agents.negotiator import TurnContext, plan_target
    from app.guardrails import check_turn
    from app.schemas import AgentTurn, NegotiationConfig

    # Guardrail blocks offer or accept violating max_delivery_days / min_revisions / must term
    brief = {
        "max_delivery_days": 7,
        "min_revisions": 3,
        "min_support_days": 14,
        "terms": {"Scope": {"want": "Full stack", "priority": "must"}},
    }
    bad_offer = AgentTurn(
        action="offer", offer=24000, message="Offering 12 days and 1 revision.",
        terms={"Delivery deadline": "12 days", "Revisions": "1 revision", "Support period": "7 days", "Scope": "Frontend only"},
    )
    violations = check_turn(bad_offer, "buyer", 26000, None, None, brief=brief)
    assert sum(1 for v in violations if v.startswith("CONSTRAINT_BREACH")) == 4

    # Incompatible hard constraints -> legitimate deadlock/no_deal, never violates either constraint
    cfg = NegotiationConfig(
        provider="mock",
        buyer_limit=26000,
        seller_limit=22000,
        max_rounds=6,
        terms=["Delivery deadline", "Revisions"],
        buyer_brief={
            "max_delivery_days": 5,
            "terms": {"Delivery deadline": {"want": "5 days", "priority": "must"}},
        },
        seller_brief={
            "terms": {"Delivery deadline": {"want": "14 days", "priority": "must"}},
        },
    ).model_dump()
    res = graph.run_to_end(cfg)
    assert res["status"] in ("deadlock", "no_deal")

    # Dynamic concession adapts when opponent concedes vs stalls, bounded by limit
    ctx_concede = TurnContext(
        role="buyer", item="App", limit=26000, persona="friendly", round=4, max_rounds=6,
        transcript=[
            {"role": "buyer", "offer": 20000},
            {"role": "seller", "offer": 26000},
            {"role": "buyer", "offer": 21500},
            {"role": "seller", "offer": 24000},
        ],
        own_last=21500, opp_last=24000, brief={"opening": 20000},
    )
    ctx_stall = TurnContext(
        role="buyer", item="App", limit=26000, persona="friendly", round=4, max_rounds=6,
        transcript=[
            {"role": "buyer", "offer": 20000},
            {"role": "seller", "offer": 26000},
            {"role": "buyer", "offer": 21500},
            {"role": "seller", "offer": 26000},
        ],
        own_last=21500, opp_last=26000, brief={"opening": 20000},
    )
    t_concede = plan_target(ctx_concede)
    t_stall = plan_target(ctx_stall)
    assert 21500 <= t_stall <= t_concede <= 26000


def test_marketplace_shows_functional_timeline_and_no_robotic_arena():
    c = TestClient(app)
    html = c.get("/marketplace").text
    assert "/static/arena.html" not in html
    assert "Client AI Agent" in html and "Freelancer AI Agent" in html


def test_role_navigation_isolation_and_service_ownership():
    client = _new_user("client", "Client Session")
    freelancer = _new_user("freelancer", "Freelancer Session")
    other_fl = _new_user("freelancer", "Other Freelancer")

    # Separate sessions retain their own roles across refresh (/api/marketplace/me)
    assert client.get("/api/marketplace/me").json()["profile"]["role"] == "client"
    assert freelancer.get("/api/marketplace/me").json()["profile"]["role"] == "freelancer"
    assert TestClient(app).get("/api/marketplace/me").json() == {"user": None, "profile": None}

    # Freelancer publishes & manages own service; client & other freelancer cannot
    svc = freelancer.post("/api/marketplace/services", json={
        "title": "Role Guarded Service", "category": "web-dev",
        "description": "Service for role authorization test.",
        "base_price": 24000, "delivery_days": 7, "revisions": 2, "support_days": 7,
    }).json()["service"]
    sid = svc["id"]

    pol = {"unit": "pages", "policy": {"quote": 24000, "floor": 19000, "units": 10, "days": 7, "revisions": 2, "support": 7, "credit": 1000, "extension": 500}}
    assert client.put(f"/api/freelance/policy/{sid}", json=pol).status_code == 403
    assert other_fl.put(f"/api/freelance/policy/{sid}", json=pol).status_code == 403
    assert freelancer.put(f"/api/freelance/policy/{sid}", json=pol).status_code == 200
    assert client.delete(f"/api/marketplace/services/{sid}").status_code == 403
    assert other_fl.delete(f"/api/marketplace/services/{sid}").status_code == 404
    assert freelancer.delete(f"/api/marketplace/services/{sid}").status_code == 200

    # UI script enforces role-based navigation and dashboard guards
    js = client.get("/static/marketplace.js").text
    assert "applyRoleUI" in js
    assert "Freelancer Dashboard is restricted to Freelancer accounts." in js
    assert "Client Dashboard is restricted to Client accounts." in js
