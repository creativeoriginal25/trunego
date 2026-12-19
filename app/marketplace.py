"""TruWork freelance marketplace API router, powered by TruNego."""
import hashlib
import json
import secrets
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import agreement as agreement_doc
from . import marketplace_store as ms
from . import payments, rag, rooms, store

router = APIRouter(prefix="/api/marketplace", tags=["TruWork Marketplace"])

NEGOTIATION_TERMS = [
    "Scope",
    "Delivery deadline",
    "Revisions",
    "Payment terms",
    "Support period",
]


def _need_user(request: Request) -> dict:
    user = store.user_for(request.cookies.get("tn_session"))
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


def _require_role(user_id: int, expected: str) -> dict:
    prof = ms.get_profile(user_id)
    if prof["role"] != expected:
        raise HTTPException(403, f"This action requires a {expected} account. Switch your role in your profile.")
    return prof


def _project_for_participant(project_id: int, user_id: int) -> tuple[dict, str]:
    proj = ms.get_project(project_id)
    if not proj:
        raise HTTPException(404, "Project not found.")
    if proj["client_id"] == user_id:
        return proj, "client"
    if proj["freelancer_id"] == user_id:
        return proj, "freelancer"
    raise HTTPException(403, "You are not a participant in this project.")


def _sanitize_fairness(report: Optional[dict]) -> Optional[dict]:
    """Return a coarse, privacy-safe fairness summary without limits, Nash distance, or surplus percentages."""
    if not report:
        return None
    zopa = report.get("zopa") or {}
    score = report.get("fairness_score")
    if score is None:
        fairness_band = "Not applicable"
    elif score >= 75:
        fairness_band = "High balance"
    elif score >= 45:
        fairness_band = "Moderate balance"
    else:
        fairness_band = "Asymmetric"

    outcome = report.get("outcome")
    rounds_used = report.get("rounds_used")
    final_price = report.get("final_price")
    if outcome == "deal" and final_price is not None:
        safe_summary = (
            f"Deal reached in {rounds_used} round(s) at ₹{final_price:,.0f} "
            f"({fairness_band.lower()})."
        )
    else:
        safe_summary = f"Negotiation ended without a deal ({outcome}) after {rounds_used} round(s)."

    guardrails = report.get("guardrails") or {}
    return {
        "outcome": outcome,
        "final_price": final_price,
        "rounds_used": rounds_used,
        "max_rounds": report.get("max_rounds"),
        "zopa_exists": bool(zopa.get("exists")),
        "fairness_band": fairness_band,
        "speed_score": report.get("speed_score"),
        "pareto_efficient": report.get("pareto_efficient"),
        "discount_from_list_pct": report.get("discount_from_list_pct"),
        "agreed_terms": report.get("agreed_terms") or {},
        "guardrails": {
            "blocked_drafts": guardrails.get("blocked_drafts", 0),
            "leaks_in_sent_messages": guardrails.get("leaks_in_sent_messages", 0),
            "limit_breaches_in_sent_offers": guardrails.get("limit_breaches_in_sent_offers", 0),
        },
        "summary": safe_summary,
        "note": (
            "Coarse privacy-safe summary: confidential limits, Nash point, exact surplus splits, "
            "and private briefs are redacted."
        ),
    }


def _public_project(proj: dict, viewer_role: str) -> dict:
    """Return project view with only the caller's own room token."""
    out = {
        k: proj[k] for k in (
            "id", "service_id", "client_id", "freelancer_id", "client_name", "freelancer_name",
            "title", "description", "room_code", "status", "negotiation_outcome", "agreed_price",
            "agreed_terms", "fairness_summary", "client_deal_approved", "freelancer_deal_approved",
            "created", "updated",
        )
    }
    out["your_role"] = viewer_role
    out["room_role"] = "buyer" if viewer_role == "client" else "seller"
    out["your_room_token"] = proj["client_room_token"] if viewer_role == "client" else proj["freelancer_room_token"]
    out["freelancer_joined"] = bool(proj["freelancer_room_token"])
    out["agreement"] = ms.get_latest_agreement(proj["id"])
    out["last_accepted_agreement"] = ms.get_last_accepted_agreement(proj["id"])
    out["payment"] = ms.get_latest_payment_for_project(proj["id"])
    out["payment_history"] = ms.list_payments_for_project(proj["id"])
    return out


def _agreement_hash(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _build_agreement_content(proj: dict, service: Optional[dict], version: int,
                             overrides: Optional[dict] = None,
                             base_content: Optional[dict] = None) -> dict:
    terms = dict(proj.get("agreed_terms") or {})
    ov = overrides or {}
    base = base_content or {}
    price = float(ov.get("final_amount_inr") or base.get("final_amount_inr") or proj.get("agreed_price") or (service["base_price"] if service else 0))
    now_iso = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    today_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _pick(ov_key: str, term_key: Optional[str], default_val: str) -> str:
        if ov.get(ov_key) is not None and str(ov.get(ov_key)).strip():
            return str(ov[ov_key]).strip()
        if term_key and ov.get(term_key) is not None and str(ov.get(term_key)).strip():
            return str(ov[term_key]).strip()
        if base.get(ov_key) is not None and str(base.get(ov_key)).strip():
            return str(base[ov_key]).strip()
        if term_key and terms.get(term_key) is not None and str(terms.get(term_key)).strip():
            return str(terms[term_key]).strip()
        return default_val

    default_scope = service["description"] if service else proj["description"]
    default_deliv = ", ".join(service.get("deliverables") or []) if service and service.get("deliverables") else default_scope
    default_deadline = f"{service['delivery_days']} days from project confirmation" if service else "As agreed"
    default_revs = f"{service['revisions']} revision rounds" if service else "2 revision rounds"
    default_sup = f"{service['support_days']} days post-delivery support" if service else "7 days"

    base_resp = base.get("responsibilities") or {}
    c_resp = str(ov.get("client_responsibilities") or base_resp.get("client") or "Provide timely requirements, feedback, and complete sandbox payment after mutual signing.").strip()
    f_resp = str(ov.get("freelancer_responsibilities") or base_resp.get("freelancer") or "Deliver the agreed scope within the deadline and include the agreed revisions and support.").strip()

    if "custom_clauses" in ov and ov["custom_clauses"] is not None:
        raw_clauses = ov["custom_clauses"]
    else:
        raw_clauses = base.get("custom_clauses") or []
    custom_clauses = [str(cl).strip()[:400] for cl in raw_clauses if str(cl).strip()][:20]

    return {
        "agreement_uid": f"TW-AGR-{proj['id']}-V{version}-{secrets.token_hex(3).upper()}",
        "version": version,
        "room_code": proj["room_code"],
        "client": {"id": proj["client_id"], "name": proj["client_name"]},
        "freelancer": {"id": proj["freelancer_id"], "name": proj["freelancer_name"]},
        "project_title": _pick("project_title", None, proj["title"]),
        "project_description": _pick("project_description", None, proj["description"] or (service["description"] if service else "")),
        "final_amount_inr": price,
        "scope_of_work": _pick("scope_of_work", "Scope", default_scope),
        "scope_and_deliverables": _pick("deliverables", "Scope", default_deliv),
        "deliverables": _pick("deliverables", "Scope", default_deliv),
        "start_date": _pick("start_date", None, today_date),
        "delivery_deadline": _pick("delivery_deadline", "Delivery deadline", default_deadline),
        "revisions": _pick("revisions", "Revisions", default_revs),
        "support_period": _pick("support_period", "Support period", default_sup),
        "payment_terms": _pick("payment_terms", "Payment terms", "100% upon mutual agreement signing (Sandbox Test Payment)"),
        "payment_milestones": _pick("payment_milestones", None, "100% upon verified completion / sandbox checkout"),
        "responsibilities": {"client": c_resp, "freelancer": f_resp},
        "cancellation_terms": _pick(
            "cancellation_terms", None,
            "Either party may request cancellation before final delivery if deliverables or requirements are not met; any mutually agreed partial milestone terms apply.",
        ),
        "additional_conditions": _pick("additional_conditions", None, "None"),
        "custom_clauses": custom_clauses,
        "generated_at": now_iso,
        "disclaimer": (
            "In-app electronic agreement and consent demonstration for TruWork / TruNego. "
            "Not a certified digital signature or guaranteed legally binding contract."
        ),
    }


# ------------------------------------------------------------ profiles ---
class ProfileIn(BaseModel):
    role: Literal["client", "freelancer"]
    headline: str = Field(default="", max_length=120)
    bio: str = Field(default="", max_length=800)
    skills: list[str] = Field(default_factory=list, max_length=12)
    hourly_rate: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    location: str = Field(default="", max_length=80)
    portfolio_url: str = Field(default="", max_length=200)


@router.get("/meta")
def marketplace_meta():
    return {
        "categories": [{"key": k, "label": v} for k, v in ms.CATEGORIES.items()],
        "razorpay_configured": payments.is_razorpay_configured(),
        "negotiation_terms": NEGOTIATION_TERMS,
    }


@router.get("/me")
def marketplace_me(request: Request):
    user = store.user_for(request.cookies.get("tn_session"))
    if not user:
        return {"user": None, "profile": None}
    return {"user": user, "profile": ms.get_profile(user["id"])}


@router.post("/profile")
def save_profile(body: ProfileIn, request: Request):
    user = _need_user(request)
    prof = ms.upsert_profile(
        user["id"], body.role, body.headline, body.bio, body.skills,
        body.hourly_rate, body.location, body.portfolio_url,
    )
    return {"ok": True, "profile": prof}


@router.get("/freelancers/{user_id}")
def freelancer_profile(user_id: int):
    user = ms.get_user_basic(user_id)
    if not user:
        raise HTTPException(404, "Freelancer not found.")
    prof = ms.get_profile(user_id)
    services = ms.list_services(freelancer_id=user_id)
    return {"freelancer": {"id": user["id"], "name": user["name"], **prof}, "services": services}


# ------------------------------------------------------------ services ---
class ServiceIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    category: Literal["web-dev", "ui-ux", "app-dev", "graphic-design", "video-editing", "digital-marketing"]
    description: str = Field(min_length=10, max_length=1200)
    base_price: float = Field(gt=0, allow_inf_nan=False)
    delivery_days: int = Field(ge=1, le=365)
    revisions: int = Field(default=2, ge=0, le=20)
    support_days: int = Field(default=7, ge=0, le=365)
    deliverables: list[str] = Field(default_factory=list, max_length=10)
    thumbnail_url: str = Field(default="", max_length=300)


@router.get("/services")
def browse_services(category: Optional[str] = None, q: Optional[str] = None):
    return {"services": ms.list_services(category=category, query=q)}


@router.get("/services/{service_id}")
def service_detail(service_id: int):
    svc = ms.get_service(service_id)
    if not svc or not svc["active"]:
        raise HTTPException(404, "Service not found.")
    prof = ms.get_profile(svc["freelancer_id"])
    return {"service": svc, "freelancer": prof}


@router.post("/services")
def publish_service(body: ServiceIn, request: Request):
    user = _need_user(request)
    _require_role(user["id"], "freelancer")
    svc = ms.create_service(user["id"], body.model_dump())
    return {"ok": True, "service": svc}


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=240)


@router.post("/ask")
def ask_marketplace(body: AskIn):
    return rag.answer_marketplace_question(body.question)


@router.delete("/services/{service_id}")
def remove_service(service_id: int, request: Request):
    user = _need_user(request)
    _require_role(user["id"], "freelancer")
    if not ms.deactivate_service(service_id, user["id"]):
        raise HTTPException(404, "Service not found or not owned by you.")
    return {"ok": True}


# ---------------------------------------------- TruNego + project flow ---
class StartNegotiationIn(BaseModel):
    project_title: Optional[str] = Field(default=None, max_length=120)
    description: Optional[str] = Field(default=None, max_length=600)
    max_rounds: int = Field(default=6, ge=2, le=12)
    provider: Optional[Literal["mock", "gemini", "groq"]] = None


@router.post("/services/{service_id}/negotiate")
def start_service_negotiation(service_id: int, body: StartNegotiationIn, request: Request):
    user = _need_user(request)
    _require_role(user["id"], "client")
    svc = ms.get_service(service_id)
    if not svc or not svc["active"]:
        raise HTTPException(404, "Service not found.")
    if svc["freelancer_id"] == user["id"]:
        raise HTTPException(422, "You cannot hire your own service.")
    title = (body.project_title or svc["title"]).strip()[:120]
    desc = (body.description or svc["description"]).strip()[:600]
    room, client_token = rooms.create_room(
        role="buyer",
        item=title,
        max_rounds=body.max_rounds,
        provider=body.provider,
        strategy="free",
        demo_guardrails=False,
        template_key="startup",
        price_label="Project fee",
        list_price=svc["base_price"],
        terms=NEGOTIATION_TERMS,
        labels={"buyer": "Client", "seller": "Freelancer"},
        user_id=user["id"],
    )
    proj = ms.create_project(
        service_id=svc["id"],
        client_id=user["id"],
        freelancer_id=svc["freelancer_id"],
        title=title,
        description=desc,
        room_code=room.code,
        client_token=client_token,
    )
    return {
        "ok": True,
        "project": _public_project(proj, "client"),
        "room_code": room.code,
        "room_token": client_token,
    }


@router.post("/projects/{project_id}/join-negotiation")
def join_project_negotiation(project_id: int, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if role != "freelancer":
        raise HTTPException(403, "Only the invited freelancer can join the seller side.")
    if proj["freelancer_room_token"]:
        return {"ok": True, "room_code": proj["room_code"], "room_token": proj["freelancer_room_token"],
                "project": _public_project(proj, "freelancer")}
    try:
        room, r_role, tok = rooms.join_room(proj["room_code"], user_id=user["id"], expected_role="seller")
    except rooms.RoomError as e:
        raise HTTPException(e.status, e.detail)
    updated = ms.update_project(project_id, freelancer_room_token=tok)
    return {"ok": True, "room_code": room.code, "room_role": r_role, "room_token": tok,
            "project": _public_project(updated, "freelancer")}


@router.post("/projects/{project_id}/sync")
def sync_project_negotiation(project_id: int, request: Request):
    user = _need_user(request)
    proj, viewer_role = _project_for_participant(project_id, user["id"])
    room = rooms.ROOMS.get(proj["room_code"])
    if room is None:
        return {"ok": True, "live_room": False, "project": _public_project(proj, viewer_role)}

    with room.lock:
        rep = rooms._report_of(room)
        r_status = room.status

    if r_status == "finished" and rep and proj["status"] == "negotiation_initiated":
        outcome = rep.get("outcome")
        if outcome == "deal":
            proj = ms.update_project(
                project_id,
                status="negotiation_completed",
                negotiation_outcome="deal",
                agreed_price=rep.get("final_price"),
                agreed_terms=rep.get("agreed_terms") or {},
                fairness_summary=_sanitize_fairness(rep),
            )
        else:
            proj = ms.update_project(
                project_id,
                status="negotiation_failed",
                negotiation_outcome=outcome or "no_deal",
                fairness_summary=_sanitize_fairness(rep),
            )
    return {"ok": True, "live_room": True, "project": _public_project(proj, viewer_role)}


class DealApprovalIn(BaseModel):
    approved: bool


@router.post("/projects/{project_id}/approve-deal")
def approve_negotiated_deal(project_id: int, body: DealApprovalIn, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if proj["status"] not in ("negotiation_completed", "deal_approved"):
        raise HTTPException(409, "Deal approval is only available after a completed negotiation deal.")
    if not body.approved:
        proj = ms.update_project(project_id, status="agreement_rejected")
        return {"ok": True, "project": _public_project(proj, role)}

    field = "client_deal_approved" if role == "client" else "freelancer_deal_approved"
    proj = ms.update_project(project_id, **{field: 1})
    if proj["client_deal_approved"] and proj["freelancer_deal_approved"]:
        svc = ms.get_service(proj["service_id"])
        existing = ms.get_latest_agreement(proj["id"])
        if not existing:
            content = _build_agreement_content(proj, svc, version=1)
            ms.create_agreement(proj["id"], content["agreement_uid"], 1, content, _agreement_hash(content))
        proj = ms.update_project(project_id, status="agreement_generated")
    return {"ok": True, "project": _public_project(proj, role)}


# ---------------------------------------------------------- agreements ---
@router.get("/projects/{project_id}/agreement")
def get_project_agreement(project_id: int, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    agr = ms.get_latest_agreement(project_id)
    if not agr:
        raise HTTPException(404, "Agreement has not been generated yet.")
    last_accepted = ms.get_last_accepted_agreement(project_id)
    return {
        "agreement": agr,
        "last_accepted_agreement": last_accepted,
        "project_status": proj["status"],
        "your_role": role,
    }


@router.get("/projects/{project_id}/agreement/history")
def get_project_agreement_history(project_id: int, request: Request):
    user = _need_user(request)
    _project_for_participant(project_id, user["id"])
    versions = ms.list_agreement_versions(project_id)
    return {"versions": versions}


@router.get("/projects/{project_id}/agreement/versions/{version}")
def get_project_agreement_version(project_id: int, version: int, request: Request):
    user = _need_user(request)
    _project_for_participant(project_id, user["id"])
    agr = ms.get_agreement_by_version(project_id, version)
    if not agr:
        raise HTTPException(404, "Agreement version not found.")
    return {"agreement": agr}


class SignAgreementIn(BaseModel):
    typed_name: str = Field(min_length=2, max_length=80)
    consent: bool
    version: Optional[int] = None


@router.post("/projects/{project_id}/agreement/sign")
def sign_project_agreement(project_id: int, body: SignAgreementIn, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if not body.consent:
        raise HTTPException(422, "You must tick the consent checkbox to sign the electronic agreement.")
    agr = ms.get_latest_agreement(project_id)
    if not agr or agr["status"] in ("superseded", "rejected"):
        raise HTTPException(409, "No active agreement available to sign.")
    if agr["status"] == "pending_approval" or not (agr.get("client_approved", True) and agr.get("freelancer_approved", True)):
        raise HTTPException(409, "Both participants must approve the latest agreement revision before signing.")
    if body.version is not None and body.version != agr["version"]:
        raise HTTPException(409, "Agreement version changed. Review the latest version before signing.")
    if _agreement_hash(agr["content"]) != agr["content_hash"]:
        raise HTTPException(409, "Agreement integrity check failed; content was modified.")
    if any(s["user_id"] == user["id"] for s in agr["signatures"]):
        raise HTTPException(409, "You have already signed this agreement version.")

    typed_name = " ".join(body.typed_name.split())
    if len(typed_name) < 2:
        raise HTTPException(422, "Enter your full name to sign.")
    updated_agr = ms.add_agreement_signature(agr["id"], user["id"], role, typed_name, agr["version"], agr["content_hash"])
    other_id = proj["freelancer_id"] if role == "client" else proj["client_id"]
    if updated_agr["status"] == "signed":
        proj = ms.update_project(project_id, status="agreement_signed")
        with store._lock:
            db = store._db()
            if db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='trunego_sessions'").fetchone():
                db.execute("UPDATE trunego_sessions SET status='SIGNED' WHERE project_id=?", (project_id,))
                db.commit()
        ms.add_notification(
            user_id=other_id,
            kind="agreement_signed",
            title=f"{proj['title']}: Both signatures completed",
            body=f"{user['name']} signed Agreement v{agr['version']}. Agreement is now finalized for sandbox payment.",
            target_type="project",
            target_id=str(project_id),
        )
    else:
        ms.add_notification(
            user_id=other_id,
            kind="agreement_signed",
            title=f"{user['name']} signed Agreement v{agr['version']}",
            body=f"Review and add your signature to finalize {proj['title']}.",
            target_type="project",
            target_id=str(project_id),
        )
    return {"ok": True, "agreement": updated_agr, "project": _public_project(proj, role)}


class ReviseAgreementIn(BaseModel):
    base_version: Optional[int] = None
    terms: dict[str, str] = Field(default_factory=dict)
    project_title: Optional[str] = Field(default=None, max_length=160)
    project_description: Optional[str] = Field(default=None, max_length=1500)
    scope_of_work: Optional[str] = Field(default=None, max_length=1500)
    deliverables: Optional[str] = Field(default=None, max_length=1500)
    final_amount_inr: Optional[float] = Field(default=None, ge=500, le=10_000_000)
    start_date: Optional[str] = Field(default=None, max_length=40)
    delivery_deadline: Optional[str] = Field(default=None, max_length=120)
    revisions: Optional[str] = Field(default=None, max_length=120)
    support_period: Optional[str] = Field(default=None, max_length=120)
    payment_terms: Optional[str] = Field(default=None, max_length=240)
    payment_milestones: Optional[str] = Field(default=None, max_length=300)
    client_responsibilities: Optional[str] = Field(default=None, max_length=500)
    freelancer_responsibilities: Optional[str] = Field(default=None, max_length=500)
    cancellation_terms: Optional[str] = Field(default=None, max_length=500)
    additional_conditions: Optional[str] = Field(default=None, max_length=500)
    custom_clauses: Optional[list[str]] = Field(default=None, max_length=20)


_DIFF_LABELS = [
    ("project_title", "Project Title"),
    ("project_description", "Project Description"),
    ("scope_of_work", "Scope of Work"),
    ("deliverables", "Deliverables"),
    ("final_amount_inr", "Final Agreed Amount (INR)"),
    ("start_date", "Start Date"),
    ("delivery_deadline", "Delivery Deadline"),
    ("revisions", "Revisions"),
    ("support_period", "Support Period"),
    ("payment_terms", "Payment Terms"),
    ("payment_milestones", "Payment Milestones"),
    ("cancellation_terms", "Cancellation Terms"),
    ("additional_conditions", "Additional Conditions"),
]


def _compute_agreement_diff(prev_content: dict, new_content: dict) -> list[dict]:
    diffs = []
    for key, label in _DIFF_LABELS:
        old_v = prev_content.get(key, "")
        new_v = new_content.get(key, "")
        if key == "final_amount_inr":
            if float(old_v or 0) != float(new_v or 0):
                diffs.append({"field": key, "label": label, "previous": f"₹{float(old_v or 0):,.0f}", "proposed": f"₹{float(new_v or 0):,.0f}"})
        elif str(old_v).strip() != str(new_v).strip():
            diffs.append({"field": key, "label": label, "previous": str(old_v), "proposed": str(new_v)})
    prev_r = prev_content.get("responsibilities") or {}
    new_r = new_content.get("responsibilities") or {}
    if str(prev_r.get("client", "")).strip() != str(new_r.get("client", "")).strip():
        diffs.append({"field": "client_responsibilities", "label": "Client Responsibilities", "previous": str(prev_r.get("client", "")), "proposed": str(new_r.get("client", ""))})
    if str(prev_r.get("freelancer", "")).strip() != str(new_r.get("freelancer", "")).strip():
        diffs.append({"field": "freelancer_responsibilities", "label": "Freelancer Responsibilities", "previous": str(prev_r.get("freelancer", "")), "proposed": str(new_r.get("freelancer", ""))})
    prev_cc = [str(x).strip() for x in (prev_content.get("custom_clauses") or []) if str(x).strip()]
    new_cc = [str(x).strip() for x in (new_content.get("custom_clauses") or []) if str(x).strip()]
    if prev_cc != new_cc:
        diffs.append({
            "field": "custom_clauses",
            "label": "Additional Custom Clauses",
            "previous": "; ".join(prev_cc) if prev_cc else "None",
            "proposed": "; ".join(new_cc) if new_cc else "None",
        })
    return diffs


@router.post("/projects/{project_id}/agreement/revise")
def revise_project_agreement(project_id: int, body: ReviseAgreementIn, request: Request):
    """Propose an immutable new agreement version requiring mutual approval and fresh signatures."""
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if proj["status"] in ("payment_verified", "project_confirmed"):
        raise HTTPException(409, "Cannot revise agreement after payment has been verified.")
    agr = ms.get_latest_agreement(project_id)
    if not agr:
        raise HTTPException(404, "No agreement exists to revise.")
    if body.base_version is not None and body.base_version != agr["version"]:
        raise HTTPException(409, "The agreement has changed. Review the latest version before submitting your changes.")

    base_source = ms.get_last_accepted_agreement(project_id) if agr["status"] == "rejected" else agr
    if not base_source:
        base_source = agr

    overrides = dict(body.terms or {})
    for fld in (
        "project_title", "project_description", "scope_of_work", "deliverables",
        "final_amount_inr", "start_date", "delivery_deadline", "revisions",
        "support_period", "payment_terms", "payment_milestones",
        "client_responsibilities", "freelancer_responsibilities",
        "cancellation_terms", "additional_conditions", "custom_clauses",
    ):
        val = getattr(body, fld, None)
        if val is not None:
            overrides[fld] = val

    new_version = agr["version"] + 1
    svc = ms.get_service(proj["service_id"])
    content = _build_agreement_content(
        proj, svc, version=new_version, overrides=overrides, base_content=base_source["content"]
    )
    diffs = _compute_agreement_diff(base_source["content"], content)
    if not diffs:
        raise HTTPException(422, "No changes detected compared to the current agreement version.")

    try:
        new_agr = ms.create_agreement(
            proj["id"],
            content["agreement_uid"],
            new_version,
            content,
            _agreement_hash(content),
            status="pending_approval",
            proposed_by_id=user["id"],
            proposed_by_role=role,
            proposed_by_name=user["name"],
            previous_version=base_source["version"],
            client_approved=1 if role == "client" else 0,
            freelancer_approved=1 if role == "freelancer" else 0,
            diff_fields=diffs,
            expected_latest_version=agr["version"],
        )
    except ValueError as e:
        if "STALE_VERSION" in str(e):
            raise HTTPException(409, "The agreement has changed. Review the latest version before submitting your changes.")
        raise

    # Do NOT overwrite proj['agreed_price'] until mutually approved!
    proj = ms.update_project(project_id, status="agreement_generated")
    other_id = proj["freelancer_id"] if role == "client" else proj["client_id"]
    ms.add_notification(
        user_id=other_id,
        kind="agreement_revision",
        title=f"{user['name']} proposed changes to your agreement (v{new_version})",
        body=f"Changed: {', '.join(d['label'] for d in diffs[:4])}. Review and approve or suggest counter-terms.",
        target_type="project",
        target_id=str(project_id),
    )
    return {"ok": True, "agreement": new_agr, "project": _public_project(proj, role)}


class AgreementVersionActionIn(BaseModel):
    version: Optional[int] = None
    reason: Optional[str] = Field(default="", max_length=300)


@router.post("/projects/{project_id}/agreement/approve")
def approve_project_agreement_version(project_id: int, body: AgreementVersionActionIn, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if proj["status"] in ("payment_verified", "project_confirmed"):
        raise HTTPException(409, "Payment is already confirmed.")
    agr = ms.get_latest_agreement(project_id)
    if not agr or agr["status"] in ("superseded", "rejected"):
        raise HTTPException(409, "No active agreement revision to approve.")
    if body.version is not None and body.version != agr["version"]:
        raise HTTPException(409, "The agreement has changed. Review the latest version before approving.")

    updated = ms.approve_agreement_version(agr["id"], role)
    other_id = proj["freelancer_id"] if role == "client" else proj["client_id"]
    if updated["client_approved"] and updated["freelancer_approved"]:
        c = updated["content"]
        synced_terms = {
            "Scope": c.get("deliverables") or c.get("scope_of_work") or "",
            "Delivery deadline": c.get("delivery_deadline") or "",
            "Revisions": c.get("revisions") or "",
            "Payment terms": c.get("payment_terms") or "",
            "Support period": c.get("support_period") or "",
        }
        proj = ms.update_project(
            project_id,
            agreed_price=float(c.get("final_amount_inr") or proj.get("agreed_price") or 0),
            agreed_terms=synced_terms,
            status="agreement_generated",
        )
        ms.add_notification(
            user_id=other_id,
            kind="agreement_approved",
            title=f"Agreement v{updated['version']} mutually approved",
            body=f"{user['name']} approved v{updated['version']}. Both parties can now sign.",
            target_type="project",
            target_id=str(project_id),
        )
    return {"ok": True, "agreement": updated, "project": _public_project(proj, role)}


@router.post("/projects/{project_id}/agreement/reject")
def reject_project_agreement_version(project_id: int, body: AgreementVersionActionIn, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    agr = ms.get_latest_agreement(project_id)
    if not agr or agr["status"] != "pending_approval":
        raise HTTPException(409, "Only a pending proposed revision can be rejected.")
    if body.version is not None and body.version != agr["version"]:
        raise HTTPException(409, "The agreement has changed. Review the latest version first.")
    rejected = ms.reject_agreement_version(agr["id"], body.reason or "Proposed revision declined")
    last_accepted = ms.get_last_accepted_agreement(project_id)
    if last_accepted and last_accepted["status"] == "signed" and proj["status"] not in ("payment_verified", "project_confirmed"):
        proj = ms.update_project(project_id, status="agreement_signed")
    other_id = proj["freelancer_id"] if role == "client" else proj["client_id"]
    ms.add_notification(
        user_id=other_id,
        kind="agreement_rejected",
        title=f"{user['name']} declined Agreement v{agr['version']} changes",
        body=f"Reason: {rejected['rejection_reason']}. Last accepted terms remain preserved.",
        target_type="project",
        target_id=str(project_id),
    )
    return {
        "ok": True,
        "rejected_agreement": rejected,
        "last_accepted_agreement": last_accepted,
        "project": _public_project(proj, role),
    }


@router.get("/projects/{project_id}/agreement.pdf")
def download_project_agreement_pdf(project_id: int, request: Request, version: Optional[int] = None):
    user = _need_user(request)
    proj, _ = _project_for_participant(project_id, user["id"])
    agr = ms.get_agreement_by_version(project_id, version) if version is not None else ms.get_latest_agreement(project_id)
    if agr and agr["status"] == "rejected" and version is None:
        agr = ms.get_last_accepted_agreement(project_id) or agr
    if not agr:
        raise HTTPException(404, "No agreement found for this project.")
    c = agr["content"]
    sigs = {s["role"]: {"name": s["typed_name"], "at": s["signed_at"], "hash": s["content_hash"]}
            for s in agr["signatures"]}
    is_final_signed = agr["status"] == "signed"
    doc_state_label = (
        "FINALIZED & SIGNED ELECTRONIC AGREEMENT"
        if is_final_signed
        else ("PENDING MUTUAL APPROVAL (DRAFT)" if agr["status"] == "pending_approval" else f"APPROVED DRAFT v{c['version']} (AWAITING SIGNATURES)")
    )
    resp_obj = c.get("responsibilities") or {}
    custom_clauses = [str(x).strip() for x in (c.get("custom_clauses") or []) if str(x).strip()]
    pdf_doc = {
        "title": f"TruWork Electronic Agreement ({c['agreement_uid']}) — v{c['version']} [{ 'SIGNED' if is_final_signed else 'DRAFT' }]",
        "code": c["room_code"] or f"P-{proj['id']}",
        "date": c["generated_at"],
        "parties": {"buyer": f"Client ({c['client']['name']})", "seller": f"Freelancer ({c['freelancer']['name']})"},
        "item": c["project_title"],
        "price_label": "Agreed Project Fee",
        "price": c["final_amount_inr"],
        "terms": {
            "Document Status": doc_state_label,
            "Scope of Work": c.get("scope_of_work") or c["scope_and_deliverables"],
            "Deliverables": c.get("deliverables") or c["scope_and_deliverables"],
            "Start Date": c.get("start_date") or "Upon signing",
            "Delivery Deadline": c["delivery_deadline"],
            "Revisions": c["revisions"],
            "Support Period": c["support_period"],
            "Payment Terms": c["payment_terms"],
            "Payment Milestones": c.get("payment_milestones") or c["payment_terms"],
            "Additional Conditions": c.get("additional_conditions") or "None",
            "Additional Custom Clauses": "; ".join(custom_clauses) if custom_clauses else "None",
            "Cancellation Terms": c["cancellation_terms"],
        },
        "clauses": [
            f"Document Status: {doc_state_label}.",
            f"Agreement ID: {c['agreement_uid']} (Version {c['version']}).",
            f"Project: {c['project_title']} - {c['project_description']}",
            f"Final Agreed Amount: INR {c['final_amount_inr']:,.0f}.",
            f"Scope of Work: {c.get('scope_of_work') or c['scope_and_deliverables']}",
            f"Deliverables: {c.get('deliverables') or c['scope_and_deliverables']}",
            f"Start Date: {c.get('start_date') or 'Upon signing'}. Delivery Deadline: {c['delivery_deadline']}.",
            f"Revisions: {c['revisions']}. Support Period: {c['support_period']}.",
            f"Payment Terms: {c['payment_terms']}. Milestones: {c.get('payment_milestones') or 'On completion'}.",
            f"Client Responsibility: {resp_obj.get('client', '')}",
            f"Freelancer Responsibility: {resp_obj.get('freelancer', '')}",
            f"Cancellation Terms: {c['cancellation_terms']}",
            f"Additional Conditions: {c.get('additional_conditions') or 'None'}",
            *[f"Custom Clause {idx}: {cl}" for idx, cl in enumerate(custom_clauses, 1)],
            f"Mutual Approval: Client={'Approved' if agr.get('client_approved', True) else 'Pending'}, Freelancer={'Approved' if agr.get('freelancer_approved', True) else 'Pending'}.",
            c["disclaimer"],
        ],
        "summary": f"{doc_state_label}: Agreement v{c['version']} between {c['client']['name']} and {c['freelancer']['name']} for {c['project_title']}.",
        "summary_by_ai": False,
        "signatures": {"buyer": sigs.get("client"), "seller": sigs.get("freelancer")} if sigs else {},
        "status": "signed" if is_final_signed else "awaiting",
        "hash": agr["content_hash"],
    }
    if "buyer" in pdf_doc["signatures"] and pdf_doc["signatures"]["buyer"] is None:
        del pdf_doc["signatures"]["buyer"]
    if "seller" in pdf_doc["signatures"] and pdf_doc["signatures"]["seller"] is None:
        del pdf_doc["signatures"]["seller"]
    return Response(
        agreement_doc.pdf(pdf_doc),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{c["agreement_uid"]}.pdf"'},
    )


# ------------------------------------------------------------ payments ---
@router.post("/projects/{project_id}/payment/order")
def create_payment_order(project_id: int, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if role != "client":
        raise HTTPException(403, "Only the client can initiate payment.")
    agr = ms.get_latest_agreement(project_id)
    if agr and agr["status"] == "rejected":
        agr = ms.get_last_accepted_agreement(project_id) or agr
    if not agr or agr["status"] != "signed":
        raise HTTPException(409, "Both parties must sign the electronic agreement before payment.")
    if proj["status"] in ("payment_verified", "project_confirmed"):
        raise HTTPException(409, "Payment has already been verified for this project.")

    amount_inr = float(agr["content"]["final_amount_inr"])
    amount_paise = int(round(amount_inr * 100))
    receipt_id = f"TW-RCPT-{project_id}-{secrets.token_hex(3).upper()}"
    try:
        order = payments.create_razorpay_order(
            amount_paise=amount_paise,
            receipt=receipt_id,
            notes={"project_id": str(project_id), "agreement_uid": agr["agreement_uid"]},
        )
    except payments.PaymentError as e:
        raise HTTPException(e.status, e.detail)

    pay = ms.create_payment(
        project_id=project_id,
        agreement_id=agr["id"],
        client_id=user["id"],
        order_id=order["order_id"],
        amount_paise=amount_paise,
        receipt_id=receipt_id,
        sandbox=True,
    )
    ms.update_project(project_id, status="payment_pending")
    with store._lock:
        db = store._db()
        if db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='trunego_sessions'").fetchone():
            db.execute("UPDATE trunego_sessions SET status='PAYMENT_PENDING' WHERE project_id=?", (project_id,))
            db.commit()
    return {
        "ok": True,
        "sandbox": True,
        "mode": order["mode"],
        "key_id": order["key_id"],
        "order_id": order["order_id"],
        "amount_paise": amount_paise,
        "currency": "INR",
        "receipt_id": receipt_id,
        "payment": pay,
        "prefill": {"name": user["name"], "email": user["email"]},
    }


class VerifyPaymentIn(BaseModel):
    razorpay_order_id: str = Field(min_length=4, max_length=120)
    razorpay_payment_id: str = Field(min_length=4, max_length=120)
    razorpay_signature: str = Field(min_length=8, max_length=200)


def _finalize_verified_payment(pay: dict, payment_id: str) -> dict:
    if pay["status"] == "paid":
        return pay
    proj = ms.get_project(pay["project_id"])
    latest_agr = ms.get_latest_agreement(pay["project_id"])
    if not latest_agr or latest_agr["id"] != pay["agreement_id"] or latest_agr["status"] != "signed":
        raise HTTPException(
            409,
            "Agreement version changed or is not signed by both parties; create a new payment order for the latest signed agreement.",
        )
    with store._lock:
        db = store._db()
        if proj:
            pol_row = db.execute(
                "SELECT policy_json FROM trunego_saved_policies WHERE service_id=?",
                (proj["service_id"],),
            ).fetchone() if db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='trunego_saved_policies'"
            ).fetchone() else None
            if pol_row:
                cap = int(json.loads(pol_row["policy_json"]).get("capacity", 1) or 1)
                confirmed = db.execute(
                    "SELECT COUNT(*) FROM projects WHERE freelancer_id=? AND status='project_confirmed' AND id!=?",
                    (proj["freelancer_id"], proj["id"]),
                ).fetchone()[0]
                if confirmed >= cap:
                    raise HTTPException(409, "Freelancer project capacity is already full.")
    updated_pay = ms.update_payment_status(pay["razorpay_order_id"], "paid", payment_id=payment_id)
    ms.update_project(pay["project_id"], status="project_confirmed")
    with store._lock:
        db = store._db()
        if db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='trunego_sessions'").fetchone():
            db.execute("UPDATE trunego_sessions SET status='PROJECT_CONFIRMED' WHERE project_id=?", (pay["project_id"],))
            db.commit()
    return updated_pay


@router.post("/projects/{project_id}/payment/verify")
def verify_payment(project_id: int, body: VerifyPaymentIn, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if role != "client":
        raise HTTPException(403, "Only the client can verify payment.")
    pay = ms.get_payment_by_order(body.razorpay_order_id)
    if not pay or pay["project_id"] != project_id:
        raise HTTPException(404, "Payment order not found for this project.")
    if not payments.verify_checkout_signature(body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
        ms.update_payment_status(body.razorpay_order_id, "failed")
        ms.update_project(project_id, status="payment_failed")
        raise HTTPException(400, "Invalid payment signature.")
    try:
        payments.verify_payment_with_razorpay(body.razorpay_payment_id, pay["razorpay_order_id"], pay["amount_paise"])
    except payments.PaymentError as e:
        ms.update_payment_status(body.razorpay_order_id, "failed")
        ms.update_project(project_id, status="payment_failed")
        raise HTTPException(e.status, e.detail)

    updated_pay = _finalize_verified_payment(pay, body.razorpay_payment_id)
    ms.record_payment_event(None, pay["razorpay_order_id"], body.razorpay_payment_id,
                            "checkout.verified", json.dumps(body.model_dump()), verified=True)
    return {"ok": True, "payment": updated_pay, "project": _public_project(ms.get_project(project_id), "client")}


@router.post("/projects/{project_id}/payment/sandbox-complete")
def sandbox_complete_payment(project_id: int, request: Request):
    """Complete a local sandbox payment when Razorpay keys are not configured (keeps secret on server)."""
    if payments.is_razorpay_configured():
        raise HTTPException(400, "Use Razorpay Checkout when RAZORPAY_KEY_ID is configured.")
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    if role != "client":
        raise HTTPException(403, "Only the client can complete payment.")
    pay = ms.get_latest_payment_for_project(project_id)
    if not pay or pay["status"] != "created":
        raise HTTPException(409, "No open payment order found. Create an order first.")
    fake_payment_id = f"pay_sandbox_{secrets.token_hex(8)}"
    sig = payments.sign_payload(pay["razorpay_order_id"], fake_payment_id)
    if not payments.verify_checkout_signature(pay["razorpay_order_id"], fake_payment_id, sig):
        raise HTTPException(500, "Sandbox signature generation failed.")
    updated_pay = _finalize_verified_payment(pay, fake_payment_id)
    ms.record_payment_event(None, pay["razorpay_order_id"], fake_payment_id,
                            "sandbox.verified", json.dumps({"order_id": pay["razorpay_order_id"]}), verified=True)
    return {"ok": True, "payment": updated_pay, "project": _public_project(ms.get_project(project_id), "client")}


class PaymentFailIn(BaseModel):
    order_id: str = Field(min_length=4, max_length=120)
    reason: Literal["failed", "cancelled"] = "failed"


@router.post("/projects/{project_id}/payment/fail")
def mark_payment_failed(project_id: int, body: PaymentFailIn, request: Request):
    user = _need_user(request)
    _, role = _project_for_participant(project_id, user["id"])
    if role != "client":
        raise HTTPException(403, "Only the client can report checkout status.")
    pay = ms.get_payment_by_order(body.order_id)
    if not pay or pay["project_id"] != project_id:
        raise HTTPException(404, "Payment order not found.")
    if pay["status"] == "paid":
        raise HTTPException(409, "Payment is already verified.")
    ms.update_payment_status(body.order_id, body.reason)
    proj = ms.update_project(project_id, status="payment_cancelled" if body.reason == "cancelled" else "payment_failed")
    return {"ok": True, "project": _public_project(proj, "client")}


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, x_razorpay_signature: Optional[str] = Header(default=None),
                           x_razorpay_event_id: Optional[str] = Header(default=None)):
    raw = await request.body()
    if not payments.verify_webhook_signature(raw, x_razorpay_signature):
        raise HTTPException(400, "Invalid webhook signature.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise HTTPException(400, "Invalid JSON payload.")

    event_type = payload.get("event") or "unknown"
    entity = ((payload.get("payload") or {}).get("payment") or {}).get("entity") or {}
    order_id = entity.get("order_id")
    payment_id = entity.get("id")
    event_id = x_razorpay_event_id or payload.get("id") or f"{event_type}:{order_id}:{payment_id}"

    is_new = ms.record_payment_event(event_id, order_id, payment_id, event_type, raw.decode("utf-8"), verified=True)
    if not is_new:
        return {"ok": True, "duplicate": True}

    if event_type in ("payment.captured", "order.paid") and order_id:
        pay = ms.get_payment_by_order(order_id)
        if pay and pay["status"] != "paid":
            if int(entity.get("amount", pay["amount_paise"])) == pay["amount_paise"] and entity.get("currency", "INR") == "INR":
                _finalize_verified_payment(pay, payment_id or f"pay_wh_{secrets.token_hex(6)}")
    elif event_type == "payment.failed" and order_id:
        pay = ms.get_payment_by_order(order_id)
        if pay and pay["status"] != "paid":
            ms.update_payment_status(order_id, "failed")
            ms.update_project(pay["project_id"], status="payment_failed")

    return {"ok": True, "duplicate": False}


@router.get("/projects/{project_id}/receipt")
def payment_receipt(project_id: int, request: Request):
    user = _need_user(request)
    proj, _ = _project_for_participant(project_id, user["id"])
    pay = ms.get_latest_payment_for_project(project_id)
    if not pay or pay["status"] != "paid":
        raise HTTPException(404, "No verified payment receipt found for this project.")
    agr = ms.get_latest_agreement(project_id)
    return {
        "receipt_id": pay["receipt_id"],
        "sandbox": pay["sandbox"],
        "label": "SANDBOX TEST RECEIPT — No real money collected",
        "project_id": proj["id"],
        "project_title": proj["title"],
        "client_name": proj["client_name"],
        "freelancer_name": proj["freelancer_name"],
        "agreement_uid": agr["agreement_uid"] if agr else None,
        "razorpay_order_id": pay["razorpay_order_id"],
        "razorpay_payment_id": pay["razorpay_payment_id"],
        "amount_inr": round(pay["amount_paise"] / 100, 2),
        "currency": pay["currency"],
        "status": pay["status"],
        "paid_at": datetime.fromtimestamp(pay["updated"], timezone.utc).strftime("%d %b %Y, %H:%M UTC"),
    }


# ----------------------------------------------------------- dashboards ---
@router.get("/projects")
def list_my_projects(request: Request):
    user = _need_user(request)
    items = []
    for p in ms.list_projects_for_user(user["id"]):
        role = "client" if p["client_id"] == user["id"] else "freelancer"
        items.append(_public_project(p, role))
    return {"projects": items}


@router.get("/projects/{project_id}")
def project_detail(project_id: int, request: Request):
    user = _need_user(request)
    proj, role = _project_for_participant(project_id, user["id"])
    return {"project": _public_project(proj, role)}
