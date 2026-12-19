"""TruNego v2 API router: 3-step TruWork UX, NL brief extraction, resumable SSE simulator, HITL, & mutual agreement."""
import asyncio
import json
import secrets
import time
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import artifacts, config, marketplace, marketplace_store as ms, negotiation_engine as eng, nl_parser, rag, store
from .llm import resolve_provider

router = APIRouter(prefix="/api/v2", tags=["TruNego v2 Simulator"])


def _ensure_policy_table() -> None:
    eng.init_schema()
    with store._lock:
        db = store._db()
        db.execute(
            "CREATE TABLE IF NOT EXISTS tn_policies("
            "service INTEGER PRIMARY KEY, owner INTEGER, version REAL, unit TEXT, body TEXT)"
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS trunego_saved_policies (
              service_id INTEGER PRIMARY KEY,
              owner_id INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'active',
              unit TEXT NOT NULL DEFAULT 'pages',
              policy_json TEXT NOT NULL,
              updated REAL NOT NULL
            )
            """
        )
        db.commit()


def _need_user(request: Request) -> dict:
    user = store.user_for(request.cookies.get("tn_session"))
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    return user


def _role_of(user_id: int) -> str:
    return ms.get_profile(user_id)["role"]


def _session_for_participant(neg_id: str, user_id: int) -> dict:
    row = eng.get_session_row(neg_id)
    if not row:
        raise HTTPException(404, "Negotiation session not found.")
    if user_id not in (row["client_id"], row["freelancer_id"]):
        raise HTTPException(403, "You are not authorized to access this negotiation.")
    return row


def build_why_trunego(client_brief: dict, proposal: Optional[dict], service_id: Optional[int] = None) -> dict:
    """Compare A (lowest fixed price), B (lowest initially compliant), and C (TruNego negotiated proposal)."""
    svcs = ms.list_services()
    cap = int(client_brief.get("max_budget", 0) or 0)
    max_days = int(client_brief.get("max_days", 14) or 14)
    min_revs = int(client_brief.get("revisions", 0) or 0)
    min_sup = int(client_brief.get("support_days", 0) or 0)

    option_a = None
    if svcs:
        cheapest = min(svcs, key=lambda s: float(s["base_price"]))
        option_a = {
            "label": "Option A — Lowest fixed-price option",
            "service_id": cheapest["id"],
            "service_title": cheapest["title"],
            "freelancer_name": cheapest["freelancer_name"],
            "price": int(round(cheapest["base_price"])),
            "delivery_days": int(cheapest["delivery_days"]),
            "revisions": int(cheapest["revisions"]),
            "meets_brief_without_negotiation": (
                cheapest["base_price"] <= cap
                and cheapest["delivery_days"] <= max_days
                and cheapest["revisions"] >= min_revs
                and cheapest["support_days"] >= min_sup
            ),
        }

    compliant = [
        s for s in svcs
        if (cap <= 0 or s["base_price"] <= cap)
        and s["delivery_days"] <= max_days
        and s["revisions"] >= min_revs
        and s["support_days"] >= min_sup
    ]
    option_b = None
    if compliant:
        best_b = min(compliant, key=lambda s: float(s["base_price"]))
        option_b = {
            "label": "Option B — Lowest initially compliant listing",
            "service_id": best_b["id"],
            "service_title": best_b["title"],
            "freelancer_name": best_b["freelancer_name"],
            "price": int(round(best_b["base_price"])),
            "delivery_days": int(best_b["delivery_days"]),
            "revisions": int(best_b["revisions"]),
        }

    target_svc = ms.get_service(service_id) if service_id else None
    option_c = None
    if proposal:
        listed = int(round(target_svc["base_price"])) if target_svc else int(proposal["price"])
        base_units = int(client_brief.get("target_units", proposal.get("units", 10)))
        scope_changed = int(proposal.get("units", base_units)) < base_units
        diff = listed - int(proposal["price"])
        note = (
            f"Adjusted scope to {proposal['units']} pages & {proposal['days']} days to meet your ₹{cap:,} cap (₹{max(0, diff):,} lower cost vs full listed scope)."
            if scope_changed
            else (
                f"Saved ₹{diff:,} below the listed quote while keeping the full {proposal['units']}-page scope."
                if diff > 0
                else "Matched full requirements at an agreed fee."
            )
        )
        option_c = {
            "label": "Option C — TruNego negotiated proposal",
            "price": int(proposal["price"]),
            "scope_units": int(proposal["units"]),
            "delivery_days": int(proposal["days"]),
            "revisions": int(proposal["revisions"]),
            "support_days": int(proposal["support"]),
            "scope_changed": scope_changed,
            "price_diff_from_listed": diff,
            "explanation": note,
        }

    return {
        "option_a_lowest_fixed": option_a,
        "option_b_lowest_compliant": option_b,
        "option_c_negotiated": option_c,
        "headline": (
            option_c["explanation"]
            if option_c
            else (
                "No fixed listing met every mandatory constraint; TruNego kept negotiations safe without breaking owner limits."
                if not option_b
                else "Compare fixed listings against TruNego negotiated outcomes."
            )
        ),
    }


def _persist_v2_artifacts(neg_id: str) -> None:
    """Save redacted 8-artifact packet for a finished v2 session."""
    row = eng.get_session_row(neg_id)
    if not row:
        return
    try:
        view = eng.public_view(neg_id, row["client_id"])
    except Exception:
        return
    why = build_why_trunego(json.loads(row["client_brief_json"]), view.get("proposal"), row["service_id"])
    art = artifacts.build_v2_artifacts(row, view, why)
    events = [
        {"type": "turn", "round": t["round"], "role": t["role"], "action": t["action"], "price": t["offer_price"]}
        for t in view["turns"]
    ]
    checks = [
        {"pair_id": neg_id, "check_name": g["category"], "passed": False, "category": g["safe_reason"]}
        for g in view["guardrail_events"]
    ] or [{"pair_id": neg_id, "check_name": "ALL_TURNS_VALIDATED", "passed": True, "category": "passed"}]
    artifacts.save_run_artifacts(
        neg_id=neg_id,
        source="truwork_v2",
        artifacts=art,
        events=events,
        checks=checks,
        owner_user_id=row["client_id"],
        client_user_id=row["client_id"],
        freelancer_user_id=row["freelancer_id"],
    )


# ------------------------------------------------ Freelancer Saved Policies ---
class PolicySaveIn(BaseModel):
    unit: str = Field(default="pages", min_length=1, max_length=24)
    quote: Optional[int] = Field(default=None, gt=0)
    floor: int = Field(..., ge=500, le=10_000_000)
    days: int = Field(default=10, ge=1, le=365)
    units: int = Field(default=10, ge=1, le=200)
    revisions: int = Field(default=2, ge=0, le=30)
    support: int = Field(default=14, ge=0, le=365)
    credit: int = Field(default=1000, ge=0, le=1_000_000)
    extension: int = Field(default=500, ge=0, le=1_000_000)
    capacity: int = Field(default=1, ge=1, le=20)
    mandatory_deliverables: list[str] = Field(default_factory=list)
    optional_deliverables: list[str] = Field(default_factory=list)
    payment_terms: str = Field(default="50% upfront, 50% on delivery", max_length=120)
    approval_mode: Literal["auto", "ask_below_target"] = "auto"
    strategy_preference: Literal["balanced", "firm", "cooperative"] = "balanced"
    enabled: bool = True


@router.get("/services/{service_id}/policy")
def get_service_policy(service_id: int, request: Request):
    _ensure_policy_table()
    user = _need_user(request)
    svc = ms.get_service(service_id)
    if not svc or not svc["active"]:
        raise HTTPException(404, "Service not found.")
    if _role_of(user["id"]) != "freelancer" or svc["freelancer_id"] != user["id"]:
        raise HTTPException(403, "Only the listing owner can view private policy limits.")

    with store._lock:
        db = store._db()
        saved = db.execute("SELECT * FROM trunego_saved_policies WHERE service_id=?", (service_id,)).fetchone()
        active_row = db.execute("SELECT unit, body FROM tn_policies WHERE service=? AND owner=?", (service_id, user["id"])).fetchone()

    if saved:
        pol = json.loads(saved["policy_json"])
        return {
            "service_id": service_id,
            "status": saved["status"] if active_row or saved["status"] != "active" else "active",
            "enabled": bool(active_row),
            "unit": saved["unit"],
            "policy": pol,
        }
    default_floor = max(500, int(round(svc["base_price"] * 0.8)))
    return {
        "service_id": service_id,
        "status": "active" if active_row else "disabled",
        "enabled": bool(active_row),
        "unit": active_row["unit"] if active_row else "pages",
        "policy": json.loads(active_row["body"]) if active_row else {
            "quote": int(round(svc["base_price"])),
            "floor": default_floor,
            "units": 10,
            "days": int(svc["delivery_days"]),
            "revisions": int(svc["revisions"]),
            "support": int(svc["support_days"]),
            "credit": 1000,
            "extension": 500,
            "capacity": 1,
            "mandatory_deliverables": [],
            "optional_deliverables": [],
            "payment_terms": "50% upfront, 50% on delivery",
            "approval_mode": "auto",
            "strategy_preference": "balanced",
        },
    }


@router.put("/services/{service_id}/policy")
def save_service_policy(service_id: int, body: PolicySaveIn, request: Request):
    _ensure_policy_table()
    user = _need_user(request)
    if _role_of(user["id"]) != "freelancer":
        raise HTTPException(403, "Only freelancer accounts can configure service policies.")
    svc = ms.get_service(service_id)
    if not svc or not svc["active"] or svc["freelancer_id"] != user["id"]:
        raise HTTPException(403, "Only the listing owner can configure this policy.")

    quote = int(body.quote or round(svc["base_price"]))
    if body.floor > quote:
        raise HTTPException(422, "Minimum acceptable fee cannot exceed the listed price.")

    pol_dict = body.model_dump()
    pol_dict["quote"] = quote
    tn_body = {
        "quote": quote,
        "floor": body.floor,
        "units": body.units,
        "days": body.days,
        "revisions": body.revisions,
        "support": body.support,
        "credit": body.credit,
        "extension": body.extension,
        "capacity": body.capacity,
    }
    now = time.time()
    status = "active" if body.enabled else "suspended"
    with store._lock:
        db = store._db()
        db.execute(
            "INSERT OR REPLACE INTO trunego_saved_policies (service_id, owner_id, status, unit, policy_json, updated) VALUES (?,?,?,?,?,?)",
            (service_id, user["id"], status, body.unit, json.dumps(pol_dict), now),
        )
        if body.enabled:
            db.execute(
                "INSERT OR REPLACE INTO tn_policies (service, owner, version, unit, body) VALUES (?,?,?,?,?)",
                (service_id, user["id"], svc["updated"], body.unit, json.dumps(tn_body)),
            )
        else:
            db.execute("DELETE FROM tn_policies WHERE service=? AND owner=?", (service_id, user["id"]))
        db.commit()
    return {"ok": True, "enabled": body.enabled, "status": status, "policy": pol_dict}


@router.post("/services/{service_id}/policy/status")
def set_policy_status(service_id: int, action: Literal["enable", "suspend", "revoke"], request: Request):
    _ensure_policy_table()
    user = _need_user(request)
    if _role_of(user["id"]) != "freelancer":
        raise HTTPException(403, "Only freelancer accounts can manage AI policies.")
    svc = ms.get_service(service_id)
    if not svc or svc["freelancer_id"] != user["id"]:
        raise HTTPException(403, "Only the listing owner can manage this AI policy.")

    with store._lock:
        db = store._db()
        saved = db.execute("SELECT * FROM trunego_saved_policies WHERE service_id=?", (service_id,)).fetchone()
        if action in ("suspend", "revoke"):
            new_status = "suspended" if action == "suspend" else "revoked"
            db.execute("DELETE FROM tn_policies WHERE service=? AND owner=?", (service_id, user["id"]))
            if saved:
                db.execute("UPDATE trunego_saved_policies SET status=?, updated=? WHERE service_id=?",
                           (new_status, time.time(), service_id))
            db.commit()
            return {"ok": True, "enabled": False, "status": new_status}

        # action == "enable"
        if not saved:
            pol = {
                "quote": int(round(svc["base_price"])),
                "floor": max(500, int(round(svc["base_price"] * 0.8))),
                "units": 10,
                "days": int(svc["delivery_days"]),
                "revisions": int(svc["revisions"]),
                "support": int(svc["support_days"]),
                "credit": 1000,
                "extension": 500,
                "capacity": 1,
            }
            unit = "pages"
            db.execute(
                "INSERT OR REPLACE INTO trunego_saved_policies VALUES (?,?,?,?,?,?)",
                (service_id, user["id"], "active", unit, json.dumps(pol), time.time()),
            )
        else:
            pol = json.loads(saved["policy_json"])
            unit = saved["unit"]
            db.execute("UPDATE trunego_saved_policies SET status='active', updated=? WHERE service_id=?",
                       (time.time(), service_id))
        tn_body = {k: pol[k] for k in ("quote", "floor", "units", "days", "revisions", "support", "credit", "extension") if k in pol}
        tn_body["capacity"] = pol.get("capacity", 1)
        db.execute("INSERT OR REPLACE INTO tn_policies VALUES (?,?,?,?,?)",
                   (service_id, user["id"], svc["updated"], unit, json.dumps(tn_body)))
        db.commit()
    return {"ok": True, "enabled": True, "status": "active"}


# ------------------------------------------- NL Brief Extraction & Sessions ---
class ExtractIn(BaseModel):
    text: str = Field(min_length=2, max_length=1500)
    use_llm: bool = True


@router.post("/brief/extract")
def extract_brief(body: ExtractIn, request: Request):
    if body.use_llm:
        _need_user(request)
    try:
        res = nl_parser.extract_client_brief(body.text, use_llm=body.use_llm and bool(config.GEMINI_API_KEY))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"extracted": res, "method": res.get("extraction_method", "deterministic"), "clarification_needed": None}


class StartNegotiationIn(BaseModel):
    service_id: int
    work_summary: str = Field(default="Custom freelance project", min_length=2, max_length=500)
    max_budget: int = Field(..., ge=500, le=10_000_000)
    max_days: int = Field(default=14, ge=1, le=365)
    target_units: int = Field(default=10, ge=1, le=200)
    min_units: int = Field(default=7, ge=1, le=200)
    revisions: int = Field(default=2, ge=0, le=30)
    support_days: int = Field(default=7, ge=0, le=365)
    priority: Literal["scope", "price", "speed"] = "scope"
    mandatory_deliverables: list[str] = Field(default_factory=list)
    compromise_notes: str = Field(default="", max_length=300)
    persona: Literal["collaborative", "firm", "balanced"] = "balanced"
    provider: Literal["auto", "mock", "gemini"] = "auto"
    max_rounds: int = Field(default=5, ge=2, le=8)
    sync: bool = False


@router.post("/negotiations")
def start_v2_negotiation(body: StartNegotiationIn, request: Request):
    user = _need_user(request)
    if _role_of(user["id"]) != "client":
        raise HTTPException(403, "Only client accounts can initiate service negotiations.")
    svc = ms.get_service(body.service_id)
    if not svc or not svc["active"]:
        raise HTTPException(404, "Service not found.")
    if svc["freelancer_id"] == user["id"]:
        raise HTTPException(409, "You cannot negotiate on your own listing.")
    if body.min_units > body.target_units:
        raise HTTPException(422, "Minimum acceptable scope cannot exceed requested scope.")

    prov = resolve_provider(config.LLM_PROVIDER if body.provider == "auto" else body.provider)
    brief = {
        "work_summary": body.work_summary,
        "max_budget": body.max_budget,
        "max_days": body.max_days,
        "target_units": body.target_units,
        "min_units": body.min_units,
        "revisions": body.revisions,
        "support_days": body.support_days,
        "priority": body.priority,
        "mandatory_deliverables": body.mandatory_deliverables,
        "compromise_notes": body.compromise_notes,
        "persona": body.persona,
    }
    try:
        sess = eng.create_negotiation(
            service_id=body.service_id,
            client_id=user["id"],
            client_brief=brief,
            provider=prov,
            max_rounds=body.max_rounds,
            mode="one_to_one",
        )
    except ValueError as e:
        raise HTTPException(400, str(e))

    neg_id = sess["neg_id"]
    if body.sync:
        res = eng.step_negotiation(neg_id, pace_s=0.0)
        if res["status"] in ("PROPOSAL_READY", "NO_DEAL"):
            _persist_v2_artifacts(neg_id)
    else:
        eng.start_background(neg_id, pace_s=config.TURN_PACE_SECONDS)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(brief, view.get("proposal"), body.service_id)
    return view


class OneToManyIn(BaseModel):
    work_summary: str = Field(default="Custom project", min_length=2, max_length=500)
    max_budget: int = Field(..., ge=500, le=10_000_000)
    max_days: int = Field(default=14, ge=1, le=365)
    target_units: int = Field(default=10, ge=1, le=200)
    min_units: int = Field(default=7, ge=1, le=200)
    revisions: int = Field(default=2, ge=0, le=30)
    support_days: int = Field(default=7, ge=0, le=365)
    priority: Literal["scope", "price", "speed"] = "scope"
    mandatory_deliverables: list[str] = Field(default_factory=list)
    service_ids: Optional[list[int]] = None
    provider: Literal["auto", "mock", "gemini"] = "auto"


@router.post("/negotiations/one-to-many")
def start_one_to_many(body: OneToManyIn, request: Request):
    user = _need_user(request)
    if _role_of(user["id"]) != "client":
        raise HTTPException(403, "Only client accounts can run 1-to-many comparison.")
    prov = "mock" if body.provider != "gemini" else resolve_provider("gemini")
    brief = body.model_dump(exclude={"service_ids", "provider"})
    try:
        res = eng.run_one_to_many(user["id"], brief, provider=prov, service_ids=body.service_ids)
    except ValueError as e:
        raise HTTPException(400, str(e))

    for c in res["comparison"]:
        _persist_v2_artifacts(c["neg_id"])
    rec = next((c for c in res["comparison"] if c["neg_id"] == res["recommended_neg_id"]), None)
    res["why_trunego"] = build_why_trunego(
        brief,
        {
            "price": rec["negotiated_price"],
            "units": rec["scope_units"],
            "days": rec["delivery_days"],
            "revisions": rec["revisions"],
            "support": rec["support_days"],
        } if rec else None,
        rec["service_id"] if rec else None,
    )
    return res


@router.get("/negotiations")
def list_my_v2_negotiations(request: Request):
    eng.init_schema()
    user = _need_user(request)
    with store._lock:
        rows = store._db().execute(
            "SELECT * FROM trunego_sessions WHERE client_id=? OR freelancer_id=? ORDER BY updated DESC LIMIT 50",
            (user["id"], user["id"]),
        ).fetchall()
    items = []
    notifications = []
    for r in rows:
        d = dict(r)
        st = json.loads(d["state_json"])
        role = "client" if d["client_id"] == user["id"] else "freelancer"
        prop = st.get("proposal")
        item = {
            "neg_id": d["neg_id"],
            "service_id": d["service_id"],
            "project_id": d.get("project_id"),
            "service_title": st.get("service_title"),
            "client_name": st.get("client_name"),
            "freelancer_name": st.get("freelancer_name"),
            "your_role": role,
            "mode": d["mode"],
            "status": d["status"],
            "paused": bool(d["paused"]),
            "round": d["round"],
            "max_rounds": d["max_rounds"],
            "provider_used": d["provider_used"],
            "proposed_price": prop["price"] if prop else None,
            "updated": d["updated"],
        }
        items.append(item)
        if (role == "client" and d["status"] == "WAITING_FOR_CLIENT") or (
            role == "freelancer" and d["status"] == "WAITING_FOR_FREELANCER"
        ):
            notifications.append({"neg_id": d["neg_id"], "kind": "action_required", "text": f"{st.get('service_title')}: AI needs your decision."})
        elif d["status"] == "PROPOSAL_READY":
            notifications.append({"neg_id": d["neg_id"], "kind": "proposal_ready", "text": f"{st.get('service_title')}: Proposal ready (₹{prop['price']:,}) — approve to generate agreement."})
        elif d["status"] in ("AGREEMENT_GENERATED", "SIGNED"):
            notifications.append({"neg_id": d["neg_id"], "kind": "agreement", "text": f"{st.get('service_title')}: Electronic agreement awaiting action."})
    return {"negotiations": items, "notifications": notifications}


@router.get("/negotiations/{neg_id}")
def get_v2_negotiation(neg_id: str, request: Request):
    user = _need_user(request)
    row = _session_for_participant(neg_id, user["id"])
    if row["status"] in ("PROPOSAL_READY", "NO_DEAL"):
        with store._lock:
            exists = store._db().execute("SELECT 1 FROM negotiation_artifacts WHERE neg_id=?", (neg_id,)).fetchone()
        if not exists:
            _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(row["client_brief_json"]), view.get("proposal"), row["service_id"])
    return view


@router.get("/negotiations/{neg_id}/events")
async def stream_v2_negotiation(neg_id: str, request: Request):
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])

    async def gen():
        last_sig = None
        for idx in range(1200):
            if await request.is_disconnected():
                break
            row = eng.get_session_row(neg_id)
            if not row:
                break
            view = eng.public_view(neg_id, user["id"])
            sig = (
                view["status"],
                view["paused"],
                view.get("client_control_mode"),
                view.get("freelancer_control_mode"),
                view.get("control_revision"),
                view.get("turn_owner"),
                view.get("offer_version"),
                len(view["turns"]),
                len(view.get("messages") or []),
                len(view["activities"]),
                (view["pending_approval"] or {}).get("approval_id"),
                tuple(sorted((view.get("approvals") or {}).items())),
                view.get("project_id"),
                row["updated"],
            )
            if sig != last_sig:
                last_sig = sig
                if view["status"] in ("PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING", "PROJECT_CONFIRMED", "NO_DEAL"):
                    if view["status"] in ("PROPOSAL_READY", "NO_DEAL"):
                        _persist_v2_artifacts(neg_id)
                    view["why_trunego"] = build_why_trunego(json.loads(row["client_brief_json"]), view.get("proposal"), row["service_id"])
                yield f"data: {json.dumps(view, ensure_ascii=False, default=str)}\n\n"
            elif idx > 0 and idx % 30 == 0:
                yield ": keepalive\n\n"
            if view["status"] in ("NO_DEAL", "CANCELLED", "PROJECT_CONFIRMED"):
                break
            idle_state = view["status"] in eng.WAITING_STATES or view["status"] in ("PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING")
            await asyncio.sleep(0.5 if idle_state else 0.35)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.post("/negotiations/{neg_id}/step")
def step_v2_negotiation(neg_id: str, request: Request):
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    res = eng.step_negotiation(neg_id, pace_s=0.0)
    if res["status"] in ("PROPOSAL_READY", "NO_DEAL"):
        _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(res["client_brief_json"]), view.get("proposal"), res["service_id"])
    return view


class HumanDecisionIn(BaseModel):
    approval_id: str = Field(min_length=4, max_length=64)
    decision: Literal["increase_budget", "adjust_scope", "keep_limit", "revise_floor", "walk_away"]
    new_amount: Optional[int] = Field(default=None, ge=500, le=10_000_000)
    new_min_units: Optional[int] = Field(default=None, ge=1, le=200)
    sync: bool = False


@router.post("/negotiations/{neg_id}/decision")
def submit_human_decision(neg_id: str, body: HumanDecisionIn, request: Request):
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    try:
        res = eng.apply_human_decision(
            neg_id=neg_id,
            user_id=user["id"],
            approval_id=body.approval_id,
            decision=body.decision,
            new_amount=body.new_amount,
            new_min_units=body.new_min_units,
            pace_s=0.0 if body.sync else config.TURN_PACE_SECONDS,
            run_sync=body.sync,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if res["status"] in ("PROPOSAL_READY", "NO_DEAL"):
        _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(res["client_brief_json"]), view.get("proposal"), res["service_id"])
    return view


@router.post("/negotiations/{neg_id}/pause")
def pause_v2(neg_id: str, request: Request):
    user = _need_user(request)
    try:
        eng.pause_session(neg_id, user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    return eng.public_view(neg_id, user["id"])


@router.post("/negotiations/{neg_id}/resume")
def resume_v2(neg_id: str, request: Request, sync: bool = False):
    user = _need_user(request)
    row = _session_for_participant(neg_id, user["id"])
    if row["paused_by"] and row["paused_by"] != user["id"]:
        raise HTTPException(403, "Only the participant who paused can resume.")
    if row["status"] in eng.WAITING_STATES or row["status"] in eng.TERMINAL_STATES:
        return eng.public_view(neg_id, user["id"])
    try:
        with store._lock:
            store._db().execute("UPDATE trunego_sessions SET paused=0, paused_by=NULL, updated=? WHERE neg_id=?", (time.time(), neg_id))
            store._db().commit()
        if sync:
            res = eng.step_negotiation(neg_id, pace_s=0.0)
            if res["status"] in ("PROPOSAL_READY", "NO_DEAL"):
                _persist_v2_artifacts(neg_id)
        else:
            eng.start_background(neg_id, pace_s=config.TURN_PACE_SECONDS)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    return eng.public_view(neg_id, user["id"])


@router.post("/negotiations/{neg_id}/cancel")
def cancel_v2(neg_id: str, request: Request):
    user = _need_user(request)
    try:
        eng.cancel_session(neg_id, user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    return eng.public_view(neg_id, user["id"])


@router.post("/negotiations/{neg_id}/take-control")
def take_control_v2(neg_id: str, request: Request):
    """Switch ONLY the authenticated participant's control mode to HUMAN atomically."""
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    try:
        eng.take_control(neg_id, user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(eng.get_session_row(neg_id)["client_brief_json"]), view.get("proposal"), view["service_id"])
    return view


class HandBackIn(BaseModel):
    sync: bool = False


@router.post("/negotiations/{neg_id}/hand-back")
def hand_back_v2(neg_id: str, request: Request, body: Optional[HandBackIn] = None):
    """Return ONLY the authenticated participant's control mode to AI and resume cleanly."""
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    sync_flag = bool(body.sync) if body else False
    try:
        out_row = eng.hand_back_control(
            neg_id, user["id"], run_sync=sync_flag, pace_s=0.0 if sync_flag else config.TURN_PACE_SECONDS
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))
    if out_row and out_row["status"] in ("PROPOSAL_READY", "NO_DEAL"):
        _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(out_row["client_brief_json"]), view.get("proposal"), view["service_id"])
    return view


class ManualMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=1500)
    client_msg_id: Optional[str] = Field(default=None, max_length=80)


@router.post("/negotiations/{neg_id}/manual-message")
def manual_message_v2(neg_id: str, body: ManualMessageIn, request: Request):
    """Send a conversational message during negotiation without advancing rounds or auto-accepting."""
    user = _need_user(request)
    row = _session_for_participant(neg_id, user["id"])
    try:
        msg, ai_reply, created_new = eng.submit_manual_message(
            neg_id, user["id"], body.message, client_msg_id=body.client_msg_id
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    view = eng.public_view(neg_id, user["id"])
    view["message_sent"] = msg
    view["ai_reply"] = ai_reply
    view["deduplicated"] = not created_new
    return view


class ManualOfferIn(BaseModel):
    offer_price: int = Field(..., ge=500, le=10_000_000)
    delivery_days: int = Field(..., ge=1, le=365)
    scope_units: Optional[int] = Field(default=None, ge=1, le=200)
    revisions: int = Field(default=2, ge=0, le=30)
    support_days: int = Field(default=14, ge=0, le=365)
    scope_note: str = Field(default="", max_length=240)
    conditions: str = Field(default="", max_length=240)
    message: str = Field(default="", max_length=600)
    client_msg_id: Optional[str] = Field(default=None, max_length=80)
    sync: bool = False


@router.post("/negotiations/{neg_id}/manual-offer")
def manual_offer_v2(neg_id: str, body: ManualOfferIn, request: Request):
    """Submit a validated structured human counteroffer and trigger opposing AI if active."""
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    try:
        out_row, created_new = eng.submit_manual_offer(
            neg_id,
            user["id"],
            offer_price=body.offer_price,
            delivery_days=body.delivery_days,
            scope_units=body.scope_units,
            revisions=body.revisions,
            support_days=body.support_days,
            scope_note=body.scope_note,
            conditions=body.conditions,
            message=body.message,
            client_msg_id=body.client_msg_id,
            run_sync=body.sync,
            pace_s=0.0 if body.sync else config.TURN_PACE_SECONDS,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if out_row and out_row["status"] in ("PROPOSAL_READY", "NO_DEAL"):
        _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["deduplicated"] = not created_new
    view["why_trunego"] = build_why_trunego(json.loads(out_row["client_brief_json"]), view.get("proposal"), view["service_id"])
    return view


class AcceptOfferIn(BaseModel):
    offer_version: Optional[int] = None


@router.post("/negotiations/{neg_id}/accept-offer")
def accept_offer_v2(neg_id: str, request: Request, body: Optional[AcceptOfferIn] = None):
    """Explicitly accept the latest valid opposing offer."""
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    try:
        out_row = eng.accept_current_offer(
            neg_id, user["id"], expected_offer_version=(body.offer_version if body else None)
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if out_row and out_row["status"] == "PROPOSAL_READY":
        _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(out_row["client_brief_json"]), view.get("proposal"), view["service_id"])
    return view


class WalkAwayIn(BaseModel):
    reason: str = Field(default="", max_length=240)


@router.post("/negotiations/{neg_id}/walk-away")
def walk_away_v2(neg_id: str, request: Request, body: Optional[WalkAwayIn] = None):
    """Explicitly walk away from the negotiation (NO_DEAL)."""
    user = _need_user(request)
    _session_for_participant(neg_id, user["id"])
    try:
        out_row = eng.hybrid_walk_away(neg_id, user["id"], reason=(body.reason if body else ""))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    _persist_v2_artifacts(neg_id)
    view = eng.public_view(neg_id, user["id"])
    view["why_trunego"] = build_why_trunego(json.loads(out_row["client_brief_json"]), view.get("proposal"), view["service_id"])
    return view


class InterveneIn(BaseModel):
    instruction_text: str = Field(default="", max_length=300)
    max_budget: Optional[int] = Field(default=None, ge=500, le=10_000_000)
    max_days: Optional[int] = Field(default=None, ge=1, le=365)
    min_units: Optional[int] = Field(default=None, ge=1, le=200)
    revisions: Optional[int] = Field(default=None, ge=0, le=30)
    support_days: Optional[int] = Field(default=None, ge=0, le=365)
    priority: Optional[Literal["scope", "price", "speed", "balanced"]] = None
    quote: Optional[int] = Field(default=None, ge=500, le=10_000_000)
    floor: Optional[int] = Field(default=None, ge=500, le=10_000_000)
    days: Optional[int] = Field(default=None, ge=1, le=365)
    units: Optional[int] = Field(default=None, ge=1, le=200)
    support: Optional[int] = Field(default=None, ge=0, le=365)
    payment_terms: Optional[str] = Field(default=None, max_length=120)
    resume_ai: bool = True
    sync: bool = False


@router.post("/negotiations/{neg_id}/intervene")
def intervene_v2(neg_id: str, body: InterveneIn, request: Request):
    """Owner-only live intervention: pause-safe update of instructions/limits + resume AI or stay manual."""
    user = _need_user(request)
    row = _session_for_participant(neg_id, user["id"])
    updates = body.model_dump(exclude={"instruction_text", "sync", "resume_ai"}, exclude_none=True)
    role = "client" if user["id"] == row["client_id"] else "freelancer"
    stay_manual = (not body.resume_ai) or (row.get(f"{role}_control_mode") == "HUMAN" and not body.resume_ai)
    try:
        out_row, meta = eng.apply_owner_intervention(
            neg_id=neg_id,
            user_id=user["id"],
            updates=updates,
            instruction_text=body.instruction_text,
            run_sync=False if stay_manual else body.sync,
            pace_s=0.0 if body.sync else config.TURN_PACE_SECONDS,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))

    if body.resume_ai and row.get(f"{role}_control_mode") == "HUMAN":
        out_row = eng.hand_back_control(neg_id, user["id"], run_sync=body.sync, pace_s=0.0 if body.sync else config.TURN_PACE_SECONDS)
    elif not body.resume_ai and row.get(f"{role}_control_mode") == "AI":
        out_row = eng.take_control(neg_id, user["id"])

    if body.sync and out_row["status"] in ("PROPOSAL_READY", "NO_DEAL"):
        _persist_v2_artifacts(neg_id)

    other_id = row["freelancer_id"] if user["id"] == row["client_id"] else row["client_id"]
    ms.add_notification(
        user_id=other_id,
        kind="intervention",
        title="Negotiation instructions updated",
        body=f"{user['name']} updated agent preferences and resumed the negotiation.",
        target_type="negotiation",
        target_id=neg_id,
    )
    view = eng.public_view(neg_id, user["id"])
    view["intervention_meta"] = meta
    return view


class V2DealApproveIn(BaseModel):
    approved: bool = True


@router.post("/negotiations/{neg_id}/approve-deal")
def approve_v2_deal(neg_id: str, body: V2DealApproveIn, request: Request):
    """Mutual approval converts a PROPOSAL_READY negotiation into a TruWork project + v1 e-agreement."""
    user = _need_user(request)
    row = _session_for_participant(neg_id, user["id"])
    if row["status"] not in ("PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED"):
        raise HTTPException(409, "Deal approval is available only when a proposal is ready.")

    state = json.loads(row["state_json"])
    if not body.approved:
        state["outcome"] = "NO_DEAL"
        state["reason"] = "Proposal rejected before agreement generation."
        with store._lock:
            store._db().execute("UPDATE trunego_sessions SET status='NO_DEAL', pending_approval_json=NULL, state_json=?, updated=? WHERE neg_id=?",
                                (json.dumps(state), time.time(), neg_id))
            store._db().commit()
        _persist_v2_artifacts(neg_id)
        return eng.public_view(neg_id, user["id"])

    role = "client" if row["client_id"] == user["id"] else "freelancer"
    approvals = dict(state.get("approvals") or {"client": False, "freelancer": False})
    approvals[role] = True
    state["approvals"] = approvals
    policy = json.loads(row["freelancer_policy_json"])
    brief = json.loads(row["client_brief_json"])
    view = eng.public_view(neg_id, user["id"])
    prop = view.get("proposal")

    project_id = row.get("project_id")
    new_status = "APPROVED" if not (approvals["client"] and approvals["freelancer"]) else "AGREEMENT_GENERATED"

    with store._lock:
        db = store._db()
        if approvals["client"] and approvals["freelancer"] and not project_id:
            # Atomic capacity check to prevent double booking across concurrent clients
            cap = int(policy.get("capacity", 1) or 1)
            active_confirmed = db.execute(
                "SELECT COUNT(*) FROM projects WHERE freelancer_id=? AND status='project_confirmed'",
                (row["freelancer_id"],),
            ).fetchone()[0]
            if active_confirmed >= cap:
                raise HTTPException(409, "Freelancer capacity is already full for active confirmed projects.")

        db.execute(
            "UPDATE trunego_sessions SET status=?, pending_approval_json=NULL, state_json=?, updated=? WHERE neg_id=?",
            (new_status if approvals["client"] and approvals["freelancer"] else "PROPOSAL_READY", json.dumps(state), time.time(), neg_id),
        )
        db.commit()

    if approvals["client"] and approvals["freelancer"] and not project_id and prop:
        svc = ms.get_service(row["service_id"])
        agreed_terms = {
            "Scope": f"{prop['units']} {policy.get('unit', 'pages')} ({brief.get('work_summary', '')[:120]})",
            "Delivery deadline": f"{prop['days']} days from confirmation",
            "Revisions": f"{prop['revisions']} revision rounds",
            "Payment terms": policy.get("payment_terms", "100% upon mutual agreement signing (Sandbox Test Payment)"),
            "Support period": f"{prop['support']} days post-delivery support",
        }
        proj = ms.create_project(
            service_id=row["service_id"],
            client_id=row["client_id"],
            freelancer_id=row["freelancer_id"],
            title=state["service_title"],
            description=brief.get("work_summary") or (svc["description"] if svc else ""),
            room_code=neg_id,
            client_token=secrets.token_urlsafe(12),
        )
        proj = ms.update_project(
            proj["id"],
            status="agreement_generated",
            negotiation_outcome="deal",
            agreed_price=float(prop["price"]),
            agreed_terms=agreed_terms,
            fairness_summary=view.get("fairness"),
            client_deal_approved=1,
            freelancer_deal_approved=1,
        )
        content = marketplace._build_agreement_content(proj, svc, version=1)
        ms.create_agreement(proj["id"], content["agreement_uid"], 1, content, marketplace._agreement_hash(content))
        project_id = proj["id"]
        with store._lock:
            store._db().execute(
                "UPDATE trunego_sessions SET project_id=?, status='AGREEMENT_GENERATED', updated=? WHERE neg_id=?",
                (project_id, time.time(), neg_id),
            )
            store._db().commit()

    _persist_v2_artifacts(neg_id)
    out = eng.public_view(neg_id, user["id"])
    out["approvals"] = approvals
    out["project_id"] = project_id
    out["why_trunego"] = build_why_trunego(brief, prop, row["service_id"])
    return out


# ----------------------------------------- One-Click Freelancer & Client UX ---
class FreelancerExtractIn(BaseModel):
    text: str = Field(min_length=3, max_length=1200)


@router.post("/freelancer/extract")
def extract_freelancer_setup(body: FreelancerExtractIn, request: Request):
    user = _need_user(request)
    if _role_of(user["id"]) != "freelancer":
        raise HTTPException(403, "Only freelancer accounts can configure service policies.")
    try:
        res = nl_parser.extract_freelancer_brief(body.text)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return res


class FreelancerActivateIn(BaseModel):
    service_id: Optional[int] = None
    title: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=5, max_length=1200)
    category: str = Field(default="web-dev", max_length=40)
    listed_price: int = Field(..., ge=500, le=10_000_000)
    private_min_fee: int = Field(..., ge=500, le=10_000_000)
    delivery_days: int = Field(..., ge=1, le=365)
    units: int = Field(default=10, ge=1, le=200)
    revisions: int = Field(default=2, ge=0, le=30)
    support_days: int = Field(default=14, ge=0, le=365)
    credit: int = Field(default=1000, ge=0, le=1_000_000)
    extension: int = Field(default=500, ge=0, le=1_000_000)
    capacity: int = Field(default=2, ge=1, le=20)
    payment_terms: str = Field(default="50% upfront, 50% on delivery", max_length=120)
    strategy_preference: Literal["balanced", "firm", "cooperative"] = "balanced"
    deliverables: list[str] = Field(default_factory=list)
    optional_deliverables: list[str] = Field(default_factory=list)


@router.post("/freelancer/activate")
def activate_freelancer_agent(body: FreelancerActivateIn, request: Request):
    """Atomic 1-click Freelancer onboarding/update: creates or updates public service AND confidential policy together."""
    _ensure_policy_table()
    ms.init_schema()
    user = _need_user(request)
    if _role_of(user["id"]) != "freelancer":
        raise HTTPException(403, "Only freelancer accounts can activate a service agent.")
    if body.private_min_fee > body.listed_price:
        raise HTTPException(422, "Private minimum fee cannot exceed your listed price.")

    cat = body.category if body.category in ms.CATEGORIES else "web-dev"
    safe_title = nl_parser.sanitize_public_service_text(body.title)[:120]
    safe_desc = nl_parser.sanitize_public_service_text(body.description)[:1200]
    if str(body.private_min_fee) in safe_desc or str(body.private_min_fee) in safe_title:
        safe_desc = safe_desc.replace(str(body.private_min_fee), "").strip()
        safe_title = safe_title.replace(str(body.private_min_fee), "").strip() or "Custom Freelance Service"
    if len(safe_desc) < 10:
        safe_desc = f"{safe_title} — deliverables, revisions, and post-delivery support included."

    now = time.time()
    pol_dict = {
        "unit": "pages",
        "quote": body.listed_price,
        "floor": body.private_min_fee,
        "units": body.units,
        "days": body.delivery_days,
        "revisions": body.revisions,
        "support": body.support_days,
        "credit": body.credit,
        "extension": body.extension,
        "capacity": body.capacity,
        "mandatory_deliverables": body.deliverables,
        "optional_deliverables": body.optional_deliverables,
        "payment_terms": body.payment_terms,
        "approval_mode": "auto",
        "strategy_preference": body.strategy_preference,
        "enabled": True,
    }
    tn_body = {k: pol_dict[k] for k in ("quote", "floor", "units", "days", "revisions", "support", "credit", "extension", "capacity")}

    with store._lock:
        db = store._db()
        target_sid = body.service_id
        if target_sid is not None:
            existing = db.execute("SELECT id, freelancer_id, active FROM services WHERE id=?", (target_sid,)).fetchone()
            if not existing or not existing["active"]:
                raise HTTPException(404, "Service not found.")
            if existing["freelancer_id"] != user["id"]:
                raise HTTPException(403, "Only the listing owner can update this service.")
        else:
            dup = db.execute(
                "SELECT id FROM services WHERE freelancer_id=? AND active=1 AND LOWER(TRIM(title))=LOWER(TRIM(?)) LIMIT 1",
                (user["id"], safe_title),
            ).fetchone()
            if dup:
                target_sid = dup["id"]

        try:
            db.execute("BEGIN")
            if target_sid is not None:
                db.execute(
                    "UPDATE services SET title=?, category=?, description=?, base_price=?, "
                    "delivery_days=?, revisions=?, support_days=?, deliverables=?, updated=? WHERE id=? AND freelancer_id=?",
                    (
                        safe_title, cat, safe_desc, float(body.listed_price),
                        body.delivery_days, body.revisions, body.support_days,
                        json.dumps(body.deliverables), now, target_sid, user["id"],
                    ),
                )
                sid = target_sid
            else:
                cur = db.execute(
                    "INSERT INTO services (freelancer_id, title, category, description, base_price, "
                    "delivery_days, revisions, support_days, deliverables, thumbnail_url, created, updated) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        user["id"], safe_title, cat, safe_desc, float(body.listed_price),
                        body.delivery_days, body.revisions, body.support_days,
                        json.dumps(body.deliverables), "", now, now,
                    ),
                )
                sid = cur.lastrowid
            db.execute(
                "INSERT OR REPLACE INTO trunego_saved_policies (service_id, owner_id, status, unit, policy_json, updated) "
                "VALUES (?,?,?,?,?,?)",
                (sid, user["id"], "active", "pages", json.dumps(pol_dict), now),
            )
            db.execute(
                "INSERT OR REPLACE INTO tn_policies (service, owner, version, unit, body) VALUES (?,?,?,?,?)",
                (sid, user["id"], now, "pages", json.dumps(tn_body)),
            )
            db.commit()
        except Exception as e:
            db.rollback()
            raise HTTPException(500, f"Activation rolled back cleanly: {e}")

    rag.sync_fts_index()
    svc = ms.get_service(sid)
    return {"ok": True, "service": svc, "policy_status": "active", "updated_existing": target_sid is not None, "message": "Your AI agent is active."}


@router.get("/freelancer/summary")
def freelancer_dashboard_summary(request: Request):
    """Authoritative server-side returning-freelancer summary backed strictly by real database rows."""
    _ensure_policy_table()
    ms.init_schema()
    user = _need_user(request)
    if _role_of(user["id"]) != "freelancer":
        raise HTTPException(403, "Only freelancer accounts can view the freelancer agent dashboard.")

    my_services = ms.list_services(freelancer_id=user["id"])
    with store._lock:
        db = store._db()
        saved_map = {
            r["service_id"]: dict(r)
            for r in db.execute("SELECT * FROM trunego_saved_policies WHERE owner_id=?", (user["id"],)).fetchall()
        }
        active_map = {
            r["service"]: dict(r)
            for r in db.execute("SELECT service, unit, body FROM tn_policies WHERE owner=?", (user["id"],)).fetchall()
        }
        v2_rows = db.execute(
            "SELECT * FROM trunego_sessions WHERE freelancer_id=? ORDER BY updated DESC LIMIT 50",
            (user["id"],),
        ).fetchall()

    enriched_services = []
    any_active = False
    any_suspended = False
    for s in my_services:
        saved = saved_map.get(s["id"])
        active_row = active_map.get(s["id"])
        pol = json.loads(saved["policy_json"]) if saved else (json.loads(active_row["body"]) if active_row else None)
        status = (
            "active" if active_row else
            (saved["status"] if saved else "disabled")
        )
        if status == "active":
            any_active = True
        elif status == "suspended":
            any_suspended = True
        enriched_services.append({
            **s,
            "policy_status": status,
            "enabled": bool(active_row),
            "policy": pol,
        })

    negotiations = []
    active_neg_count = 0
    pending_hil_count = 0
    proposed_count = 0
    for r in v2_rows:
        d = dict(r)
        st = json.loads(d["state_json"])
        prop = st.get("proposal")
        if d["status"] in ("CREATED", "VALIDATING", "NEGOTIATING", "RESUMING"):
            active_neg_count += 1
        elif d["status"] == "WAITING_FOR_FREELANCER":
            pending_hil_count += 1
        elif d["status"] in ("PROPOSAL_READY", "APPROVED", "AGREEMENT_GENERATED", "SIGNED", "PAYMENT_PENDING"):
            proposed_count += 1
        negotiations.append({
            "neg_id": d["neg_id"],
            "service_id": d["service_id"],
            "project_id": d.get("project_id"),
            "service_title": st.get("service_title"),
            "client_name": st.get("client_name"),
            "freelancer_name": st.get("freelancer_name"),
            "your_role": "freelancer",
            "mode": d["mode"],
            "status": d["status"],
            "paused": bool(d["paused"]),
            "round": d["round"],
            "max_rounds": d["max_rounds"],
            "provider_used": d["provider_used"],
            "proposed_price": prop["price"] if prop else None,
            "updated": d["updated"],
        })

    all_projects = [p for p in ms.list_projects_for_user(user["id"]) if p["freelancer_id"] == user["id"]]
    confirmed_count = sum(1 for p in all_projects if p["status"] == "project_confirmed")
    if not proposed_count:
        proposed_count = sum(1 for p in all_projects if p["status"] in ("deal_approved", "agreement_generated", "agreement_signed", "payment_pending"))

    agent_status = "active" if any_active else ("suspended" if any_suspended else ("disabled" if enriched_services else "none"))
    return {
        "agent_status": agent_status,
        "counts": {
            "published_services": len(enriched_services),
            "active_negotiations": active_neg_count,
            "pending_approvals": pending_hil_count,
            "proposed_agreements": proposed_count,
            "confirmed_projects": confirmed_count,
        },
        "services": enriched_services,
        "negotiations": negotiations,
        "projects": all_projects,
    }


class MatchPreviewIn(BaseModel):
    text: str = Field(default="", max_length=1500)
    max_budget: Optional[int] = Field(default=None, ge=500, le=10_000_000)
    max_days: Optional[int] = Field(default=None, ge=1, le=365)
    work_summary: Optional[str] = Field(default=None, max_length=200)


_PREVIEW_STOPWORDS = {
    "need", "want", "looking", "with", "within", "under", "below", "above", "around",
    "budget", "delivered", "delivery", "days", "day", "pages", "page", "project",
    "work", "please", "help", "find", "make", "build", "create", "compulsory",
    "mandatory", "required", "minimum", "maximum", "acceptable", "flexible", "that", "this",
}

_CATEGORY_KEYWORDS = {
    "web-dev": ("website", "web", "e-commerce", "ecommerce", "react", "fastapi", "saas", "landing", "shopify", "wordpress", "frontend", "backend", "portal", "html"),
    "ui-ux": ("ui/ux", "ui", "ux", "figma", "wireframe", "prototype", "interface"),
    "app-dev": ("mobile", "android", "ios", "flutter", "react native", "app"),
    "graphic-design": ("logo", "brand", "graphic", "poster", "banner", "illustration", "vector"),
    "video-editing": ("video", "reel", "youtube", "motion", "editing", "captions", "thumbnail"),
    "digital-marketing": ("seo", "marketing", "ads", "campaign", "social media", "copywriting"),
}


@router.post("/match-preview")
def preview_freelancer_matches(body: MatchPreviewIn, request: Request):
    """Lightweight, read-only background extraction + catalog discovery. Never creates sessions or leaks private floors."""
    _ensure_policy_table()
    user = store.user_for(request.cookies.get("tn_session"))
    if user and _role_of(user["id"]) == "freelancer":
        raise HTTPException(403, "Freelancer accounts cannot preview client matches.")

    raw = (body.text or "").strip()
    if len(raw) < 3 and body.max_budget is None:
        return {
            "ready": False,
            "missing_fields": ["description", "budget"],
            "extracted": None,
            "matches_count": 0,
            "candidates": [],
        }

    norm = nl_parser.normalize_spoken_numbers(raw)
    extracted: dict = {}
    budget: Optional[int] = body.max_budget
    missing: list[str] = []

    if raw:
        try:
            extracted = nl_parser.extract_client_brief(raw, use_llm=False)
            if budget is None:
                budget = int(extracted["max_budget"])
        except ValueError:
            missing.append("budget")
    elif budget is None:
        missing.append("budget")

    # Parse deadline & explicit category even when budget is missing
    day_matches = [int(d) for d in __import__("re").findall(r"\b(\d+)\s*(?:days?|d)\b", norm)]
    explicit_days = body.max_days or (day_matches[0] if day_matches else None)
    max_days = int(explicit_days or extracted.get("max_days") or 14)

    lower_raw = raw.lower()
    explicit_cats = {
        cat for cat, kws in _CATEGORY_KEYWORDS.items()
        if any(kw in lower_raw for kw in kws)
    }
    detected_cat = next(iter(explicit_cats), nl_parser._detect_category(raw))

    tokens = {
        w.strip(".,!?;:\"'()[]{}")
        for w in lower_raw.split()
    }
    tokens = {t for t in tokens if len(t) > 3 and t not in _PREVIEW_STOPWORDS}

    all_svcs = [
        s for s in ms.list_services()
        if not user or s["freelancer_id"] != user["id"]
    ]
    with store._lock:
        active_pols = {
            r["service"]
            for r in store._db().execute("SELECT service FROM tn_policies").fetchall()
        }

    matched = []
    for s in all_svcs:
        # Respect hard delivery deadline when user specified one; NEVER exclude higher-priced listings!
        if explicit_days is not None and int(s["delivery_days"]) > int(explicit_days):
            continue
        blob = f"{s['title']} {s['category']} {s['category_label']} {s['description']}".lower()
        token_hits = sum(1 for t in tokens if t in blob)
        cat_match = s["category"] in explicit_cats if explicit_cats else False
        if explicit_cats:
            if not cat_match and token_hits == 0:
                continue
        else:
            if token_hits == 0:
                continue
        matched.append((cat_match, token_hits, s["id"] in active_pols, s["id"], s))

    matched.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
    candidates = [
        {
            "service_id": s["id"],
            "title": s["title"],
            "category": s["category"],
            "category_label": s["category_label"],
            "listed_price": int(round(s["base_price"])),
            "delivery_days": int(s["delivery_days"]),
            "freelancer_name": s["freelancer_name"],
            "ai_negotiation_enabled": s["id"] in active_pols,
        }
        for _, _, _, _, s in matched[:6]
    ]

    work_summary = (
        body.work_summary
        or extracted.get("work_summary")
        or (raw[:160] if raw else "Custom freelance project")
    )
    return {
        "ready": len(missing) == 0,
        "missing_fields": missing,
        "extracted": {
            "work_summary": work_summary,
            "category": detected_cat,
            "max_budget": budget,
            "max_days": max_days if explicit_days or extracted else None,
            "target_units": extracted.get("target_units", 10),
            "min_units": extracted.get("min_units", 7),
            "mandatory_deliverables": extracted.get("mandatory_deliverables", []),
            "flexible_summary": extracted.get("flexible_summary", ""),
        },
        "matches_count": len(matched),
        "candidates": candidates,
    }


class AutoNegotiateIn(BaseModel):
    instruction: str = Field(default="", max_length=1500)
    service_id: Optional[int] = None
    work_summary: Optional[str] = Field(default=None, max_length=200)
    max_budget: Optional[int] = Field(default=None, ge=500, le=10_000_000)
    max_days: Optional[int] = Field(default=None, ge=1, le=365)
    target_units: Optional[int] = Field(default=None, ge=1, le=200)
    min_units: Optional[int] = Field(default=None, ge=1, le=200)
    revisions: Optional[int] = Field(default=None, ge=0, le=30)
    support_days: Optional[int] = Field(default=None, ge=0, le=365)
    mandatory_deliverables: Optional[list[str]] = None
    optional_deliverables: Optional[list[str]] = None
    payment_terms: Optional[str] = Field(default=None, max_length=120)
    compromise_notes: Optional[str] = Field(default=None, max_length=240)
    priority: Optional[Literal["scope", "price", "speed", "balanced"]] = None
    requirement_priorities: Optional[dict[str, Literal["must", "important", "flexible"]]] = None
    provider: Literal["auto", "mock", "gemini"] = "auto"
    sync: bool = False


@router.post("/negotiate-auto")
def client_negotiate_auto(body: AutoNegotiateIn, request: Request):
    """Single-click Step 1->Step 2 orchestrator: extract, retrieve eligible policies, pick 1:1 or 1:N, initiate."""
    _ensure_policy_table()
    user = _need_user(request)
    if _role_of(user["id"]) != "client":
        raise HTTPException(403, "Only client accounts can initiate negotiations.")

    instr = (body.instruction or "").strip()
    extracted: dict = {}
    if instr:
        try:
            extracted = nl_parser.extract_client_brief(
                instr, use_llm=(body.provider != "mock" and bool(config.GEMINI_API_KEY) and config.LLM_PROVIDER != "mock")
            )
        except ValueError as e:
            if body.max_budget is None:
                raise HTTPException(422, str(e))
            extracted = {"work_summary": instr[:160], "max_budget": body.max_budget, "max_days": body.max_days or 14}
    elif body.max_budget is None or not (body.work_summary or "").strip():
        raise HTTPException(422, "Enter your project requirements and maximum budget (INR).")

    target_u = int(body.target_units if body.target_units is not None else extracted.get("target_units", 10))
    min_u = int(body.min_units if body.min_units is not None else extracted.get("min_units", 7))
    if body.target_units is not None and body.min_units is not None and min_u > target_u:
        raise HTTPException(422, "Minimum acceptable scope cannot exceed target scope.")
    if min_u > target_u:
        min_u = target_u

    req_prios = body.requirement_priorities or {}
    revs = int(body.revisions if body.revisions is not None else extracted.get("revisions", 2))
    sup = int(body.support_days if body.support_days is not None else extracted.get("support_days", 7))
    m_deliv = (
        body.mandatory_deliverables
        if body.mandatory_deliverables is not None
        else extracted.get("mandatory_deliverables", [])
    )
    opt_deliv = [str(x).strip() for x in (body.optional_deliverables or []) if str(x).strip()]

    brief = {
        "work_summary": (body.work_summary or extracted.get("work_summary") or instr or "Custom freelance project")[:200],
        "max_budget": int(body.max_budget or extracted["max_budget"]),
        "max_days": int(body.max_days or extracted.get("max_days", 14)),
        "target_units": target_u,
        "min_units": min_u,
        "revisions": revs,
        "support_days": sup,
        "priority": body.priority or extracted.get("priority", "scope"),
        "mandatory_deliverables": m_deliv,
        "optional_deliverables": opt_deliv,
        "payment_terms": (body.payment_terms or "50% upfront, 50% on delivery").strip(),
        "requirement_priorities": req_prios,
        "compromise_notes": (body.compromise_notes or "").strip(),
        "persona": "balanced",
    }

    prov = resolve_provider(config.LLM_PROVIDER if body.provider == "auto" else body.provider)

    # Explicit freelancer listing selected -> 1-to-1 negotiation
    if body.service_id is not None:
        svc = ms.get_service(body.service_id)
        if not svc or not svc["active"]:
            raise HTTPException(404, "Selected service was not found.")
        if svc["freelancer_id"] == user["id"]:
            raise HTTPException(409, "You cannot negotiate on your own service.")
        sess = eng.create_negotiation(body.service_id, user["id"], brief, provider=prov, mode="one_to_one")
        nid = sess["neg_id"]
        if body.sync:
            res = eng.step_negotiation(nid, pace_s=0.0)
            if res["status"] in ("PROPOSAL_READY", "NO_DEAL"):
                _persist_v2_artifacts(nid)
        else:
            eng.start_background(nid, pace_s=config.TURN_PACE_SECONDS)
        view = eng.public_view(nid, user["id"])
        view["why_trunego"] = build_why_trunego(brief, view.get("proposal"), body.service_id)
        return {
            "mode": "one_to_one",
            "extracted": brief,
            "suitable_count": 1,
            "recommended_neg_id": nid,
            "view": view,
            "alternatives": [],
        }

    # General requirement -> retrieve relevant eligible services with active AI policies (NEVER exclude listed > budget!)
    all_svcs = [s for s in ms.list_services() if s["freelancer_id"] != user["id"]]
    with store._lock:
        active_pols = {r["service"] for r in store._db().execute("SELECT service FROM tn_policies").fetchall()}
    eligible = [s for s in all_svcs if s["id"] in active_pols]
    if not eligible:
        # Also allow showcase/all active listings to demonstrate TruNego flexibility cleanly if no policy activated yet
        eligible = all_svcs
    if not eligible:
        raise HTTPException(404, "No eligible freelancer services are currently available.")

    tokens = set(nl_parser._detect_category(instr).split("-")) | set(w for w in instr.lower().split() if len(w) > 3)
    scored = []
    for s in eligible:
        blob = f"{s['title']} {s['category']} {s['category_label']} {s['description']}".lower()
        hits = sum(1 for t in tokens if t in blob)
        scored.append((hits, s["id"] in active_pols, s["id"], s))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    # Keep top relevant candidates (up to 4) without filtering out listed_price > max_budget
    chosen_ids = [x[3]["id"] for x in scored[:4]]

    if len(chosen_ids) == 1:
        sess = eng.create_negotiation(chosen_ids[0], user["id"], brief, provider=prov, mode="one_to_one")
        nid = sess["neg_id"]
        if body.sync:
            res = eng.step_negotiation(nid, pace_s=0.0)
            if res["status"] in ("PROPOSAL_READY", "NO_DEAL"):
                _persist_v2_artifacts(nid)
        else:
            eng.start_background(nid, pace_s=config.TURN_PACE_SECONDS)
        view = eng.public_view(nid, user["id"])
        view["why_trunego"] = build_why_trunego(brief, view.get("proposal"), chosen_ids[0])
        return {
            "mode": "one_to_one",
            "extracted": brief,
            "suitable_count": 1,
            "recommended_neg_id": nid,
            "view": view,
            "alternatives": [],
        }

    # If none had tn_policies yet, ensure run_one_to_many can still run chosen_ids cleanly by invoking eng.run_one_to_many when active_pols exist, else bilateral sessions
    if active_pols & set(chosen_ids):
        o2m = eng.run_one_to_many(user["id"], brief, provider=prov, service_ids=[sid for sid in chosen_ids if sid in active_pols])
        comparison = o2m["comparison"]
        target_nid = o2m["recommended_neg_id"] or comparison[0]["neg_id"]
    else:
        comparison = []
        target_nid = None
        for sid in chosen_ids:
            sess = eng.create_negotiation(sid, user["id"], brief, provider=prov, mode="one_to_many")
            res = eng.step_negotiation(sess["neg_id"], pace_s=0.0)
            st = json.loads(res["state_json"])
            pol = json.loads(res["freelancer_policy_json"])
            prop = st.get("proposal")
            comparison.append({
                "neg_id": res["neg_id"],
                "service_id": res["service_id"],
                "freelancer_name": st["freelancer_name"],
                "service_title": st["service_title"],
                "initial_quote": pol["quote"],
                "negotiated_price": prop["price"] if prop else None,
                "delivery_days": prop["days"] if prop else None,
                "scope_units": prop["units"] if prop else None,
                "revisions": prop["revisions"] if prop else None,
                "support_days": prop["support"] if prop else None,
                "requirement_satisfied": bool(prop),
                "status": res["status"],
                "score": 50.0 if prop else -1.0,
            })
            if prop and not target_nid:
                target_nid = res["neg_id"]
        target_nid = target_nid or comparison[0]["neg_id"]

    for c in comparison:
        _persist_v2_artifacts(c["neg_id"])

    view = eng.public_view(target_nid, user["id"])
    rec = next((c for c in comparison if c["neg_id"] == target_nid), None)
    view["why_trunego"] = build_why_trunego(
        brief,
        view.get("proposal"),
        rec["service_id"] if rec else None,
    )
    return {
        "mode": "one_to_many",
        "extracted": brief,
        "suitable_count": len(comparison),
        "recommended_neg_id": target_nid,
        "view": view,
        "alternatives": comparison,
    }
