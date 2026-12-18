"""Automated tests for TruNego v2 resumable engine, 3-step UX, HITL, capacity, and 8 artifacts."""
import json
import uuid

from fastapi.testclient import TestClient

import tests  # noqa: F401 - forces offline mock, TURN_PACE_SECONDS=0, :memory: DB
from app import negotiation_engine as eng
from app.main import _RATE_BUCKETS, app


def _user(role: str, name: str) -> TestClient:
    _RATE_BUCKETS.clear()
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={
        "email": f"{role}_{uuid.uuid4().hex[:8]}@example.com",
        "name": name,
        "password": "strong-password-1",
    })
    assert r.status_code == 200, r.text
    assert c.post("/api/marketplace/profile", json={"role": role, "headline": f"{role} pro"}).status_code == 200
    return c


def _publish(freelancer: TestClient, title: str, price: int, days: int = 10, floor: int = 18000, capacity: int = 2) -> int:
    s = freelancer.post("/api/marketplace/services", json={
        "title": title,
        "category": "web-dev",
        "description": "Responsive web application with modern backend and tests.",
        "base_price": price,
        "delivery_days": days,
        "revisions": 2,
        "support_days": 14,
    })
    assert s.status_code == 200, s.text
    sid = s.json()["service"]["id"]
    p = freelancer.put(f"/api/v2/services/{sid}/policy", json={
        "unit": "pages",
        "quote": price,
        "floor": floor,
        "units": 10,
        "days": days,
        "revisions": 2,
        "support": 14,
        "credit": 1000,
        "extension": 500,
        "capacity": capacity,
        "enabled": True,
    })
    assert p.status_code == 200, p.text
    return sid


def test_nl_brief_extraction_and_spoken_numbers():
    c = _user("client", "Alice")
    r = c.post("/api/v2/brief/extract", json={
        "text": "I need a 10-page e-commerce website under ₹21,000 in 14 days. Minimum 7 pages acceptable, payment gateway compulsory.",
        "use_llm": False,
    })
    assert r.status_code == 200
    ex = r.json()["extracted"]
    assert ex["max_budget"] == 21000
    assert ex["max_days"] == 14
    assert ex["target_units"] == 10
    assert ex["min_units"] == 7
    assert any("payment" in item.lower() for item in ex["mandatory_deliverables"])

    r2 = c.post("/api/v2/brief/extract", json={"text": "website for twenty-five thousand within 10 days", "use_llm": False})
    assert r2.json()["extracted"]["max_budget"] == 25000

    r3 = c.post("/api/v2/brief/extract", json={"text": "app under 25 000", "use_llm": False})
    assert r3.json()["extracted"]["max_budget"] == 25000


def test_policy_enable_suspend_revoke_and_privacy():
    fl = _user("freelancer", "Bob")
    cl = _user("client", "Carol")
    sid = _publish(fl, "Policy Test Web App", 25000, floor=19000)

    # Non-owner cannot inspect private policy floor
    assert cl.get(f"/api/v2/services/{sid}/policy").status_code == 403
    assert fl.get(f"/api/v2/services/{sid}/policy").json()["policy"]["floor"] == 19000

    # Suspend & re-enable preserves saved floor
    s = fl.post(f"/api/v2/services/{sid}/policy/status?action=suspend")
    assert s.status_code == 200 and s.json()["status"] == "suspended" and not s.json()["enabled"]
    e = fl.post(f"/api/v2/services/{sid}/policy/status?action=enable")
    assert e.status_code == 200 and e.json()["enabled"]
    assert fl.get(f"/api/v2/services/{sid}/policy").json()["policy"]["floor"] == 19000

    # Revoke
    rv = fl.post(f"/api/v2/services/{sid}/policy/status?action=revoke")
    assert rv.status_code == 200 and rv.json()["status"] == "revoked"


def test_resumable_1to1_negotiation_privacy_and_artifacts():
    fl = _user("freelancer", "Dev Bob")
    cl = _user("client", "Client Alice")
    intruder = _user("client", "Intruder")
    sid = _publish(fl, "10-Page SaaS Website", 25000, days=10, floor=19000)

    res = cl.post("/api/v2/negotiations", json={
        "service_id": sid,
        "work_summary": "Responsive SaaS website",
        "max_budget": 21500,
        "max_days": 14,
        "target_units": 10,
        "min_units": 7,
        "revisions": 2,
        "support_days": 14,
        "priority": "scope",
        "sync": True,
    })
    assert res.status_code == 200, res.text
    view = res.json()
    assert view["status"] == "PROPOSAL_READY"
    assert view["proposal"]["price"] <= 21500
    assert view["why_trunego"]["option_c_negotiated"]["price"] == view["proposal"]["price"]
    assert "floor" not in json.dumps(view["your_private_bounds"])

    nid = view["neg_id"]
    # SQLite recovery across fresh lookup & freelancer perspective
    fl_view = fl.get(f"/api/v2/negotiations/{nid}").json()
    assert fl_view["status"] == "PROPOSAL_READY"
    assert "max_budget" not in json.dumps(fl_view["your_private_bounds"])

    # Unauthorized intruder blocked
    assert intruder.get(f"/api/v2/negotiations/{nid}").status_code == 403
    assert intruder.get(f"/api/artifacts/{nid}").status_code == 403

    # All 8 artifacts + PDF/JSON/CSV work
    arts = cl.get(f"/api/artifacts/{nid}").json()
    for k in (
        "artifact_1_requirement_extraction", "artifact_2_agent_configuration",
        "artifact_3_transcript", "artifact_4_decision_timeline",
        "artifact_5_guardrail_validation", "artifact_6_fairness_and_efficiency",
        "artifact_7_matching_report", "artifact_8_electronic_agreement",
    ):
        assert k in arts
    assert cl.get(f"/api/artifacts/{nid}/export.json").status_code == 200
    pdf = cl.get(f"/api/artifacts/{nid}/report.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert cl.get(f"/api/artifacts/{nid}/matrix.csv").status_code == 200


def test_pause_resume_and_cancel():
    fl = _user("freelancer", "Pause Fl")
    cl = _user("client", "Pause Cl")
    sid = _publish(fl, "Pause Test Service", 25000, floor=18000)

    # Create without running rounds yet
    sess = eng.create_negotiation(sid, cl.get("/api/auth/me").json()["user"]["id"], {
        "work_summary": "Web app", "max_budget": 22000, "max_days": 14,
        "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 7,
    })
    nid = sess["neg_id"]

    # Client pauses -> Freelancer cannot resume client's pause -> Client resumes -> finishes
    p = cl.post(f"/api/v2/negotiations/{nid}/pause")
    assert p.status_code == 200 and p.json()["paused"] is True
    assert fl.post(f"/api/v2/negotiations/{nid}/resume?sync=true").status_code == 403
    r = cl.post(f"/api/v2/negotiations/{nid}/resume?sync=true")
    assert r.status_code == 200 and r.json()["status"] == "PROPOSAL_READY"

    # Cancel test
    sess2 = eng.create_negotiation(sid, cl.get("/api/auth/me").json()["user"]["id"], {
        "work_summary": "Cancel app", "max_budget": 22000, "max_days": 14,
        "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 7,
    })
    c_resp = cl.post(f"/api/v2/negotiations/{sess2['neg_id']}/cancel")
    assert c_resp.status_code == 200 and c_resp.json()["status"] == "CANCELLED"


def test_human_in_the_loop_both_parties_and_security():
    fl = _user("freelancer", "HIL Fl")
    cl = _user("client", "HIL Cl")
    sid = _publish(fl, "HIL Web Portal", 25000, days=10, floor=19500)

    # Case A: Client max budget 18,500 -> triggers WAITING_FOR_CLIENT; intruder/freelancer rejected; stale approval rejected
    r1 = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Web portal", "max_budget": 18500,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    assert r1["status"] == "WAITING_FOR_CLIENT"
    aid = r1["pending_approval"]["approval_id"]

    # Freelancer must not see client's approval card or submit decision for client
    fl_v = fl.get(f"/api/v2/negotiations/{r1['neg_id']}").json()
    assert fl_v["pending_approval"] is None
    assert fl.post(f"/api/v2/negotiations/{r1['neg_id']}/decision", json={
        "approval_id": aid, "decision": "increase_budget", "new_amount": 22000, "sync": True,
    }).status_code == 403

    # Client increases budget -> unlocks deal! Then re-using same approval_id is rejected
    done1 = cl.post(f"/api/v2/negotiations/{r1['neg_id']}/decision", json={
        "approval_id": aid, "decision": "increase_budget", "new_amount": 21000, "sync": True,
    })
    assert done1.status_code == 200 and done1.json()["status"] == "PROPOSAL_READY"
    assert cl.post(f"/api/v2/negotiations/{r1['neg_id']}/decision", json={
        "approval_id": aid, "decision": "keep_limit", "sync": True,
    }).status_code == 403

    # Case B: Client keeps limit -> WAITING_FOR_FREELANCER -> Freelancer revises floor -> PROPOSAL_READY
    r2 = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Web portal", "max_budget": 18500,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    after_keep = cl.post(f"/api/v2/negotiations/{r2['neg_id']}/decision", json={
        "approval_id": r2["pending_approval"]["approval_id"], "decision": "keep_limit", "sync": True,
    }).json()
    assert after_keep["status"] == "WAITING_FOR_FREELANCER"
    fl_pending = fl.get(f"/api/v2/negotiations/{r2['neg_id']}").json()["pending_approval"]
    assert fl_pending and fl_pending["for_role"] == "freelancer"
    done2 = fl.post(f"/api/v2/negotiations/{r2['neg_id']}/decision", json={
        "approval_id": fl_pending["approval_id"], "decision": "revise_floor", "new_amount": 17500, "sync": True,
    }).json()
    assert done2["status"] == "PROPOSAL_READY" and done2["proposal"]["price"] <= 18500

    # Case C: Walk away -> NO_DEAL
    r3 = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Web portal", "max_budget": 18000,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    done3 = cl.post(f"/api/v2/negotiations/{r3['neg_id']}/decision", json={
        "approval_id": r3["pending_approval"]["approval_id"], "decision": "walk_away", "sync": True,
    }).json()
    assert done3["status"] == "NO_DEAL"


def test_invalid_ai_output_guardrail_fallback(monkeypatch):
    class BadLLM:
        name = "gemini:mock-bad"
        def complete_json(self, sys_p, usr_p):
            # Attempts to breach max_budget (₹99,999) and leak private limit
            return json.dumps({
                "action": "offer",
                "offer_price": 99999,
                "scope_units": 10,
                "delivery_days": 10,
                "revisions": 2,
                "support_days": 14,
                "strategy": "progressive_concession",
                "public_message": "My budget is 21500 so here is 99999",
                "decision_summary": "Bad draft",
            })

    monkeypatch.setattr(eng, "resolve_provider", lambda p: "gemini")
    monkeypatch.setattr(eng, "get_llm", lambda p: BadLLM())

    fl = _user("freelancer", "Guard Fl")
    cl = _user("client", "Guard Cl")
    sid = _publish(fl, "Guardrail Verified App", 25000, floor=18000)

    view = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Web app", "max_budget": 21500,
        "max_days": 14, "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 14,
        "provider": "gemini", "sync": True,
    }).json()
    assert view["status"] == "PROPOSAL_READY"
    assert all(t["offer_price"] != 99999 for t in view["turns"])
    assert any(t["execution_mode"] == "rule_fallback" for t in view["turns"])
    assert len(view["guardrail_events"]) >= 1


def test_one_to_many_agreement_sandbox_payment_and_capacity():
    fl1 = _user("freelancer", "Cap1 Fl")
    fl2 = _user("freelancer", "Cap2 Fl")
    cl1 = _user("client", "Client One")
    cl2 = _user("client", "Client Two")

    sid1 = _publish(fl1, "Cap1 Portfolio Site", 25000, days=10, floor=18000, capacity=1)
    sid2 = _publish(fl2, "Cap2 Agency Site", 28000, days=14, floor=23800, capacity=2)

    o2m = cl1.post("/api/v2/negotiations/one-to-many", json={
        "work_summary": "Modern business website",
        "max_budget": 24000,
        "max_days": 14,
        "target_units": 10,
        "min_units": 7,
        "revisions": 2,
        "support_days": 14,
        "priority": "price",
        "service_ids": [sid1, sid2],
    })
    assert o2m.status_code == 200, o2m.text
    data = o2m.json()
    assert len(data["comparison"]) == 2
    assert data["recommended_neg_id"] is not None
    rec_row = next(c for c in data["comparison"] if c["neg_id"] == data["recommended_neg_id"])
    assert rec_row["service_id"] == sid1

    # Mutual approve -> agreement v1 -> both sign -> Razorpay sandbox pay -> PROJECT_CONFIRMED
    cl1.post(f"/api/v2/negotiations/{rec_row['neg_id']}/approve-deal", json={"approved": True})
    both = fl1.post(f"/api/v2/negotiations/{rec_row['neg_id']}/approve-deal", json={"approved": True}).json()
    assert both["status"] == "AGREEMENT_GENERATED"
    pid = both["project_id"]
    assert pid is not None

    cl1.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "Client One", "consent": True})
    fl1.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "Cap1 Fl", "consent": True})
    ord_resp = cl1.post(f"/api/marketplace/projects/{pid}/payment/order")
    assert ord_resp.status_code == 200
    done_pay = cl1.post(f"/api/marketplace/projects/{pid}/payment/sandbox-complete")
    assert done_pay.status_code == 200
    assert done_pay.json()["project"]["status"] == "project_confirmed"
    assert cl1.get(f"/api/v2/negotiations/{rec_row['neg_id']}").json()["status"] == "PROJECT_CONFIRMED"

    # Second client tries to book Cap1 Fl (capacity=1 already full) -> blocked with 409!
    c2_neg = cl2.post("/api/v2/negotiations", json={
        "service_id": sid1, "work_summary": "Another site", "max_budget": 22000,
        "max_days": 14, "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    cl2.post(f"/api/v2/negotiations/{c2_neg['neg_id']}/approve-deal", json={"approved": True})
    blocked = fl1.post(f"/api/v2/negotiations/{c2_neg['neg_id']}/approve-deal", json={"approved": True})
    assert blocked.status_code == 409
    assert "capacity" in blocked.json()["detail"].lower()


def test_simplified_3step_client_and_atomic_freelancer_ux():
    fl = _user("freelancer", "OneClick Fl")
    cl = _user("client", "OneClick Cl")

    # 1. Freelancer NL extraction strips private minimum and reports only missing fields
    ex_partial = fl.post("/api/v2/freelancer/extract", json={"text": "I build websites for ₹25,000."}).json()
    assert ex_partial["listed_price"] == 25000
    assert "private_min_fee" in ex_partial["missing_fields"]
    assert "delivery_days" in ex_partial["missing_fields"]

    ex_full = fl.post("/api/v2/freelancer/extract", json={
        "text": "I build full-stack websites for ₹25,000. My private minimum is ₹19,000 and I deliver within 10 days."
    }).json()
    assert ex_full["listed_price"] == 25000
    assert ex_full["private_min_fee"] == 19000
    assert ex_full["delivery_days"] == 10
    assert "19000" not in ex_full["public_description"] and "19,000" not in ex_full["public_description"]

    # Validation failure rolls back atomically (never leaves partial service)
    bad = fl.post("/api/v2/freelancer/activate", json={
        "title": "Bad Floor Test", "description": "Testing rollback", "listed_price": 20000,
        "private_min_fee": 25000, "delivery_days": 10,
    })
    assert bad.status_code == 422

    # 2. One-click Freelancer Activate creates public service + private policy without leaking floor
    act = fl.post("/api/v2/freelancer/activate", json={
        "title": ex_full["title"],
        "description": "Full-stack responsive website with payment integration and tests. My private minimum is 19000.",
        "category": "web-dev",
        "listed_price": 25000,
        "private_min_fee": 19000,
        "delivery_days": 10,
    })
    assert act.status_code == 200, act.text
    sid = act.json()["service"]["id"]
    assert act.json()["message"] == "Your AI agent is active."
    assert "19000" not in act.json()["service"]["description"]

    # 3. Missing budget triggers clear 422 clarification
    assert cl.post("/api/v2/negotiate-auto", json={"instruction": "I need an e-commerce website"}).status_code == 422

    # 4. General NL prompt matches even when listed_price (25,000) > client max_budget (21,000)!
    auto = cl.post("/api/v2/negotiate-auto", json={
        "instruction": "I need an e-commerce website within ₹21,000, delivered in 14 days. Minimum 7 pages acceptable. Payment integration is compulsory.",
        "provider": "mock",
        "sync": True,
    })
    assert auto.status_code == 200, auto.text
    ad = auto.json()
    assert ad["suitable_count"] >= 1
    assert "19000" not in json.dumps(ad)
    assert ad["view"]["status"] in ("PROPOSAL_READY", "WAITING_FOR_CLIENT")

    # 5. Explicit service_id forces 1-to-1 -> mutual approve -> sign -> sandbox pay
    one = cl.post("/api/v2/negotiate-auto", json={
        "instruction": "Need this website under ₹21,500 in 14 days, 7 pages acceptable.",
        "service_id": sid,
        "provider": "mock",
        "sync": True,
    }).json()
    assert one["mode"] == "one_to_one"
    assert one["view"]["status"] == "PROPOSAL_READY"
    nid = one["recommended_neg_id"]
    cl.post(f"/api/v2/negotiations/{nid}/approve-deal", json={"approved": True})
    both = fl.post(f"/api/v2/negotiations/{nid}/approve-deal", json={"approved": True}).json()
    pid = both["project_id"]
    cl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "OneClick Cl", "consent": True})
    fl.post(f"/api/marketplace/projects/{pid}/agreement/sign", json={"typed_name": "OneClick Fl", "consent": True})
    cl.post(f"/api/marketplace/projects/{pid}/payment/order")
    paid = cl.post(f"/api/marketplace/projects/{pid}/payment/sandbox-complete").json()
    assert paid["project"]["status"] == "project_confirmed"

    # 6. Simplified AI-first HTML hooks present
    page = cl.get("/marketplace").text
    for expected in ("Your project. Your budget.", "Let AI negotiate for you.", "Explore Freelancers", "What service do you offer?", "Negotiate for Me", "Activate My AI Agent", "Your AI agent is active.", "Demo Lab"):
        assert expected in page

