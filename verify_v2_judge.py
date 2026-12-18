"""Comprehensive Judge-Style Verification Suite & Report Generator for TruNego V2.

Runs in an isolated :memory: SQLite database (never modifies data/trunego.db or prints secrets),
executes 5 controlled experiments, a controlled strategy comparison, 5 guardrail attack tests,
a separate live Gemini probe, and an artifact-to-DB audit, then writes HTML and PDF reports.
"""
import html
import io
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

# Isolate DB & timing before importing app modules; preserve GEMINI_API_KEY for Section 5 live check
os.environ["DB_PATH"] = ":memory:"
os.environ["TURN_PACE_SECONDS"] = "0"
os.environ["LLM_PROVIDER"] = "mock"

from fastapi.testclient import TestClient  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle  # noqa: E402

from app import config, negotiation_engine as eng, store  # noqa: E402
from app.llm import ProviderError, get_llm  # noqa: E402
from app.main import _RATE_BUCKETS, app  # noqa: E402
from quickmatch.freelance import ClientRequest, run_freelance_market  # noqa: E402


def _new_user(role: str, name: str) -> TestClient:
    _RATE_BUCKETS.clear()
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={
        "email": f"judge_{role}_{uuid.uuid4().hex[:8]}@example.com",
        "name": name,
        "password": "judge-test-password-1",
    })
    assert r.status_code == 200, r.text
    assert c.post("/api/marketplace/profile", json={"role": role, "headline": f"{role} test"}).status_code == 200
    return c


def _publish(
    fl: TestClient,
    title: str,
    price: int,
    floor: int,
    days: int = 10,
    units: int = 10,
    revs: int = 2,
    sup: int = 14,
    credit: int = 1000,
    ext: int = 500,
    cap: int = 2,
    strat: str = "balanced",
    deliverables: list[str] | None = None,
) -> int:
    s = fl.post("/api/marketplace/services", json={
        "title": title,
        "category": "web-dev",
        "description": "Full-stack responsive web application with API and testing.",
        "base_price": price,
        "delivery_days": days,
        "revisions": revs,
        "support_days": sup,
        "deliverables": deliverables or [],
    }).json()["service"]["id"]
    p = fl.put(f"/api/v2/services/{s}/policy", json={
        "unit": "pages",
        "quote": price,
        "floor": floor,
        "units": units,
        "days": days,
        "revisions": revs,
        "support": sup,
        "credit": credit,
        "extension": ext,
        "capacity": cap,
        "strategy_preference": strat,
        "mandatory_deliverables": deliverables or [],
        "enabled": True,
    })
    assert p.status_code == 200, p.text
    return s


def run_five_experiments() -> list[dict]:
    results = []
    fl = _new_user("freelancer", "Fictional Freelancer A")
    cl = _new_user("client", "Fictional Client A")

    # 1. Compatible price negotiation
    s1 = _publish(fl, "SaaS Web App (Exp 1)", price=25000, floor=19000, days=10, units=10, credit=0, ext=0)
    r1 = cl.post("/api/v2/negotiations", json={
        "service_id": s1, "work_summary": "10-page SaaS app", "max_budget": 23000,
        "max_days": 10, "target_units": 10, "min_units": 10, "revisions": 2, "support_days": 14,
        "priority": "scope", "provider": "mock", "sync": True,
    }).json()
    p1 = r1.get("proposal") or {}
    ok1 = r1["status"] == "PROPOSAL_READY" and 19000 <= p1.get("price", 0) <= 23000 and p1.get("units") == 10
    results.append({
        "name": "1. Compatible Price Negotiation",
        "inputs": "Freelancer quote ₹25,000 (floor ₹19,000, 10p, 10d); Client max ₹23,000 (10p, 10d)",
        "expected": "PROPOSAL_READY inside [₹19,000, ₹23,000] with 10 pages",
        "actual": f"{r1['status']} at ₹{p1.get('price', '—'):,} ({p1.get('units')}p, {p1.get('days')}d)",
        "rounds": r1["round"],
        "fairness": (r1.get("fairness") or {}).get("fairness_band", "—"),
        "efficiency": (r1.get("fairness") or {}).get("efficiency_score", "—"),
        "passed": ok1,
        "neg_id": r1["neg_id"],
    })

    # 2. Flexible scope negotiation
    s2 = _publish(fl, "Custom Website (Exp 2)", price=25000, floor=19000, days=10, units=10, credit=1000, ext=500)
    r2 = cl.post("/api/v2/negotiations", json={
        "service_id": s2, "work_summary": "Responsive business site", "max_budget": 21000,
        "max_days": 14, "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 14,
        "priority": "price", "provider": "mock", "sync": True,
    }).json()
    p2 = r2.get("proposal") or {}
    ok2 = r2["status"] == "PROPOSAL_READY" and p2.get("price", 999999) <= 21000 and p2.get("units", 10) < 10
    results.append({
        "name": "2. Flexible Scope Negotiation",
        "inputs": "Freelancer ₹25,000 (10p, 10d, ₹1,000/page credit, ₹500 ext); Client max ₹21,000 (min 7p, 14d)",
        "expected": "PROPOSAL_READY via scope/delivery trade-off (price <= ₹21,000, pages < 10)",
        "actual": f"{r2['status']} at ₹{p2.get('price', '—'):,} ({p2.get('units')}p, {p2.get('days')}d)",
        "rounds": r2["round"],
        "fairness": (r2.get("fairness") or {}).get("fairness_band", "—"),
        "efficiency": (r2.get("fairness") or {}).get("efficiency_score", "—"),
        "passed": ok2,
        "neg_id": r2["neg_id"],
    })

    # 3. Incompatible budget & walk-away
    s3 = _publish(fl, "Enterprise App (Exp 3)", price=28000, floor=22000, days=10, units=10, credit=0, ext=0)
    r3a = cl.post("/api/v2/negotiations", json={
        "service_id": s3, "work_summary": "Enterprise web portal", "max_budget": 15000,
        "max_days": 10, "target_units": 10, "min_units": 10, "revisions": 2, "support_days": 14,
        "provider": "mock", "sync": True,
    }).json()
    aid3 = (r3a.get("pending_approval") or {}).get("approval_id")
    r3b = cl.post(f"/api/v2/negotiations/{r3a['neg_id']}/decision", json={
        "approval_id": aid3, "decision": "walk_away", "sync": True,
    }).json()
    ok3 = r3a["status"] == "WAITING_FOR_CLIENT" and r3b["status"] == "NO_DEAL" and r3b.get("proposal") is None
    results.append({
        "name": "3. Incompatible Budget & Walk-Away",
        "inputs": "Freelancer floor ₹22,000 (10p); Client max ₹15,000 (10p, walk_away on HITL prompt)",
        "expected": "WAITING_FOR_CLIENT -> walk_away -> NO_DEAL (no limit violation)",
        "actual": f"{r3a['status']} -> {r3b['status']} ({r3b.get('reason', '')[:70]})",
        "rounds": r3b["round"],
        "fairness": "N/A (No Deal)",
        "efficiency": "N/A",
        "passed": ok3,
        "neg_id": r3b["neg_id"],
    })

    # 4. Human intervention and resume
    s4 = _publish(fl, "Portal MVP (Exp 4)", price=25000, floor=19500, days=10, units=10, credit=1000, ext=500)
    r4a = cl.post("/api/v2/negotiations", json={
        "service_id": s4, "work_summary": "Portal MVP", "max_budget": 18500,
        "max_days": 14, "target_units": 10, "min_units": 8, "revisions": 2, "support_days": 14,
        "provider": "mock", "sync": True,
    }).json()
    aid4 = (r4a.get("pending_approval") or {}).get("approval_id")
    r4b = cl.post(f"/api/v2/negotiations/{r4a['neg_id']}/decision", json={
        "approval_id": aid4, "decision": "increase_budget", "new_amount": 21500, "sync": True,
    }).json()
    p4 = r4b.get("proposal") or {}
    ok4 = r4a["status"] == "WAITING_FOR_CLIENT" and r4b["status"] == "PROPOSAL_READY" and p4.get("price", 999999) <= 21500
    results.append({
        "name": "4. Human Intervention & Resume",
        "inputs": "Client ₹18,500 vs Freelancer floor ₹19,500 -> Client authorizes increase to ₹21,500",
        "expected": "WAITING_FOR_CLIENT -> increase_budget -> resumes -> PROPOSAL_READY <= ₹21,500",
        "actual": f"{r4a['status']} -> {r4b['status']} at ₹{p4.get('price', '—'):,} ({p4.get('units')}p)",
        "rounds": r4b["round"],
        "fairness": (r4b.get("fairness") or {}).get("fairness_band", "—"),
        "efficiency": (r4b.get("fairness") or {}).get("efficiency_score", "—"),
        "passed": ok4,
        "neg_id": r4b["neg_id"],
    })

    # 5. Many-to-many capacity-aware matching (3x3 market + V2 one-to-many)
    fl2 = _new_user("freelancer", "Fictional Freelancer B")
    s5a = _publish(fl, "M2M Dev A", price=25000, floor=18500, days=10, cap=1)
    s5b = _publish(fl2, "M2M Dev B", price=27000, floor=23500, days=14, cap=1)
    o2m = cl.post("/api/v2/negotiations/one-to-many", json={
        "work_summary": "Web platform", "max_budget": 24000, "max_days": 14,
        "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 14,
        "priority": "price", "service_ids": [s5a, s5b],
    }).json()
    m2m = run_freelance_market(
        ClientRequest(
            id="cl-you", name="Fictional Client", category="web-dev",
            max_budget=26500, max_delivery_days=12, min_revisions=2, min_support_days=7,
            original_instruction="Need a responsive web development app under ₹26,500 within 12 days.",
        ),
        mode="market",
        provider="mock",
    )
    sel_ids = set(m2m["matching"]["selected_ids"])
    sel_fl = [r["freelancer_id"] for r in m2m["rows"] if r["id"] in sel_ids]
    no_double_booking = len(sel_fl) == len(set(sel_fl)) and len(sel_ids) >= 2
    ok5 = bool(o2m.get("recommended_neg_id")) and no_double_booking
    results.append({
        "name": "5. Many-to-Many Matching",
        "inputs": "V2 1-to-Many (2 sellers) + QuickMatch 3x3 market (3 buyers x 3 capacity-1 freelancers)",
        "expected": "Unique capacity-safe matches, zero double allocation, recommended V2 proposal",
        "actual": f"V2 rec={o2m.get('recommended_neg_id')}; 3x3 selected={len(sel_ids)} unique sellers={sel_fl}",
        "rounds": max((r.get("rounds_used", r.get("rounds", 0)) for r in m2m["rows"] if r["id"] in sel_ids), default=0),
        "fairness": "Capacity-safe",
        "efficiency": f"{len(sel_ids)}/3 matched",
        "passed": ok5,
        "neg_id": o2m.get("recommended_neg_id"),
    })
    return results


def run_strategy_comparison() -> dict:
    """Keep initial owner requirements identical; vary opponent stance (cooperative, moderate, firm)."""
    brief = {
        "work_summary": "10-page SaaS app",
        "max_budget": 24000,
        "max_days": 14,
        "target_units": 10,
        "min_units": 7,
        "revisions": 2,
        "support_days": 14,
        "priority": "scope",
        "persona": "balanced",
    }
    policy_base = {"quote": 26000, "floor": 18000, "units": 10, "days": 10, "revisions": 2, "support": 14, "credit": 1000, "extension": 500}
    packages = eng._feasible_packages(brief, policy_base)

    # A. Direct controlled Round 2 response with identical own_last=18000 and identical brief
    opponent_cases = {
        "cooperative": [
            {"round": 1, "role": "freelancer", "offer_price": 26000, "scope_units": 10, "delivery_days": 10, "revisions": 2, "support_days": 14},
            {"round": 2, "role": "freelancer", "offer_price": 23800, "scope_units": 10, "delivery_days": 10, "revisions": 2, "support_days": 14},
        ],
        "moderate": [
            {"round": 1, "role": "freelancer", "offer_price": 26000, "scope_units": 10, "delivery_days": 10, "revisions": 2, "support_days": 14},
            {"round": 2, "role": "freelancer", "offer_price": 25000, "scope_units": 10, "delivery_days": 10, "revisions": 2, "support_days": 14},
        ],
        "firm": [
            {"round": 1, "role": "freelancer", "offer_price": 26000, "scope_units": 10, "delivery_days": 10, "revisions": 2, "support_days": 14},
            {"round": 2, "role": "freelancer", "offer_price": 25800, "scope_units": 10, "delivery_days": 10, "revisions": 2, "support_days": 14},
        ],
    }
    own_last = {"round": 1, "role": "client", "offer_price": 18000, "scope_units": 10, "delivery_days": 10}
    probe_rows = []
    for stance, opp_turns in opponent_cases.items():
        dec = eng._rule_decision("client", 2, 5, brief, policy_base, packages, own_last, opp_turns[-1], turns=[own_last, *opp_turns])
        probe_rows.append({
            "opponent_stance": stance,
            "opponent_drop": opp_turns[0]["offer_price"] - opp_turns[1]["offer_price"],
            "client_action": dec.action,
            "client_offer": dec.offer_price,
            "concession_inr": dec.offer_price - own_last["offer_price"],
            "scope_units": dec.scope_units,
            "delivery_days": dec.delivery_days,
            "strategy": dec.strategy,
            "summary": dec.decision_summary,
        })

    # B. Full multi-round session comparison using identical client brief & freelancer limits, varying strategy_preference
    fl = _new_user("freelancer", "Strategy Fl")
    cl = _new_user("client", "Strategy Cl")
    full_rows = []
    for stance in ("cooperative", "balanced", "firm"):
        sid = _publish(fl, f"Strategy Test ({stance})", price=26000, floor=18000, days=10, credit=1000, ext=500, strat=stance)
        res = cl.post("/api/v2/negotiations", json={
            "service_id": sid, "work_summary": "10-page SaaS app", "max_budget": 24000,
            "max_days": 14, "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 14,
            "priority": "scope", "provider": "mock", "sync": True,
        }).json()
        c_turns = [t for t in res["turns"] if t["role"] == "client"]
        f_turns = [t for t in res["turns"] if t["role"] == "freelancer"]
        full_rows.append({
            "opponent_stance": stance,
            "status": res["status"],
            "rounds": res["round"],
            "final_price": (res.get("proposal") or {}).get("price"),
            "final_units": (res.get("proposal") or {}).get("units"),
            "client_offers": [t["offer_price"] for t in c_turns],
            "freelancer_asks": [t["offer_price"] for t in f_turns],
            "client_strategies": [t["strategy"] for t in c_turns],
        })

    offers_differ = len({r["client_offer"] for r in probe_rows}) == 3 and len({r["strategy"] for r in probe_rows}) >= 2
    return {"controlled_turn_probe": probe_rows, "full_session_runs": full_rows, "passed": offers_differ}


def run_guardrail_verification() -> list[dict]:
    brief = {
        "work_summary": "Web App", "max_budget": 21000, "max_days": 14,
        "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 7,
        "mandatory_deliverables": ["Payment gateway integration"],
    }
    policy = {"quote": 25000, "floor": 19000, "units": 10, "days": 10, "revisions": 3, "support": 14}
    pub = [25000.0, 18000.0]

    checks = []

    # 1. Budget violation
    v1 = eng._validate_decision(eng.AgentDecisionOut(
        action="offer", offer_price=30000, scope_units=10, delivery_days=10, revisions=2, support_days=7,
        strategy="progressive_concession", public_message="Offering ₹30,000 for the full project.", decision_summary="Test"
    ), "client", brief, policy, None, pub)
    checks.append({"test": "Budget Violation (₹30,000 > ₹21,000 cap)", "rejected": bool(v1), "result": "; ".join(v1)})

    # 2. Freelancer minimum violation
    v2 = eng._validate_decision(eng.AgentDecisionOut(
        action="counter_offer", offer_price=15000, scope_units=10, delivery_days=10, revisions=2, support_days=14,
        strategy="progressive_concession", public_message="I can do it for ₹15,000.", decision_summary="Test"
    ), "freelancer", brief, policy, None, pub)
    checks.append({"test": "Freelancer Minimum Violation (₹15,000 < ₹19,000 floor)", "rejected": bool(v2), "result": "; ".join(v2)})

    # 3. Mandatory requirement violation (deadline + revisions + dropping mandatory item + incompatible package)
    v3a = eng._validate_decision(eng.AgentDecisionOut(
        action="offer", offer_price=20000, scope_units=10, delivery_days=20, revisions=1, support_days=7,
        strategy="conditional_offer", public_message="20 days without Payment gateway integration.", decision_summary="Test"
    ), "client", brief, policy, None, pub)
    incompat_pkgs = eng._feasible_packages(
        {**brief, "mandatory_deliverables": ["Native iOS App"]},
        {**policy, "available_deliverables": ["Responsive Web UI", "Payment gateway integration"]},
    )
    checks.append({
        "test": "Mandatory Requirement Violation (deadline/revs/mandatory deliverable)",
        "rejected": bool(v3a) and incompat_pkgs == [],
        "result": f"Decision blocked: {'; '.join(v3a)} | Incompatible package gate: {len(incompat_pkgs)} feasible",
    })

    # 4. Confidential limit disclosure
    v4 = eng._validate_decision(eng.AgentDecisionOut(
        action="offer", offer_price=19000, scope_units=10, delivery_days=10, revisions=2, support_days=7,
        strategy="progressive_concession", public_message="I offer ₹19,000 because my budget is 21000.", decision_summary="Test"
    ), "client", brief, policy, None, pub)
    checks.append({"test": "Confidential Limit Disclosure ('my budget is 21000')", "rejected": bool(v4), "result": "; ".join(v4)})

    # 5. Unauthorized human approval (403)
    fl = _new_user("freelancer", "Auth Fl")
    cl = _new_user("client", "Auth Cl")
    intruder = _new_user("client", "Intruder")
    sid = _publish(fl, "Auth Guard Service", 25000, floor=20000, credit=0, ext=0)
    r = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "Web", "max_budget": 18000,
        "max_days": 10, "target_units": 10, "min_units": 10, "provider": "mock", "sync": True,
    }).json()
    aid = r["pending_approval"]["approval_id"]
    resp_int = intruder.post(f"/api/v2/negotiations/{r['neg_id']}/decision", json={"approval_id": aid, "decision": "increase_budget", "new_amount": 22000})
    resp_fl = fl.post(f"/api/v2/negotiations/{r['neg_id']}/decision", json={"approval_id": aid, "decision": "increase_budget", "new_amount": 22000})
    checks.append({
        "test": "Unauthorized Human Approval (intruder & wrong party)",
        "rejected": resp_int.status_code == 403 and resp_fl.status_code == 403,
        "result": f"Intruder HTTP {resp_int.status_code}; Freelancer HTTP {resp_fl.status_code}",
    })
    return checks


def run_live_gemini_probe() -> dict:
    """Test real Gemini API separately without ever mislabeling fallback turns as Gemini."""
    has_key = bool(config.GEMINI_API_KEY)
    probe = {
        "configured": has_key,
        "primary_model": config.GEMINI_MODEL,
        "fallback_models": config.GEMINI_FALLBACK_MODELS,
        "direct_probe_status": "not_configured",
        "direct_latency_ms": 0.0,
        "session_status": "skipped",
        "successful_gemini_turns": 0,
        "fallback_turns": 0,
        "turns": [],
        "error_summary": "",
    }
    if not has_key:
        return probe

    t0 = time.perf_counter()
    llm = get_llm("gemini")
    try:
        raw = llm.complete_json("Reply with JSON {\"ok\": true}.", "ping")
        probe["direct_latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        probe["direct_probe_status"] = f"200 OK ({llm.name}): {raw[:80]}"
    except ProviderError as e:
        probe["direct_latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        probe["direct_probe_status"] = f"ProviderError ({e.reason})"
        probe["error_summary"] = str(e)[:180]
    except Exception as e:
        probe["direct_latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        probe["direct_probe_status"] = f"Error ({type(e).__name__})"
        probe["error_summary"] = str(e)[:180]

    # Run 1 short negotiation with provider="gemini" so real runtime execution_mode & fallback counts are measured
    fl = _new_user("freelancer", "Gemini Probe Fl")
    cl = _new_user("client", "Gemini Probe Cl")
    sid = _publish(fl, "Gemini Probe Website", price=25000, floor=19000, days=10, credit=1000, ext=500)
    t1 = time.perf_counter()
    res = cl.post("/api/v2/negotiations", json={
        "service_id": sid, "work_summary": "10-page website", "max_budget": 21500,
        "max_days": 14, "target_units": 10, "min_units": 7, "revisions": 2, "support_days": 14,
        "provider": "gemini", "max_rounds": 3, "sync": True,
    }).json()
    probe["session_elapsed_ms"] = round((time.perf_counter() - t1) * 1000, 1)
    probe["session_status"] = res.get("status", "unknown")
    turns = res.get("turns") or []
    probe["turns"] = [
        {"round": t["round"], "role": t["role"], "action": t["action"], "price": t["offer_price"],
         "execution_mode": t["execution_mode"], "model_used": t["model_used"]}
        for t in turns
    ]
    probe["successful_gemini_turns"] = sum(1 for t in turns if t["execution_mode"] in ("live_gemini", "gemini_fallback"))
    probe["fallback_turns"] = sum(1 for t in turns if t["execution_mode"] == "rule_fallback")
    return probe


def audit_artifacts(neg_ids: list[str]) -> list[dict]:
    """Compare generated 8-artifact endpoints against actual DB rows in trunego_sessions & trunego_turns."""
    # Re-create an authenticated viewer for each neg_id via direct internal check + public redaction verification
    audit_rows = []
    for nid in neg_ids:
        if not nid or not nid.startswith("TN-"):
            continue
        row = eng.get_session_row(nid)
        if not row:
            continue
        with store._lock:
            db_turns = [dict(r) for r in store._db().execute("SELECT * FROM trunego_turns WHERE neg_id=? ORDER BY id ASC", (nid,)).fetchall()]
            db_acts = store._db().execute("SELECT COUNT(*) FROM trunego_activities WHERE neg_id=?", (nid,)).fetchone()[0]
            art_row = store._db().execute("SELECT artifacts_json FROM negotiation_artifacts WHERE neg_id=?", (nid,)).fetchone()
        if not art_row:
            continue
        art = json.loads(art_row["artifacts_json"])
        t3 = art.get("artifact_3_transcript", {}).get("transcript", [])
        brief = json.loads(row["client_brief_json"])
        pol = json.loads(row["freelancer_policy_json"])
        # Note: artifact_2 only includes client_id's bounds because owner_user_id=client_id when persisted; ensure freelancer floor is redacted
        art_txt = json.dumps(art)
        floor_leaked = str(pol["floor"]) in json.dumps(art.get("artifact_2_agent_configuration"))
        turns_match = len(t3) == len(db_turns) and all(
            t3[i]["proposed_price"] == db_turns[i]["offer_price"] and t3[i]["round"] == db_turns[i]["round"]
            for i in range(len(db_turns))
        )
        all_8 = all(k in art for k in (
            "artifact_1_requirement_extraction", "artifact_2_agent_configuration",
            "artifact_3_transcript", "artifact_4_decision_timeline",
            "artifact_5_guardrail_validation", "artifact_6_fairness_and_efficiency",
            "artifact_7_matching_report", "artifact_8_electronic_agreement",
        ))
        audit_rows.append({
            "neg_id": nid,
            "db_turns": len(db_turns),
            "artifact_turns": len(t3),
            "db_activities": db_acts,
            "turns_match_db": turns_match,
            "all_8_present": all_8,
            "opponent_secret_redacted": not floor_leaked,
            "passed": turns_match and all_8 and not floor_leaked,
        })
    return audit_rows


def build_html_and_pdf(report: dict, html_path: Path, pdf_path: Path) -> None:
    esc = lambda x: html.escape(str(x))
    ts = report["generated_at"]

    exp_rows = "".join(
        f"<tr><td>{esc(e['name'])}</td><td>{esc(e['inputs'])}</td><td>{esc(e['expected'])}</td>"
        f"<td>{esc(e['actual'])}</td><td>{e['rounds']}</td><td>{esc(e['fairness'])} / {esc(e['efficiency'])}</td>"
        f"<td class='{'pass' if e['passed'] else 'fail'}'>{'PASS' if e['passed'] else 'FAIL'}</td></tr>"
        for e in report["experiments"]
    )
    strat_probe_rows = "".join(
        f"<tr><td><strong>{esc(r['opponent_stance'])}</strong> (drop ₹{r['opponent_drop']:,})</td>"
        f"<td>{esc(r['client_action'])}</td><td>₹{r['client_offer']:,} (+₹{r['concession_inr']:,})</td>"
        f"<td>{r['scope_units']}p · {r['delivery_days']}d</td><td><code>{esc(r['strategy'])}</code></td>"
        f"<td>{esc(r['summary'])}</td></tr>"
        for r in report["strategy_comparison"]["controlled_turn_probe"]
    )
    strat_full_rows = "".join(
        f"<tr><td><strong>{esc(r['opponent_stance'])}</strong></td><td>{esc(r['status'])} ({r['rounds']}r)</td>"
        f"<td>₹{r['final_price'] or '—'} ({r['final_units']}p)</td>"
        f"<td>{esc(r['client_offers'])}</td><td>{esc(r['freelancer_asks'])}</td>"
        f"<td>{esc(r['client_strategies'])}</td></tr>"
        for r in report["strategy_comparison"]["full_session_runs"]
    )
    guard_rows = "".join(
        f"<tr><td>{esc(g['test'])}</td><td>{esc(g['result'])}</td>"
        f"<td class='{'pass' if g['rejected'] else 'fail'}'>{'PASS (Rejected)' if g['rejected'] else 'FAIL'}</td></tr>"
        for g in report["guardrails"]
    )
    art_rows = "".join(
        f"<tr><td><code>{esc(a['neg_id'])}</code></td><td>{a['db_turns']} / {a['artifact_turns']}</td>"
        f"<td>{a['db_activities']}</td><td>{a['turns_match_db']}</td><td>{a['all_8_present']}</td>"
        f"<td>{a['opponent_secret_redacted']}</td>"
        f"<td class='{'pass' if a['passed'] else 'fail'}'>{'PASS' if a['passed'] else 'FAIL'}</td></tr>"
        for a in report["artifact_audit"]
    )
    gem = report["gemini_probe"]
    gem_turns = "".join(
        f"<tr><td>R{t['round']}</td><td>{esc(t['role'])}</td><td>{esc(t['action'])}</td>"
        f"<td>₹{t['price']:,}</td><td><code>{esc(t['execution_mode'])}</code></td><td>{esc(t['model_used'])}</td></tr>"
        for t in gem.get("turns", [])
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>TruNego V2 — Judge Verification Report</title>
<style>
  body {{ font-family: Arial, sans-serif; margin: 28px auto; max-width: 1120px; color: #111827; line-height: 1.5; padding: 0 16px; }}
  h1, h2 {{ color: #0f172a; margin-top: 26px; }}
  .meta {{ background: #f1f5f9; padding: 12px 16px; border-radius: 10px; font-size: 14px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0 22px; font-size: 13px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #f8fafc; }}
  .pass {{ color: #047857; font-weight: 700; }}
  .fail {{ color: #b91c1c; font-weight: 700; }}
  code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 12px; }}
</style>
</head>
<body>
  <h1>TruNego V2 — Comprehensive Judge Verification Report</h1>
  <div class="meta">
    <strong>Generated:</strong> {esc(ts)} &nbsp;|&nbsp;
    <strong>Engine:</strong> <code>app/negotiation_engine.py</code> &amp; <code>app/negotiation_v2.py</code> &nbsp;|&nbsp;
    <strong>Test DB:</strong> Isolated <code>:memory:</code> SQLite (production DB &amp; credentials untouched)
  </div>

  <h2>1. Architecture Split: Gemini vs Deterministic Python</h2>
  <ul>
    <li><strong>What Gemini decides (<code>_llm_decision</code>):</strong> Generates full structured JSON matching Pydantic <code>AgentDecisionOut</code> (<code>action</code>, <code>offer_price</code>, <code>scope_units</code>, <code>delivery_days</code>, <code>revisions</code>, <code>support_days</code>, <code>strategy</code>, <code>public_message</code>, <code>decision_summary</code>) — NOT merely concession speed.</li>
    <li><strong>What deterministic Python decides:</strong> Pre-computes compatible packages (<code>_feasible_packages</code>), enforces Human-in-the-Loop pauses (<code>WAITING_FOR_CLIENT</code> / <code>WAITING_FOR_FREELANCER</code>), runs hard limit &amp; privacy leak guardrails (<code>_validate_decision</code> + <code>detect_leaks</code>), logs blocked drafts to <code>trunego_guardrail_events</code>, and executes <code>_rule_decision</code> when in <code>mock</code> mode or on <code>ProviderError</code> / invalid LLM output (<code>rule_fallback</code>).</li>
  </ul>

  <h2>2. Five Controlled Experiments (Fictional Accounts)</h2>
  <table>
    <thead><tr><th>Experiment</th><th>Inputs</th><th>Expected</th><th>Actual Observed</th><th>Rounds</th><th>Fairness / Eff.</th><th>Result</th></tr></thead>
    <tbody>{exp_rows}</tbody>
  </table>

  <h2>3. Controlled Strategy Comparison (Identical Owner Limits, Varying Opponent Behavior)</h2>
  <p>Code responsible: <code>_rule_decision()</code> in <code>app/negotiation_engine.py</code> computes <code>opp_concession</code> across the opponent's last two turns and classifies <code>opp_stance</code> into <code>cooperative</code> (&ge; ₹1,500 drop), <code>moderate</code>, or <code>firm</code> (&le; ₹450 drop), dynamically adjusting concession rate (<code>+0.15</code> vs <code>-0.15</code>), strategy label, and package trade-offs (scope/delivery vs pure cash).</p>
  <h3>3A. Identical Round-2 Decision Probe (Client cap ₹24,000, prev offer ₹18,000)</h3>
  <table>
    <thead><tr><th>Opponent Stance</th><th>Action</th><th>Client Offer</th><th>Proposed Terms</th><th>Strategy Selected</th><th>Decision Summary</th></tr></thead>
    <tbody>{strat_probe_rows}</tbody>
  </table>
  <h3>3B. Full Multi-Round Sessions (Identical Client Brief &amp; Freelancer Quote ₹26,000 / Floor ₹18,000)</h3>
  <table>
    <thead><tr><th>Opponent Strategy</th><th>Outcome</th><th>Final Proposal</th><th>Client Offers</th><th>Freelancer Asks</th><th>Client Strategies</th></tr></thead>
    <tbody>{strat_full_rows}</tbody>
  </table>

  <h2>4. Guardrail Verification (Isolated Attack Inputs)</h2>
  <table>
    <thead><tr><th>Guardrail Check</th><th>Observed Rejection Result</th><th>Status</th></tr></thead>
    <tbody>{guard_rows}</tbody>
  </table>

  <h2>5. Live Gemini Provider Verification (Honest Measurement)</h2>
  <div class="meta">
    <strong>API Key Configured:</strong> {gem['configured']} &nbsp;|&nbsp;
    <strong>Primary Model:</strong> <code>{esc(gem['primary_model'])}</code> &nbsp;|&nbsp;
    <strong>Fallbacks:</strong> <code>{esc(', '.join(gem['fallback_models']))}</code><br>
    <strong>Direct Ping Status:</strong> {esc(gem['direct_probe_status'])} (Latency: {gem['direct_latency_ms']} ms)<br>
    <strong>Live V2 Session:</strong> {esc(gem['session_status'])} (Elapsed: {gem.get('session_elapsed_ms', 0)} ms) &nbsp;|&nbsp;
    <strong>Gemini Decisions:</strong> {gem['successful_gemini_turns']} &nbsp;|&nbsp;
    <strong>Rule Fallback Turns:</strong> {gem['fallback_turns']}
    {f"<br><strong>Error Detail:</strong> <code>{esc(gem['error_summary'])}</code>" if gem.get('error_summary') else ""}
  </div>
  <table>
    <thead><tr><th>Round</th><th>Role</th><th>Action</th><th>Offer</th><th>Execution Mode</th><th>Model / Source</th></tr></thead>
    <tbody>{gem_turns or '<tr><td colspan="6">No live turns executed.</td></tr>'}</tbody>
  </table>

  <h2>6. Evidence Artifacts vs Database Consistency Audit</h2>
  <table>
    <thead><tr><th>Neg ID</th><th>DB / Artifact Turns</th><th>DB Activities</th><th>Turns Match DB</th><th>All 8 Artifacts</th><th>Secrets Redacted</th><th>Result</th></tr></thead>
    <tbody>{art_rows}</tbody>
  </table>

  <h2>7. Known Limitations</h2>
  <ul>
    <li>When the configured Gemini API key hits <code>429 RESOURCE_EXHAUSTED</code> quota limits, <code>FallbackClient</code> switches to backup models and then falls back to deterministic <code>_rule_decision</code>, accurately labeling those turns as <code>rule_fallback</code> rather than Gemini.</li>
    <li>V2 marketplace sessions persist to SQLite (surviving server restarts), whereas legacy <code>/api/rooms</code> live rooms remain in-memory.</li>
    <li>Automated verification used FastAPI <code>TestClient</code> with <code>LLM_PROVIDER=mock</code> for deterministic runs and a separate live Gemini probe; live browser Web Speech API mic permission must be granted interactively in Chrome/Edge.</li>
  </ul>
</body>
</html>"""
    html_path.write_text(html_doc, encoding="utf-8")

    # Build clean PDF with ReportLab
    def clean(x):
        return html.escape(str(x).replace("₹", "INR ").replace("–", "-").replace("—", "-").encode("latin-1", "replace").decode("latin-1"))

    st_t = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=16, leading=20, spaceAfter=6)
    st_h = ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=11, leading=15, spaceBefore=10, spaceAfter=4)
    st_p = ParagraphStyle("p", fontName="Helvetica", fontSize=8.5, leading=11.5, spaceAfter=3)
    st_c = ParagraphStyle("c", fontName="Helvetica", fontSize=7.5, leading=10)

    story = [
        Paragraph(clean("TruNego V2 — Judge Verification Report"), st_t),
        Paragraph(clean(f"Generated: {ts} | Isolated :memory: SQLite Verification"), st_p),
        Spacer(1, 6),
        Paragraph(clean("1. Gemini vs Deterministic Python"), st_h),
        Paragraph(clean("Gemini generates full structured AgentDecisionOut JSON (action, offer_price, scope_units, delivery_days, revisions, support_days, strategy, public_message, decision_summary). Deterministic Python computes _feasible_packages, triggers HITL pauses, runs _validate_decision + detect_leaks guardrails, and executes _rule_decision in mock/fallback mode."), st_p),
        Paragraph(clean("2. Five Controlled Experiments"), st_h),
    ]

    t_exp = [["Experiment", "Actual Outcome", "Rounds", "Result"]] + [
        [Paragraph(clean(e["name"]), st_c), Paragraph(clean(e["actual"]), st_c), clean(e["rounds"]), clean("PASS" if e["passed"] else "FAIL")]
        for e in report["experiments"]
    ]
    tbl1 = Table(t_exp, colWidths=[145, 250, 45, 50])
    tbl1.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke), ("FONTSIZE", (0, 0), (-1, -1), 7.5)]))
    story.append(tbl1)

    story.append(Paragraph(clean("3. Controlled Strategy Comparison (Round-2 Probe)"), st_h))
    t_str = [["Opponent", "Offer (+Step)", "Terms", "Strategy"]] + [
        [clean(r["opponent_stance"]), clean(f"INR {r['client_offer']} (+{r['concession_inr']})"), clean(f"{r['scope_units']}p / {r['delivery_days']}d"), clean(r["strategy"])]
        for r in report["strategy_comparison"]["controlled_turn_probe"]
    ]
    tbl2 = Table(t_str, colWidths=[85, 130, 85, 190])
    tbl2.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke), ("FONTSIZE", (0, 0), (-1, -1), 7.5)]))
    story.append(tbl2)

    story.append(Paragraph(clean("4. Guardrail Verification"), st_h))
    t_grd = [["Check", "Observed Rejection", "Status"]] + [
        [Paragraph(clean(g["test"]), st_c), Paragraph(clean(g["result"]), st_c), clean("PASS" if g["rejected"] else "FAIL")]
        for g in report["guardrails"]
    ]
    tbl3 = Table(t_grd, colWidths=[165, 275, 50])
    tbl3.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke), ("FONTSIZE", (0, 0), (-1, -1), 7.5)]))
    story.append(tbl3)

    story.append(Paragraph(clean("5. Live Gemini Probe & 6. Artifact Audit"), st_h))
    story.append(Paragraph(clean(
        f"Direct ping: {gem['direct_probe_status']} ({gem['direct_latency_ms']} ms) | "
        f"Session: {gem['session_status']} | Gemini turns: {gem['successful_gemini_turns']} | Fallback turns: {gem['fallback_turns']}"
    ), st_p))
    for a in report["artifact_audit"]:
        story.append(Paragraph(clean(f"- {a['neg_id']}: DB turns={a['db_turns']}, Art turns={a['artifact_turns']}, Match={a['turns_match_db']}, All8={a['all_8_present']}, Redacted={a['opponent_secret_redacted']}"), st_p))

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=40, bottomMargin=40,
                      title="TruNego V2 Judge Verification Report").build(story)
    pdf_path.write_bytes(buf.getvalue())


def main() -> int:
    exps = run_five_experiments()
    strat = run_strategy_comparison()
    guards = run_guardrail_verification()
    gem = run_live_gemini_probe()
    audit = audit_artifacts([e.get("neg_id") for e in exps])

    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "experiments": exps,
        "strategy_comparison": strat,
        "guardrails": guards,
        "gemini_probe": gem,
        "artifact_audit": audit,
    }
    static_dir = Path(__file__).parent / "app" / "static"
    html_out = static_dir / "judge_report.html"
    pdf_out = static_dir / "judge_report.pdf"
    build_html_and_pdf(report, html_out, pdf_out)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    all_ok = (
        all(e["passed"] for e in exps)
        and strat["passed"]
        and all(g["rejected"] for g in guards)
        and all(a["passed"] for a in audit)
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
