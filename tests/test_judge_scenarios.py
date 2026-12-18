"""16 Judge Evaluation Test Cases for TruNego + TruWork + Freelancer-First QuickMatch."""
import json
import uuid

from fastapi.testclient import TestClient

import tests  # noqa: F401
from app import artifacts, config, store
from app.main import _RATE_BUCKETS, app
from quickmatch.freelance import (
    ClientRequest,
    FreelancerListing,
    extract_freelance_requirements,
    match_freelance_market,
    negotiate_freelance_pair,
    run_freelance_market,
)


def test_01_successful_one_to_one_freelance_negotiation():
    c = TestClient(app)
    r = c.post("/api/quickmatch/freelance/run", json={
        "goal": "Need a web development app under ₹26,000 in 10 days with 2 revisions and 7 days support.",
        "mode": "single",
    })
    assert r.status_code == 200
    d = r.json()
    assert len(d["selected"]) == 1
    row = d["rows"][0]
    assert row["status"] == "deal" and row["agreed_price"] <= 26000


def test_02_incompatible_price_constraints():
    c = TestClient(app)
    r = c.post("/api/quickmatch/freelance/run", json={
        "goal": "Need a web development app under ₹12,000 in 10 days.",
        "mode": "single",
    })
    assert r.status_code == 200
    d = r.json()
    assert d["selected"] == []
    assert d["rows"][0]["rejection_category"] == "price_limit_incompatible"


def test_03_incompatible_delivery_requirements():
    c = TestClient(app)
    r = c.post("/api/quickmatch/freelance/run", json={
        "goal": "Need a web development app under ₹30,000 in 1 day.",
        "mode": "single",
    })
    assert r.status_code == 200
    d = r.json()
    assert d["selected"] == []
    assert d["rows"][0]["rejection_category"] == "delivery_incompatible"


def test_04_mandatory_deliverable_preservation():
    fl = FreelancerListing(
        id="fl-m", name="Maya", category="web-dev", listed_price=25000, min_price=20000,
        min_delivery_days=5, standard_days=8, max_revisions=3,
        included_deliverables=("Core App", "Responsive UI"), optional_deliverables={},
    )
    cl_missing = ClientRequest(
        id="cl-1", name="C1", category="web-dev", max_budget=25000, max_delivery_days=10,
        mandatory_deliverables=("Core App", "Mobile Push"),
    )
    res = negotiate_freelance_pair(cl_missing, fl, provider="mock")
    assert res["status"] == "ineligible" and res["rejection_category"] == "mandatory_deliverable_missing"


def test_05_price_reduction_through_optional_scope_reduction():
    fl = FreelancerListing(
        id="fl-s", name="Aarav", category="web-dev", listed_price=26000, min_price=22000,
        min_delivery_days=5, standard_days=10, max_revisions=3,
        included_deliverables=("Core App", "Responsive UI"),
        optional_deliverables={"Analytics": 3000},
    )
    cl = ClientRequest(
        id="cl-s", name="Budget Client", category="web-dev", max_budget=20000, max_delivery_days=10,
        mandatory_deliverables=("Core App", "Responsive UI"),
        optional_deliverables=("Analytics",),
    )
    res = negotiate_freelance_pair(cl, fl, provider="mock")
    assert res["status"] == "deal"
    assert res["agreed_price"] <= 20000
    assert "Analytics" not in res["scope_deliverables"]
    assert "Core App" in res["scope_deliverables"]
    assert res["scope_changes"] and res["comparable_savings"] is None


def test_06_and_07_budget_vs_deadline_oriented_clients():
    c = TestClient(app)
    b = c.post("/api/quickmatch/freelance/extract", json={
        "goal": "Need a cheap low cost web app under ₹25,000 in 12 days.",
    }).json()["requirements"]
    d = c.post("/api/quickmatch/freelance/extract", json={
        "goal": "Need an urgent fast web app under ₹30,000 in 5 days.",
    }).json()["requirements"]
    assert b["objective"] == "budget" and b["priority_weights"]["price"] > b["priority_weights"]["delivery"]
    assert d["objective"] == "deadline" and d["priority_weights"]["delivery"] > d["priority_weights"]["price"]


def test_08_09_10_competing_clients_many_to_many_and_capacity():
    fl_cap1 = FreelancerListing(
        id="fl-1", name="Solo", category="web-dev", listed_price=25000, min_price=20000,
        min_delivery_days=5, standard_days=8, max_revisions=3, capacity=1,
    )
    fl_cap2 = FreelancerListing(
        id="fl-2", name="Team", category="web-dev", listed_price=26000, min_price=21000,
        min_delivery_days=5, standard_days=8, max_revisions=3, capacity=2,
    )
    c1 = ClientRequest(id="c1", name="C1", category="web-dev", max_budget=26000, max_delivery_days=10)
    c2 = ClientRequest(id="c2", name="C2", category="web-dev", max_budget=26000, max_delivery_days=10)
    c3 = ClientRequest(id="c3", name="C3", category="web-dev", max_budget=26000, max_delivery_days=10)

    # Competing clients for 1 freelancer with capacity=1 -> max 1 match
    res1 = run_freelance_market(c1, mode="market", freelancers=[fl_cap1], other_clients=[c2, c3], provider="mock")
    assert len(res1["selected"]) == 1

    # Many-to-many with capacity=1 + capacity=2 -> 3 matches, respecting capacity
    res2 = run_freelance_market(c1, mode="market", freelancers=[fl_cap1, fl_cap2], other_clients=[c2, c3], provider="mock")
    assert len(res2["selected"]) == 3
    counts = {}
    for r in res2["rows"]:
        if r["id"] in res2["selected"]:
            counts[r["freelancer_id"]] = counts.get(r["freelancer_id"], 0) + 1
    assert counts.get("fl-1", 0) <= 1 and counts.get("fl-2", 0) <= 2


def test_11_invalid_nl_input_rejected():
    c = TestClient(app)
    assert c.post("/api/quickmatch/freelance/extract", json={"goal": "build me something nice"}).status_code == 422
    assert c.post("/api/quickmatch/freelance/extract", json={"goal": "ok"}).status_code == 422


def test_12_gemini_provider_failure_and_fallback(monkeypatch):
    from app.llm import FallbackClient, ProviderError

    class Broken:
        name = "gemini:broken"
        attempts = 1
        def complete_json(self, s, u):
            raise ProviderError("503 unavailable", "busy")

    class Backup:
        name = "gemini:backup"
        attempts = 1
        def complete_json(self, s, u):
            return '{"ok": true}'

    fc = FallbackClient([Broken(), Backup()])
    assert fc.complete_json("sys", "usr") == '{"ok": true}'
    assert fc.active == "gemini:backup"


def test_13_14_confidentiality_unauthorized_artifacts_and_pdf_json_exports():
    c = TestClient(app)
    run = c.post("/api/quickmatch/freelance/run", json={
        "goal": "Need a web development app under ₹26,000 in 10 days.",
        "mode": "market",
    }).json()
    nid = run["neg_id"]

    # Secrets must not appear in artifacts JSON or PDF
    art_resp = c.get(f"/api/artifacts/{nid}")
    assert art_resp.status_code == 200
    assert "26000" not in art_resp.text and "22000" not in art_resp.text and "min_price" not in art_resp.text
    for k in ("artifact_1_requirement_extraction", "artifact_2_agent_configuration", "artifact_3_transcript",
              "artifact_4_decision_timeline", "artifact_5_guardrail_validation", "artifact_6_fairness_and_efficiency",
              "artifact_7_matching_report", "artifact_8_electronic_agreement"):
        assert k in art_resp.json()

    exp = c.get(f"/api/artifacts/{nid}/export.json")
    assert exp.status_code == 200 and exp.json()["neg_id"] == nid

    pdf = c.get(f"/api/artifacts/{nid}/report.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    # Marketplace project artifacts enforce auth (401 signed out, 403 intruder)
    assert c.get("/api/artifacts/TW-PROJ-1").status_code == 401
    _RATE_BUCKETS.clear()
    intruder = TestClient(app)
    intruder.post("/api/auth/signup", json={"email": f"int_{uuid.uuid4().hex[:6]}@example.com", "name": "Int", "password": "strong-password-1"})
    # Even if project 1 exists from earlier tests or doesn't, intruder gets 403 or 404 (never 200)
    assert intruder.get("/api/artifacts/TW-PROJ-1").status_code in (403, 404)


def test_16_artifacts_persist_after_server_restart(tmp_path, monkeypatch):
    db_file = tmp_path / "artifacts_restart.db"
    monkeypatch.setattr(config, "DB_PATH", str(db_file))
    monkeypatch.setattr(store, "_conn", None)

    c = TestClient(app)
    run = c.post("/api/quickmatch/freelance/run", json={
        "goal": "Need a web development app under ₹26,000 in 10 days.",
        "mode": "single",
    }).json()
    nid = run["neg_id"]

    # Simulate server restart: close & clear SQLite connection
    if store._conn is not None:
        store._conn.close()
        store._conn = None

    # Artifact still retrievable after restart
    after = c.get(f"/api/artifacts/{nid}")
    assert after.status_code == 200 and after.json()["neg_id"] == nid
    if store._conn is not None:
        store._conn.close()
