"""Negotiation Artifacts persistence (SQLite append-only audit), redaction, and PDF/JSON export."""
import csv
import io
import json
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response

from . import marketplace_store as ms
from . import rooms, store

router = APIRouter(prefix="/api/artifacts", tags=["Negotiation Artifacts"])

_ARTIFACT_SCHEMA = """
CREATE TABLE IF NOT EXISTS negotiation_artifacts (
  neg_id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  owner_user_id INTEGER,
  client_user_id INTEGER,
  freelancer_user_id INTEGER,
  artifacts_json TEXT NOT NULL,
  private_meta_json TEXT NOT NULL DEFAULT '{}',
  created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS negotiation_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  neg_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  event_type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS constraint_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  neg_id TEXT NOT NULL,
  pair_id TEXT NOT NULL,
  check_name TEXT NOT NULL,
  passed INTEGER NOT NULL,
  category TEXT,
  created REAL NOT NULL
);
"""


def init_artifact_schema() -> None:
    with store._lock:
        store._db().executescript(_ARTIFACT_SCHEMA)
        store._db().commit()


def save_run_artifacts(
    neg_id: str,
    source: str,
    artifacts: dict,
    events: list[dict],
    checks: list[dict],
    owner_user_id: Optional[int] = None,
    client_user_id: Optional[int] = None,
    freelancer_user_id: Optional[int] = None,
    private_meta: Optional[dict] = None,
) -> None:
    init_artifact_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        db.execute(
            "INSERT OR REPLACE INTO negotiation_artifacts "
            "(neg_id, source, owner_user_id, client_user_id, freelancer_user_id, artifacts_json, private_meta_json, created) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                neg_id, source, owner_user_id, client_user_id, freelancer_user_id,
                json.dumps(artifacts, ensure_ascii=False, default=str),
                json.dumps(private_meta or {}, ensure_ascii=False, default=str),
                now,
            ),
        )
        for idx, ev in enumerate(events):
            db.execute(
                "INSERT INTO negotiation_events (neg_id, seq, event_type, payload_json, created) VALUES (?,?,?,?,?)",
                (neg_id, idx, ev.get("type", "event"), json.dumps(ev, ensure_ascii=False, default=str), now),
            )
        for chk in checks:
            db.execute(
                "INSERT INTO constraint_checks (neg_id, pair_id, check_name, passed, category, created) VALUES (?,?,?,?,?,?)",
                (neg_id, chk.get("pair_id", ""), chk.get("check_name", ""), 1 if chk.get("passed", True) else 0,
                 chk.get("category"), now),
            )
        db.commit()


def build_freelance_artifacts(extracted: dict, original_instruction: str, run_result: dict) -> tuple[dict, list[dict], list[dict]]:
    """Build all 8 redacted artifacts from a run_freelance_market() result."""
    rows = run_result["rows"]
    selected = set(run_result["selected"])
    primary_row = next((r for r in rows if r["id"] in selected and r["client_id"] == "cl-you"), None)
    if not primary_row:
        primary_row = next((r for r in rows if r["client_id"] == "cl-you"), rows[0])

    # Artifact 1 — Requirement Extraction
    art1 = {
        "original_instruction": original_instruction,
        "extracted_requirements": {k: v for k, v in extracted.items() if k != "maximum_budget"},
        "priority_classification": extracted.get("priority_weights", {}),
        "mandatory_conditions": extracted.get("mandatory_deliverables", []),
        "flexible_conditions": extracted.get("optional_deliverables", []),
        "extraction_method": extracted.get("extraction_method", "deterministic"),
        "provider": run_result["provider"],
        "note": "Confidential maximum budget is redacted from public/judge artifacts.",
    }

    # Artifact 2 — Agent Configuration (private limits redacted for public view)
    art2 = {
        "agents": [
            {
                "agent_id": f"agent-{c['id']}",
                "role": "client",
                "owner_identity": c["name"],
                "strategy": f"Objective-driven ({c['objective']})",
                "authorized_boundaries": "Private max budget & constraint bounds (owner-only; redacted)",
            }
            for c in run_result["clients"]
        ] + [
            {
                "agent_id": f"agent-{f['id']}",
                "role": "freelancer",
                "owner_identity": f["name"],
                "strategy": "Scope-price adaptive & floor-protected",
                "authorized_boundaries": f"Capacity {f['capacity']}, listed ₹{f['listed_price']:,} (confidential min rate redacted)",
            }
            for f in run_result["freelancers"]
        ]
    }

    # Artifact 3 — Complete Negotiation Transcript
    art3 = {
        "focus_pair": primary_row["id"],
        "transcript": primary_row["turns"],
        "all_pairs_turn_counts": {r["id"]: len(r["turns"]) for r in rows},
    }

    # Artifact 4 — Decision Timeline
    art4 = {
        "focus_pair": primary_row["id"],
        "timeline": primary_row["timeline"] or [
            {"round": 0, "actor": "Eligibility Gate", "explanation": primary_row.get("reason") or "Ineligible"}
        ],
    }

    # Artifact 5 — Guardrail Validation
    checks_summary = []
    db_checks = []
    for r in rows:
        gc = r["guardrail_checks"]
        checks_summary.append({"pair_id": r["id"], **gc})
        db_checks.append({"pair_id": r["id"], "check_name": "price_limit_compliance", "passed": gc["price_limit_compliance"], "category": None})
        db_checks.append({"pair_id": r["id"], "check_name": "confidentiality_checks", "passed": gc["confidentiality_checks"], "category": None})
        if r.get("rejection_category"):
            db_checks.append({"pair_id": r["id"], "check_name": "eligibility", "passed": False, "category": r["rejection_category"]})
    art5 = {
        "checks": checks_summary,
        "total_blocked_drafts": sum(r["guardrail_checks"]["blocked_drafts"] for r in rows),
        "note": "Redacted violation categories only; confidential limits and rejected private drafts are never exposed.",
    }

    # Artifact 6 — Fairness & Efficiency
    art6 = {
        "outcome": primary_row["status"],
        "rounds_used": primary_row["rounds"],
        "elapsed_seconds": run_result["elapsed_seconds"],
        "initial_comparable_offer": primary_row["listed_price"] if not primary_row["scope_changes"] else None,
        "final_agreed_price": primary_row.get("agreed_price"),
        "comparable_savings": primary_row.get("comparable_savings"),
        "fairness_band": primary_row.get("fairness_band", "Not applicable"),
        "efficiency_score": primary_row.get("efficiency_score"),
        "mandatory_requirements_satisfied": primary_row.get("mandatory_satisfied", False),
        "scope_changes": primary_row.get("scope_changes", []),
        "constraint_violations": sum(len(r["guardrail_checks"]["violation_categories"]) for r in rows),
        "calculation_notes": (
            "Fairness band is coarse (High/Moderate/Asymmetric) to prevent reconstructing secret limits. "
            "Savings are omitted whenever optional scope was reduced."
        ),
    }

    # Artifact 7 — Matching Report
    art7 = {
        "eligible_clients": [c["name"] for c in run_result["clients"]],
        "eligible_freelancers": [f["name"] for f in run_result["freelancers"]],
        "matrix": [
            {
                "pair_id": r["id"],
                "client": r["client_name"],
                "freelancer": r["freelancer_name"],
                "status": "matched" if r["id"] in selected else ("alternative" if r["status"] == "deal" else r["status"]),
                "agreed_price": r.get("agreed_price"),
                "rounds": r["rounds"],
                "rejection_category": r.get("rejection_category"),
            }
            for r in rows
        ],
        "selected_matches": list(selected),
        "capacity_validation": run_result["matching"]["capacity_valid"],
        "matching_objective": run_result["matching"]["objective"],
    }

    # Artifact 8 — Electronic Agreement
    art8 = {
        "agreements": run_result["agreements"],
        "note": "Content SHA-256 hash is a consistency fingerprint, not independent proof of legal authenticity.",
    }

    artifacts = {
        "neg_id": run_result["run_id"],
        "timestamp": run_result["timestamp"],
        "source": "quickmatch_freelance",
        "artifact_1_requirement_extraction": art1,
        "artifact_2_agent_configuration": art2,
        "artifact_3_transcript": art3,
        "artifact_4_decision_timeline": art4,
        "artifact_5_guardrail_validation": art5,
        "artifact_6_fairness_and_efficiency": art6,
        "artifact_7_matching_report": art7,
        "artifact_8_electronic_agreement": art8,
    }
    events = [{"type": "turn", "pair_id": r["id"], **t} for r in rows for t in r["turns"]]
    return artifacts, events, db_checks


def build_marketplace_artifacts(proj: dict, user_id: int) -> dict:
    """Build all 8 redacted artifacts on the fly for a TruWork marketplace project."""
    room = rooms.ROOMS.get(proj["room_code"])
    turns = []
    blocked_count = 0
    if room:
        with room.lock:
            for ev in room.events:
                if ev["type"] == "turn":
                    t = ev["entry"]
                    turns.append({
                        "round": t["round"],
                        "sender_role": "client" if t["role"] == "buyer" else "freelancer",
                        "message": t["message"],
                        "proposed_price": t.get("offer"),
                        "proposed_conditions": t.get("terms") or {},
                        "action": t["action"],
                        "provider": "fallback" if t.get("fallback") else (proj.get("provider") or "mock"),
                        "fallback": bool(t.get("fallback")),
                    })
                elif ev["type"] == "blocked" and (
                    (ev.get("role") == "buyer" and proj["client_id"] == user_id)
                    or (ev.get("role") == "seller" and proj["freelancer_id"] == user_id)
                ):
                    blocked_count += 1

    fs = proj.get("fairness_summary") or {}
    agr = ms.get_latest_agreement(proj["id"])
    viewer_role = "client" if proj["client_id"] == user_id else "freelancer"
    return {
        "neg_id": f"TW-PROJ-{proj['id']}",
        "timestamp": datetime.fromtimestamp(proj["updated"], timezone.utc).strftime("%d %b %Y, %H:%M UTC"),
        "source": "truwork_marketplace",
        "artifact_1_requirement_extraction": {
            "project_title": proj["title"],
            "description": proj["description"],
            "agreed_terms": proj.get("agreed_terms") or {},
            "note": "Private owner limits are stored per side and redacted.",
        },
        "artifact_2_agent_configuration": {
            "viewer_role": viewer_role,
            "agents": [
                {"agent_id": f"client-{proj['client_id']}", "role": "client", "owner_identity": proj["client_name"],
                 "authorized_boundaries": "Your private brief" if viewer_role == "client" else "Redacted"},
                {"agent_id": f"freelancer-{proj['freelancer_id']}", "role": "freelancer", "owner_identity": proj["freelancer_name"],
                 "authorized_boundaries": "Your private brief" if viewer_role == "freelancer" else "Redacted"},
            ],
        },
        "artifact_3_transcript": {"room_code": proj["room_code"], "transcript": turns},
        "artifact_4_decision_timeline": {
            "timeline": [
                {"round": t["round"], "actor": t["sender_role"], "explanation": f"{t['sender_role']} {t['action']} {t.get('proposed_price') or ''}".strip()}
                for t in turns
            ]
        },
        "artifact_5_guardrail_validation": {
            "your_blocked_drafts": blocked_count,
            "guardrails": fs.get("guardrails") or {},
            "note": "Opponent rejected drafts and secret limits are never disclosed.",
        },
        "artifact_6_fairness_and_efficiency": fs or {"outcome": proj["status"]},
        "artifact_7_matching_report": {
            "mode": "1-to-1 Marketplace Project",
            "client": proj["client_name"],
            "freelancer": proj["freelancer_name"],
            "status": proj["status"],
        },
        "artifact_8_electronic_agreement": agr or {"status": "not_generated_yet"},
    }


def build_v2_artifacts(row: dict, view: dict, why_trunego: Optional[dict] = None) -> dict:
    """Build all 8 redacted artifacts from a TruNego v2 resumable session."""
    brief = json.loads(row["client_brief_json"])
    turns = view.get("turns") or []
    viewer_role = view.get("viewer_role")
    agr = ms.get_latest_agreement(row["project_id"]) if row.get("project_id") else None
    prop = view.get("proposal")
    return {
        "neg_id": row["neg_id"],
        "timestamp": datetime.fromtimestamp(row["updated"], timezone.utc).strftime("%d %b %Y, %H:%M UTC"),
        "source": "truwork_v2",
        "why_trunego": why_trunego or {},
        "artifact_1_requirement_extraction": {
            "service_title": view.get("service_title"),
            "work_summary": brief.get("work_summary"),
            "mandatory_deliverables": brief.get("mandatory_deliverables") or [],
            "target_scope_units": brief.get("target_units"),
            "max_delivery_days": brief.get("max_days"),
            "minimum_revisions": brief.get("revisions"),
            "minimum_support_days": brief.get("support_days"),
            "priority": brief.get("priority", "scope"),
            "note": "Private financial limits are redacted from shared artifacts.",
        },
        "artifact_2_agent_configuration": {
            "viewer_role": viewer_role,
            "agents": [
                {
                    "agent_id": f"client-ai-{row['client_id']}",
                    "role": "client",
                    "owner_identity": view.get("client_name"),
                    "authorized_boundaries": view.get("your_private_bounds") if viewer_role == "client" else "Redacted (Confidential)",
                },
                {
                    "agent_id": f"freelancer-ai-{row['freelancer_id']}",
                    "role": "freelancer",
                    "owner_identity": view.get("freelancer_name"),
                    "authorized_boundaries": view.get("your_private_bounds") if viewer_role == "freelancer" else "Redacted (Confidential)",
                },
            ],
        },
        "artifact_3_transcript": {
            "mode": row["mode"],
            "provider_requested": row["provider_requested"],
            "provider_used": row["provider_used"],
            "client_control_mode": view.get("client_control_mode", "AI"),
            "freelancer_control_mode": view.get("freelancer_control_mode", "AI"),
            "messages": view.get("messages") or [],
            "transcript": [
                {
                    "round": t["round"],
                    "sender_role": t["role"],
                    "action": t["action"],
                    "proposed_price": t["offer_price"],
                    "scope_units": t["scope_units"],
                    "delivery_days": t["delivery_days"],
                    "message": t["public_message"],
                    "strategy": t["strategy"],
                    "execution_mode": t["execution_mode"],
                    "model_used": t["model_used"],
                    "guardrail_status": t["guardrail_status"],
                }
                for t in turns
            ],
        },
        "artifact_4_decision_timeline": {
            "activities": view.get("activities") or [],
            "control_history": view.get("control_history") or [],
            "timeline": [
                {
                    "round": t["round"],
                    "actor": t["role"],
                    "mode": "human" if t.get("execution_mode") == "human" else "ai",
                    "explanation": t["decision_summary"],
                    "changed_terms": t.get("changed_terms") or [],
                }
                for t in turns
            ],
            "human_decisions": view.get("human_history") or [],
        },
        "artifact_5_guardrail_validation": {
            "events": view.get("guardrail_events") or [],
            "all_published_turns_validated": all(t.get("guardrail_status") == "passed" for t in turns),
            "note": "Rejected drafts and private owner constraints are redacted.",
        },
        "artifact_6_fairness_and_efficiency": {
            **(view.get("fairness") or {"outcome": view.get("status")}),
            "total_rounds": view.get("round", 0),
            "ai_turns": sum(1 for t in turns if t.get("execution_mode") != "human"),
            "human_turns": sum(1 for t in turns if t.get("execution_mode") == "human"),
            "manual_takeovers": sum(1 for h in (view.get("control_history") or []) if h.get("event") == "take_control"),
            "human_wait_seconds": view.get("human_wait_seconds", 0.0),
            "proposal": prop,
            "why_trunego": why_trunego or {},
        },
        "artifact_7_matching_report": {
            "mode": row["mode"],
            "batch_id": row.get("batch_id"),
            "client": view.get("client_name"),
            "freelancer": view.get("freelancer_name"),
            "status": view.get("status"),
            "matrix": [
                {
                    "pair_id": row["neg_id"],
                    "client": view.get("client_name"),
                    "freelancer": view.get("freelancer_name"),
                    "status": view.get("status"),
                    "agreed_price": prop["price"] if prop else "",
                    "rounds": view.get("round"),
                    "rejection_category": "" if prop else (view.get("reason") or "no_deal"),
                }
            ],
        },
        "artifact_8_electronic_agreement": agr or {"status": "not_generated_yet", "project_id": row.get("project_id")},
    }


def _load_authorized_artifacts(neg_id: str, request: Request) -> dict:
    init_artifact_schema()
    if neg_id.startswith("TN-"):
        from . import negotiation_engine as eng, negotiation_v2
        with store._lock:
            has_tbl = store._db().execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='trunego_sessions'"
            ).fetchone()
        row = eng.get_session_row(neg_id) if has_tbl else None
        if row:
            user = store.user_for(request.cookies.get("tn_session"))
            if not user:
                raise HTTPException(401, "Sign in to access negotiation artifacts.")
            if user["id"] not in (row["client_id"], row["freelancer_id"]):
                raise HTTPException(403, "Unauthorized access to private negotiation artifacts.")
            view = eng.public_view(neg_id, user["id"])
            why = negotiation_v2.build_why_trunego(json.loads(row["client_brief_json"]), view.get("proposal"), row["service_id"])
            return build_v2_artifacts(row, view, why)
    if neg_id.startswith("TW-PROJ-"):
        user = store.user_for(request.cookies.get("tn_session"))
        if not user:
            raise HTTPException(401, "Sign in to access project artifacts.")
        try:
            pid = int(neg_id.replace("TW-PROJ-", ""))
        except ValueError:
            raise HTTPException(404, "Invalid project artifact ID.")
        proj = ms.get_project(pid)
        if not proj:
            raise HTTPException(404, "Project not found.")
        if user["id"] not in (proj["client_id"], proj["freelancer_id"]):
            raise HTTPException(403, "You are not authorized to view this project's artifacts.")
        return build_marketplace_artifacts(proj, user["id"])

    with store._lock:
        row = store._db().execute("SELECT * FROM negotiation_artifacts WHERE neg_id=?", (neg_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Negotiation artifacts not found.")
    if row["owner_user_id"] is not None:
        user = store.user_for(request.cookies.get("tn_session"))
        if not user or user["id"] not in (row["owner_user_id"], row["client_user_id"], row["freelancer_user_id"]):
            raise HTTPException(403, "Unauthorized access to private negotiation artifacts.")
    return json.loads(row["artifacts_json"])


@router.get("/{neg_id}")
def get_artifacts(neg_id: str, request: Request):
    return _load_authorized_artifacts(neg_id, request)


@router.get("/{neg_id}/export.json")
def export_artifacts_json(neg_id: str, request: Request):
    data = _load_authorized_artifacts(neg_id, request)
    return Response(
        json.dumps(data, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{neg_id}-artifacts.json"'},
    )


@router.get("/{neg_id}/matrix.csv")
def export_matching_matrix_csv(neg_id: str, request: Request):
    data = _load_authorized_artifacts(neg_id, request)
    art7 = data.get("artifact_7_matching_report") or {}
    matrix = art7.get("matrix") or []
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["pair_id", "client", "freelancer", "status", "agreed_price", "rounds", "rejection_category"])
    for row in matrix:
        writer.writerow([
            row.get("pair_id", ""),
            row.get("client", ""),
            row.get("freelancer", ""),
            row.get("status", ""),
            row.get("agreed_price", ""),
            row.get("rounds", ""),
            row.get("rejection_category", ""),
        ])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{neg_id}-matrix.csv"'},
    )


@router.get("/{neg_id}/report.pdf")
def export_artifacts_pdf(neg_id: str, request: Request):
    from html import escape
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    data = _load_authorized_artifacts(neg_id, request)
    grey = HexColor("#555555")
    st_t = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=18, leading=22, spaceAfter=6)
    st_h = ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=12, leading=16, spaceBefore=10, spaceAfter=4)
    st_p = ParagraphStyle("p", fontName="Helvetica", fontSize=9.5, leading=13, spaceAfter=4)
    st_s = ParagraphStyle("s", fontName="Helvetica", fontSize=8.5, leading=12, textColor=grey)

    def clean(x):
        s = str(x).replace("₹", "INR ").replace("–", "-").replace("—", "-")
        return escape(s.encode("latin-1", "replace").decode("latin-1"))

    story = [
        Paragraph(clean(f"TruNego Negotiation Report ({neg_id})"), st_t),
        Paragraph(clean(f"Generated: {data.get('timestamp', '')} | Redacted Judge-Safe Report"), st_s),
        Spacer(1, 8),
    ]
    sections = [
        ("1. Requirement Extraction", data.get("artifact_1_requirement_extraction")),
        ("2. Agent Configuration", data.get("artifact_2_agent_configuration")),
        ("3. Transcript Summary", data.get("artifact_3_transcript")),
        ("4. Decision Timeline", data.get("artifact_4_decision_timeline")),
        ("5. Guardrail Validation", data.get("artifact_5_guardrail_validation")),
        ("6. Fairness & Efficiency", data.get("artifact_6_fairness_and_efficiency")),
        ("7. Matching Report", data.get("artifact_7_matching_report")),
        ("8. Electronic Agreement", data.get("artifact_8_electronic_agreement")),
    ]
    for title, payload in sections:
        story.append(Paragraph(clean(title), st_h))
        txt = json.dumps(payload, indent=2, ensure_ascii=False, default=str)
        for line in txt.splitlines()[:35]:
            story.append(Paragraph(clean(line), st_p))

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=44, rightMargin=44, topMargin=44, bottomMargin=44,
                      title=f"TruNego Report {neg_id}").build(story)
    return Response(
        buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{neg_id}-report.pdf"'},
    )
