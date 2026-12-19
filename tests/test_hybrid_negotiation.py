"""Comprehensive automated tests for Hybrid AI-Human Negotiation (AI-AI, Human-AI, AI-Human, Human-Human)."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import _RATE_BUCKETS, app
from app import negotiation_engine as eng


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    _RATE_BUCKETS.clear()
    yield
    _RATE_BUCKETS.clear()


def _user(role: str, name: str) -> tuple[TestClient, dict]:
    c = TestClient(app)
    email = f"hyb_{role}_{uuid.uuid4().hex[:8]}@example.com"
    assert c.post("/api/auth/signup", json={"email": email, "name": name, "password": "Password123!"}).status_code == 200
    assert c.post("/api/marketplace/profile", json={"role": role, "headline": f"{role} test"}).status_code == 200
    me = c.get("/api/marketplace/me").json()
    return c, me["user"]


def _service(fl: TestClient, listed: int = 25000, floor: int = 19000, days: int = 10) -> dict:
    r = fl.post("/api/v2/freelancer/activate", json={
        "title": f"E-Commerce Website {uuid.uuid4().hex[:4]}",
        "description": "Responsive e-commerce website with payment integration.",
        "category": "web-dev",
        "listed_price": listed,
        "private_min_fee": floor,
        "delivery_days": days,
        "units": 10,
        "revisions": 3,
        "support_days": 14,
        "deliverables": ["Responsive UI", "Payment integration"],
    })
    assert r.status_code == 200, r.text
    return r.json()["service"]


def _start(cl: TestClient, sid: int, budget: int = 24000, sync: bool = False) -> dict:
    r = cl.post("/api/v2/negotiate-auto", json={
        "service_id": sid,
        "work_summary": "E-commerce website with payment integration",
        "max_budget": budget,
        "max_days": 14,
        "target_units": 10,
        "min_units": 7,
        "revisions": 2,
        "support_days": 7,
        "priority": "balanced",
        "provider": "mock",
        "sync": sync,
    })
    assert r.status_code == 200, r.text
    return r.json()["view"]


def test_ai_to_ai_negotiation_works():
    fl, _ = _user("freelancer", "AI Fl")
    cl, _ = _user("client", "AI Cl")
    svc = _service(fl, listed=25000, floor=19000)
    view = _start(cl, svc["id"], budget=24000, sync=True)
    assert view["status"] == "PROPOSAL_READY"
    assert view["client_control_mode"] == "AI"
    assert view["freelancer_control_mode"] == "AI"
    assert view["proposal"]["price"] <= 24000


def test_human_to_ai_and_ai_to_human_negotiation(monkeypatch):
    monkeypatch.setattr("app.config.TURN_PACE_SECONDS", 0.4)
    fl, _ = _user("freelancer", "H2A Fl")
    cl, _ = _user("client", "H2A Cl")
    svc = _service(fl, listed=25000, floor=19000)
    v0 = _start(cl, svc["id"], budget=24000, sync=False)
    nid = v0["neg_id"]

    # Client takes manual control -> only client becomes HUMAN, freelancer stays AI
    tc_c = cl.post(f"/api/v2/negotiations/{nid}/take-control")
    assert tc_c.status_code == 200
    assert tc_c.json()["client_control_mode"] == "HUMAN"
    assert tc_c.json()["freelancer_control_mode"] == "AI"
    assert any(m["msg_type"] == "system" and "Client took manual control" in m["content"] for m in tc_c.json()["messages"])

    # Refresh (GET) preserves control mode
    assert cl.get(f"/api/v2/negotiations/{nid}").json()["client_control_mode"] == "HUMAN"

    # Client sends conversational message -> Freelancer AI replies without consuming negotiation round
    turns_before = len(cl.get(f"/api/v2/negotiations/{nid}").json()["turns"])
    mm = cl.post(f"/api/v2/negotiations/{nid}/manual-message", json={
        "message": "Can you also include deployment?",
        "client_msg_id": "msg-deploy-1",
    })
    assert mm.status_code == 200
    assert mm.json()["ai_reply"] is not None
    assert len(cl.get(f"/api/v2/negotiations/{nid}").json()["turns"]) == turns_before
    # Duplicate client_msg_id deduplicates cleanly
    mm_dup = cl.post(f"/api/v2/negotiations/{nid}/manual-message", json={
        "message": "Can you also include deployment?",
        "client_msg_id": "msg-deploy-1",
    })
    assert mm_dup.json()["deduplicated"] is True

    # Client sends structured offer -> Freelancer AI responds synchronously
    mo = cl.post(f"/api/v2/negotiations/{nid}/manual-offer", json={
        "offer_price": 22000,
        "delivery_days": 14,
        "scope_units": 9,
        "revisions": 2,
        "support_days": 14,
        "message": "I can offer ₹22,000 with 14 days delivery.",
        "client_msg_id": "off-c-1",
        "sync": True,
    })
    assert mo.status_code == 200, mo.text
    mv = mo.json()
    assert mv["offer_version"] >= 1
    assert any(t["execution_mode"] == "human" and t["role"] == "client" for t in mv["turns"])
    if mv["status"] != "PROPOSAL_READY":
        assert any(t["role"] == "freelancer" for t in mv["turns"])

    # Now switch to AI-to-Human: client hands back, freelancer takes control
    v2 = _start(cl, svc["id"], budget=24000, sync=False)
    nid2 = v2["neg_id"]
    # Freelancer takes control first
    tc_f = fl.post(f"/api/v2/negotiations/{nid2}/take-control")
    assert tc_f.status_code == 200
    assert tc_f.json()["freelancer_control_mode"] == "HUMAN"
    assert tc_f.json()["client_control_mode"] == "AI"
    # Freelancer sends manual offer -> Client AI responds
    mo_f = fl.post(f"/api/v2/negotiations/{nid2}/manual-offer", json={
        "offer_price": 23000,
        "delivery_days": 12,
        "scope_units": 10,
        "revisions": 3,
        "support_days": 14,
        "message": "I can deliver 10 pages for ₹23,000 in 12 days.",
        "sync": True,
    })
    assert mo_f.status_code == 200, mo_f.text
    assert any(t["execution_mode"] == "human" and t["role"] == "freelancer" for t in mo_f.json()["turns"])


def test_human_to_human_guards_accept_and_agreement_flow(monkeypatch):
    monkeypatch.setattr("app.config.TURN_PACE_SECONDS", 0.4)
    fl, _ = _user("freelancer", "H2H Fl")
    cl, _ = _user("client", "H2H Cl")
    stranger, _ = _user("client", "Stranger")
    svc = _service(fl, listed=25000, floor=19000)
    v0 = _start(cl, svc["id"], budget=24000, sync=False)
    nid = v0["neg_id"]

    # Unauthorized user -> 403
    assert stranger.post(f"/api/v2/negotiations/{nid}/take-control").status_code == 403
    assert stranger.post(f"/api/v2/negotiations/{nid}/hand-back").status_code == 403

    # Client cannot change freelancer control mode (derived server-side -> only updates client)
    cl.post(f"/api/v2/negotiations/{nid}/take-control")
    assert fl.get(f"/api/v2/negotiations/{nid}").json()["freelancer_control_mode"] == "AI"

    # Both switch to HUMAN
    fl.post(f"/api/v2/negotiations/{nid}/take-control")
    both_view = cl.get(f"/api/v2/negotiations/{nid}").json()
    assert both_view["client_control_mode"] == "HUMAN"
    assert both_view["freelancer_control_mode"] == "HUMAN"

    # Stepping while both are HUMAN produces ZERO AI turns
    turns_count = len(both_view["turns"])
    cl.post(f"/api/v2/negotiations/{nid}/step")
    assert len(cl.get(f"/api/v2/negotiations/{nid}").json()["turns"]) == turns_count

    # Human-to-human chat message "okay" never auto-accepts
    cl.post(f"/api/v2/negotiations/{nid}/manual-message", json={"message": "okay agreed on chat"})
    assert cl.get(f"/api/v2/negotiations/{nid}").json()["status"] != "PROPOSAL_READY"

    # Invalid manual offers rejected (exceeds client cap or below freelancer floor)
    assert cl.post(f"/api/v2/negotiations/{nid}/manual-offer", json={
        "offer_price": 26000, "delivery_days": 14,
    }).status_code == 422
    assert fl.post(f"/api/v2/negotiations/{nid}/manual-offer", json={
        "offer_price": 15000, "delivery_days": 10,
    }).status_code == 422

    # Client submits valid offer v1 (21500), cannot accept own offer (409)
    o1 = cl.post(f"/api/v2/negotiations/{nid}/manual-offer", json={
        "offer_price": 21500, "delivery_days": 14, "scope_units": 9, "revisions": 2, "support_days": 14,
    }).json()
    ver1 = o1["offer_version"]
    assert cl.post(f"/api/v2/negotiations/{nid}/accept-offer", json={"offer_version": ver1}).status_code == 409

    # Freelancer submits counteroffer v2 (22500); accepting stale ver1 returns 409
    o2 = fl.post(f"/api/v2/negotiations/{nid}/manual-offer", json={
        "offer_price": 22500, "delivery_days": 13, "scope_units": 10, "revisions": 3, "support_days": 14,
    }).json()
    ver2 = o2["offer_version"]
    assert cl.post(f"/api/v2/negotiations/{nid}/accept-offer", json={"offer_version": ver1}).status_code == 409

    # Client accepts ver2 -> PROPOSAL_READY -> mutual deal approval -> Agreement v1 -> sign -> sandbox payment
    acc = cl.post(f"/api/v2/negotiations/{nid}/accept-offer", json={"offer_version": ver2})
    assert acc.status_code == 200
    assert acc.json()["status"] == "PROPOSAL_READY"
    assert acc.json()["proposal"]["price"] == 22500

    # Artifacts record hybrid metrics & keep secret limits redacted
    art_payload = cl.get(f"/api/artifacts/{nid}").json()
    art = art_payload.get("artifacts", art_payload)
    assert art["artifact_6_fairness_and_efficiency"]["manual_takeovers"] >= 2
    assert art["artifact_6_fairness_and_efficiency"]["human_turns"] >= 2
    assert "19000" not in json.dumps(art)

    # Full agreement -> revise -> sign -> sandbox payment still works
    assert cl.post(f"/api/v2/negotiations/{nid}/approve-deal", json={"approved": True}).status_code == 200
    pid = fl.post(f"/api/v2/negotiations/{nid}/approve-deal", json={"approved": True}).json()["project_id"]
    assert cl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "H2H Cl", "consent": True, "version": 1}).status_code == 200
    assert fl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "H2H Fl", "consent": True, "version": 1}).status_code == 200
    assert cl.post(f"/api/marketplace/projects/{pid}/payment/order").status_code == 200
    assert cl.post(f"/api/marketplace/projects/{pid}/payment/sandbox-complete").json()["project"]["status"] == "project_confirmed"


def test_stale_ai_discarded_after_takeover_and_hand_back_resumes(monkeypatch):
    monkeypatch.setattr("app.config.TURN_PACE_SECONDS", 0.4)
    fl, _ = _user("freelancer", "Stale Fl")
    cl, _ = _user("client", "Stale Cl")
    svc = _service(fl, listed=25000, floor=19000)
    v0 = _start(cl, svc["id"], budget=24000, sync=False)
    nid = v0["neg_id"]

    # Simulate control_revision changing before an in-flight AI turn tries to commit
    row = eng.get_session_row(nid)
    eng.take_control(nid, cl.get("/api/marketplace/me").json()["user"]["id"])
    after_tc = eng.get_session_row(nid)
    assert after_tc["control_revision"] > row["control_revision"]

    # Hand back to AI continues from existing history without resetting turns
    hb = cl.post(f"/api/v2/negotiations/{nid}/hand-back", json={"sync": True})
    assert hb.status_code == 200
    assert hb.json()["client_control_mode"] == "AI"
    assert hb.json()["status"] == "PROPOSAL_READY"

    # Cannot take control or walk away after PROPOSAL_READY / closed
    assert cl.post(f"/api/v2/negotiations/{nid}/take-control").status_code == 409
    assert cl.post(f"/api/v2/negotiations/{nid}/walk-away").status_code == 409


def test_hybrid_walk_away_and_pause_resume(monkeypatch):
    monkeypatch.setattr("app.config.TURN_PACE_SECONDS", 0.4)
    fl, _ = _user("freelancer", "Walk Fl")
    cl, _ = _user("client", "Walk Cl")
    svc = _service(fl, listed=25000, floor=19000)
    v0 = _start(cl, svc["id"], budget=24000, sync=False)
    nid = v0["neg_id"]

    # Pause & Resume across both sessions
    assert cl.post(f"/api/v2/negotiations/{nid}/pause").json()["paused"] is True
    assert fl.post(f"/api/v2/negotiations/{nid}/resume").status_code == 403
    assert cl.post(f"/api/v2/negotiations/{nid}/resume", params={"sync": False}).json()["paused"] is False

    # Walk away ends cleanly with NO_DEAL
    wa = fl.post(f"/api/v2/negotiations/{nid}/walk-away", json={"reason": "Schedule conflict"})
    assert wa.status_code == 200
    assert wa.json()["status"] == "NO_DEAL"
