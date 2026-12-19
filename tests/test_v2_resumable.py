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


def test_hil_increase_budget_23000_and_adjust_scope():
    fl = _user("freelancer", "Scope Fl")
    cl = _user("client", "Scope Cl")
    sid = _publish(fl, "Scope & Budget Portal", 25000, days=10, floor=19500)

    # 1. Increase budget to ₹23,000 -> resumes same neg_id and reaches PROPOSAL_READY
    r1 = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Portal", "max_budget": 18500,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    assert r1["status"] == "WAITING_FOR_CLIENT"
    aid1 = r1["pending_approval"]["approval_id"]
    res1 = cl.post(f"/api/v2/negotiations/{r1['neg_id']}/decision", json={
        "approval_id": aid1, "decision": "increase_budget", "new_amount": 23000, "sync": True,
    })
    assert res1.status_code == 200, res1.text
    d1 = res1.json()
    assert d1["neg_id"] == r1["neg_id"]
    assert d1["status"] == "PROPOSAL_READY"
    assert d1["pending_approval"] is None
    assert d1["proposal"]["price"] <= 23000
    assert d1["your_private_bounds"]["max_budget"] == 23000

    # 2. Adjust optional scope (lowers min_units from 8 to 6, unlocking ₹19,800 budget)
    r2 = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Portal", "max_budget": 19800,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    assert r2["status"] == "WAITING_FOR_CLIENT"
    aid2 = r2["pending_approval"]["approval_id"]
    res2 = cl.post(f"/api/v2/negotiations/{r2['neg_id']}/decision", json={
        "approval_id": aid2, "decision": "adjust_scope", "sync": True,
    })
    assert res2.status_code == 200, res2.text
    d2 = res2.json()
    assert d2["status"] == "PROPOSAL_READY"
    assert d2["pending_approval"] is None
    assert d2["proposal"]["price"] <= 19800
    assert d2["proposal"]["units"] < 8
    assert d2["your_private_bounds"]["min_units"] == 6


def test_hil_concurrent_double_click_stale_refresh_and_cross_tab_sync():
    import concurrent.futures
    import time

    fl = _user("freelancer", "Race Fl")
    cl = _user("client", "Race Cl")
    intruder = _user("client", "Race Intruder")
    sid = _publish(fl, "Concurrency App", 25000, days=10, floor=19500)

    r = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Race app", "max_budget": 18500,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
    }).json()
    nid = r["neg_id"]
    aid = r["pending_approval"]["approval_id"]

    # Unauthorized third party and wrong role cannot approve
    assert intruder.post(f"/api/v2/negotiations/{nid}/decision", json={
        "approval_id": aid, "decision": "increase_budget", "new_amount": 23000, "sync": True,
    }).status_code == 403
    assert fl.post(f"/api/v2/negotiations/{nid}/decision", json={
        "approval_id": aid, "decision": "increase_budget", "new_amount": 23000, "sync": True,
    }).status_code == 403

    # Stale / bogus approval ID rejected
    assert cl.post(f"/api/v2/negotiations/{nid}/decision", json={
        "approval_id": "deadbeef1234", "decision": "increase_budget", "new_amount": 23000, "sync": True,
    }).status_code == 403

    # Concurrent double-click / multi-tab approval: exactly 1 wins, 1 gets 403 already-processed
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(cl.post, f"/api/v2/negotiations/{nid}/decision", json={
            "approval_id": aid, "decision": "increase_budget", "new_amount": 23000, "sync": False,
        })
        f2 = pool.submit(cl.post, f"/api/v2/negotiations/{nid}/decision", json={
            "approval_id": aid, "decision": "increase_budget", "new_amount": 23000, "sync": False,
        })
        resps = [f1.result(), f2.result()]

    codes = sorted([x.status_code for x in resps])
    assert codes == [200, 403], [x.text for x in resps]
    loser = next(x for x in resps if x.status_code == 403)
    assert "already been processed" in loser.json()["detail"].lower()

    # Wait briefly for background runner (pace=0 in pytest) to finish and check refresh from another tab
    for _ in range(40):
        latest = cl.get(f"/api/v2/negotiations/{nid}").json()
        if latest["status"] == "PROPOSAL_READY":
            break
        time.sleep(0.05)
    assert latest["status"] == "PROPOSAL_READY"
    assert latest["pending_approval"] is None
    assert fl.get(f"/api/v2/negotiations/{nid}").json()["status"] == "PROPOSAL_READY"


def test_hil_server_restart_while_waiting_and_resume_with_existing_transcript(tmp_path):
    from app import config, marketplace_store as ms, store

    old_db_path = config.DB_PATH
    db_file = str(tmp_path / "restart_hil.db")
    with store._lock:
        if store._conn is not None:
            store._conn.close()
            store._conn = None
        config.DB_PATH = db_file
        store._db()
    ms.init_schema()
    eng.init_schema()

    try:
        fl = _user("freelancer", "Restart Fl")
        cl = _user("client", "Restart Cl")
        sid = _publish(fl, "Restart Portal", 25000, days=10, floor=19500)

        # Case 1: Pause in WAITING_FOR_CLIENT, simulate full server restart (close DB + clear locks), then resume
        r1 = cl.post("/api/v2/negotiations", json={
            "service_id": sid, "work_summary": "Restart portal", "max_budget": 18500,
            "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14, "sync": True,
        }).json()
        assert r1["status"] == "WAITING_FOR_CLIENT"
        nid1 = r1["neg_id"]
        aid1 = r1["pending_approval"]["approval_id"]

        # Simulate server restart
        with store._lock:
            if store._conn is not None:
                store._conn.close()
                store._conn = None
        with eng._RUNNERS_LOCK:
            eng._ACTIVE_RUNNERS.clear()
            eng._QUEUED_RUNNERS.clear()
            eng._STEP_LOCKS.clear()

        refreshed = cl.get(f"/api/v2/negotiations/{nid1}").json()
        assert refreshed["status"] == "WAITING_FOR_CLIENT"
        assert refreshed["pending_approval"]["approval_id"] == aid1

        resumed = cl.post(f"/api/v2/negotiations/{nid1}/decision", json={
            "approval_id": aid1, "decision": "increase_budget", "new_amount": 23000, "sync": True,
        })
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["status"] == "PROPOSAL_READY"

        # Case 2: Resume with existing multi-round transcript (out-of-rounds HIL at round 2 -> increase_budget -> round 3 PROPOSAL_READY)
        s2 = _publish(fl, "Mid-Transcript Service", 28000, days=10, floor=22000)
        # Stub LLM that offers 25000 (client) and 26500 (freelancer) during rounds 1..2 so round 2 ends in WAITING_FOR_CLIENT with 4 turns
        class StubMidLLM:
            name = "gemini:stub-mid"
            def complete_json(self, sys_p, usr_p):
                u = json.loads(usr_p)
                if "max_budget" in u["your_private_constraints"]:
                    return json.dumps({
                        "action": "offer" if u["round"] == 1 else "counter_offer",
                        "offer_price": 25000, "scope_units": 10, "delivery_days": 10,
                        "revisions": 2, "support_days": 14, "strategy": "progressive_concession",
                        "public_message": "Offering 25000 for 10 pages.", "decision_summary": "Stub client offer",
                    })
                return json.dumps({
                    "action": "counter_offer",
                    "offer_price": 26500, "scope_units": 10, "delivery_days": 10,
                    "revisions": 2, "support_days": 14, "strategy": "progressive_concession",
                    "public_message": "Offering 26500 for 10 pages.", "decision_summary": "Stub freelancer offer",
                })
        orig_res, orig_get = eng.resolve_provider, eng.get_llm
        eng.resolve_provider = lambda p: "gemini"
        eng.get_llm = lambda p: StubMidLLM()
        try:
            r2 = cl.post("/api/v2/negotiations", json={
                "service_id": s2, "work_summary": "Transcript app", "max_budget": 26000,
                "max_days": 10, "target_units": 10, "min_units": 10, "revisions": 2, "support_days": 14,
                "persona": "firm", "max_rounds": 2, "provider": "gemini", "sync": True,
            }).json()

            assert r2["status"] == "WAITING_FOR_CLIENT"
            prior_turns = len(r2["turns"])
            assert prior_turns == 4
            aid2 = r2["pending_approval"]["approval_id"]

            # Resume with deterministic offline mock rules so round 3 accepts existing 26,500 offer under new 27,000 cap
            eng.resolve_provider = lambda p: "mock"
            after = cl.post(f"/api/v2/negotiations/{r2['neg_id']}/decision", json={
                "approval_id": aid2, "decision": "increase_budget", "new_amount": 27000, "sync": True,
            }).json()
        finally:
            eng.resolve_provider, eng.get_llm = orig_res, orig_get
        assert after["neg_id"] == r2["neg_id"]
        assert after["status"] == "PROPOSAL_READY"
        assert len(after["turns"]) > prior_turns
        assert after["turns"][:prior_turns] == r2["turns"]
    finally:
        with store._lock:
            if store._conn is not None:
                store._conn.close()
                store._conn = None
            config.DB_PATH = old_db_path
            store._db()
        ms.init_schema()
        eng.init_schema()


def test_hil_one_to_many_isolation_and_stale_pending_hidden():
    from app import store

    fl1 = _user("freelancer", "O2M Fl 1")
    fl2 = _user("freelancer", "O2M Fl 2")
    cl = _user("client", "O2M Client")

    s1 = _publish(fl1, "O2M Web One", 25000, days=10, floor=21000)
    s2 = _publish(fl2, "O2M Web Two", 26000, days=10, floor=22000)

    o2m = cl.post("/api/v2/negotiations/one-to-many", json={
        "work_summary": "O2M website", "max_budget": 18000, "max_days": 14,
        "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14,
        "service_ids": [s1, s2],
    }).json()
    assert len(o2m["comparison"]) == 2
    n1, n2 = o2m["comparison"][0]["neg_id"], o2m["comparison"][1]["neg_id"]

    v1 = cl.get(f"/api/v2/negotiations/{n1}").json()
    v2 = cl.get(f"/api/v2/negotiations/{n2}").json()
    assert v1["status"] == "WAITING_FOR_CLIENT" and v2["status"] == "WAITING_FOR_CLIENT"
    aid1 = v1["pending_approval"]["approval_id"]
    aid2 = v2["pending_approval"]["approval_id"]
    assert aid1 != aid2

    # Approval ID from n2 cannot be used on n1
    assert cl.post(f"/api/v2/negotiations/{n1}/decision", json={
        "approval_id": aid2, "decision": "increase_budget", "new_amount": 24000, "sync": True,
    }).status_code == 403

    # Approving n1 affects ONLY n1, leaving n2 in WAITING_FOR_CLIENT
    done1 = cl.post(f"/api/v2/negotiations/{n1}/decision", json={
        "approval_id": aid1, "decision": "increase_budget", "new_amount": 24000, "sync": True,
    }).json()
    assert done1["status"] == "PROPOSAL_READY"
    assert done1["pending_approval"] is None
    v2_after = cl.get(f"/api/v2/negotiations/{n2}").json()
    assert v2_after["status"] == "WAITING_FOR_CLIENT"
    assert v2_after["pending_approval"]["approval_id"] == aid2

    # Even if stale pending_approval_json exists in DB when status != WAITING_FOR_*, public_view must hide it
    with store._lock:
        store._db().execute(
            "UPDATE trunego_sessions SET pending_approval_json=? WHERE neg_id=?",
            (json.dumps({"approval_id": "stale999", "for_role": "client"}), n1),
        )
        store._db().commit()
    assert cl.get(f"/api/v2/negotiations/{n1}").json()["pending_approval"] is None


def test_frontend_has_no_native_alerts_and_has_inline_hil_guards():
    from pathlib import Path

    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "marketplace.js").read_text(encoding="utf-8")
    assert "alert(" not in js
    assert "Processing your decision..." in js
    assert "awaitingMyDecision" in js


def test_role_based_homepage_separation_and_returning_freelancer_api():
    fl = _user("freelancer", "Home Fl")
    cl = _user("client", "Home Cl")

    # 1. Backend strict role enforcement
    assert cl.post("/api/v2/freelancer/extract", json={"text": "I build sites for ₹25,000, min ₹19,000 in 10 days."}).status_code == 403
    assert cl.get("/api/v2/freelancer/summary").status_code == 403
    assert fl.post("/api/v2/negotiate-auto", json={"instruction": "Website under ₹21,000", "sync": True}).status_code == 403

    # 2. Exact placeholder extraction works cleanly
    ex = fl.post("/api/v2/freelancer/extract", json={
        "text": "I build e-commerce websites for ₹25,000. My minimum acceptable fee is ₹19,000, and I deliver within 10 days."
    }).json()
    assert ex["listed_price"] == 25000
    assert ex["private_min_fee"] == 19000
    assert ex["delivery_days"] == 10

    # 3. Initial summary -> 0 services, agent_status == "none"
    s0 = fl.get("/api/v2/freelancer/summary").json()
    assert s0["agent_status"] == "none"
    assert s0["counts"]["published_services"] == 0

    # 4. Activate service, then update same service_id -> NO duplicate service created
    act1 = fl.post("/api/v2/freelancer/activate", json={
        "title": "E-Commerce Websites", "description": "E-commerce site with payments.",
        "listed_price": 25000, "private_min_fee": 19000, "delivery_days": 10,
    }).json()
    sid = act1["service"]["id"]
    act2 = fl.post("/api/v2/freelancer/activate", json={
        "service_id": sid, "title": "E-Commerce Websites Pro", "description": "Updated e-commerce site.",
        "listed_price": 26000, "private_min_fee": 19500, "delivery_days": 9,
    }).json()
    assert act2["service"]["id"] == sid
    assert act2["updated_existing"] is True

    s1 = fl.get("/api/v2/freelancer/summary").json()
    assert s1["agent_status"] == "active"
    assert s1["counts"]["published_services"] == 1
    assert s1["services"][0]["policy"]["floor"] == 19500

    # 5. Marketplace HTML has neutral loading state and both role-specific homepages hidden initially
    html = fl.get("/marketplace").text
    assert 'id="viewLoading"' in html
    assert 'id="viewBrowse" class="hidden"' in html
    assert 'id="viewFreelancerDash" class="hidden"' in html
    assert "Your skills. Your rates." in html
    assert "Your minimum acceptable fee stays confidential." in html
    assert "Describe Service" in html and "Activate AI" in html and "Review Offers" in html


def test_redesigned_simulator_tokens_accordions_and_role_copy():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "app" / "static"
    css = (root / "marketplace.css").read_text(encoding="utf-8")
    html = (root / "marketplace.html").read_text(encoding="utf-8")
    js = (root / "marketplace.js").read_text(encoding="utf-8")

    # 1. True-black visual tokens
    for token in ("#000000", "#0A0A0A", "#111111", "#161616", "#252525", "#FAFAFA", "#93C5FD", "#FCD58A", "#6EE7B7", "#FBBF24", "#F87171"):
        assert token in css

    # 2. Collapsed progressive disclosure accordions in HTML
    for acc_id, title in (
        ('id="accHowNegotiated"', "How your AI negotiated"),
        ('id="accWhyDeal"', "Why this deal?"),
        ('id="accEvidence"', "Evidence &amp; reports"),
    ):
        assert f'<details class="sim-acc" {acc_id}>' in html
        assert title in html

    # 3. Role-specific deal review, HITL copy, and human-friendly translations in JS
    for phrase in (
        "Your AI found a deal!",
        "Your AI negotiated a project!",
        "Proposed project fee:",
        "Your AI needs your permission",
        "A client is interested in your service",
        "Your proposal is ready",
        "Balancing price and project requirements",
        "We couldn't reach an agreement.",
        "View All 8 Artifacts",
    ):
        assert phrase in js


def test_match_preview_read_only_and_realtime_input_ux():
    from pathlib import Path
    from app import store

    fl1 = _user("freelancer", "Preview Fl 1")
    fl2 = _user("freelancer", "Preview Fl 2")
    cl = _user("client", "Preview Cl")

    # Publish two web-dev services: one priced ABOVE client's ₹21,000 budget (must NOT be excluded!)
    _publish(fl1, "E-Commerce Website Standard", 25000, days=10, floor=18500)
    _publish(fl2, "React & FastAPI Web Portal", 28000, days=12, floor=20000)

    # 1. Freelancer cannot call client match-preview
    assert fl1.post("/api/v2/match-preview", json={"text": "website under 21000"}).status_code == 403

    with store._lock:
        before_sessions = store._db().execute("SELECT COUNT(*) FROM trunego_sessions").fetchone()[0]

    # 2. Missing budget -> ready=False, missing_fields=['budget'], still identifies matching services
    missing_b = cl.post("/api/v2/match-preview", json={"text": "I need an e-commerce website delivered in 14 days"}).json()
    assert missing_b["ready"] is False
    assert "budget" in missing_b["missing_fields"]
    assert missing_b["matches_count"] >= 2

    # 3. Valid prompt -> ready=True, includes higher-priced listings, zero floor leaked
    ok_prev = cl.post("/api/v2/match-preview", json={
        "text": "I need an e-commerce website within ₹21,000, delivered in 14 days with payment integration."
    }).json()
    assert ok_prev["ready"] is True
    assert ok_prev["missing_fields"] == []
    assert ok_prev["matches_count"] >= 2
    assert any(c["listed_price"] > 21000 for c in ok_prev["candidates"])
    assert "18500" not in json.dumps(ok_prev) and "20000" not in json.dumps(ok_prev)

    # 4. Zero matches when domain/deadline cannot match
    zero_prev = cl.post("/api/v2/match-preview", json={
        "text": "I need underwater welding repairs within ₹5,000 delivered in 1 day"
    }).json()
    assert zero_prev["matches_count"] == 0

    # Read-only guarantee: zero trunego_sessions created
    with store._lock:
        after_sessions = store._db().execute("SELECT COUNT(*) FROM trunego_sessions").fetchone()[0]
    assert after_sessions == before_sessions

    # 5. Frontend UX assertions
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "marketplace.js").read_text(encoding="utf-8")
    assert "Review or edit your prompt before clicking Negotiate for Me." not in js
    assert "AbortController" in js
    assert "scheduleMatchPreview(700)" in js
    assert "Starting negotiation..." in js
    for msg in (
        "Understanding your requirements...",
        "Analyzing your project...",
        "Checking available freelancers...",
        "Matching your budget and timeline...",
    ):
        assert msg in js


