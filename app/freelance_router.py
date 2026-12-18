"""Native FastAPI router integrating freelance/engine.py policies, evidence packets, and inbox into TruWork."""
import hashlib
import json
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from freelance.engine import Market, Policy, run
from . import config, marketplace, marketplace_store as ms, rag, store
from .llm import get_llm

router = APIRouter(tags=["TruNego Freelance Policy"])
FREELANCE_DIR = Path(__file__).resolve().parent.parent / "freelance"


def _sql(stmt: str, params: tuple = ()) -> list[dict]:
    with store._lock:
        db = store._db()
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS tn_policies("
                "service INTEGER PRIMARY KEY, owner INTEGER, version REAL, unit TEXT, body TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS tn_offers("
                "id TEXT PRIMARY KEY, client INTEGER, seller INTEGER, data TEXT, "
                "client_ok INTEGER DEFAULT 0, seller_ok INTEGER DEFAULT 0, "
                "client_created REAL, seller_created REAL, project_id INTEGER)"
            )
            try:
                db.execute("ALTER TABLE tn_offers ADD COLUMN project_id INTEGER")
            except Exception:
                pass
            return [dict(x) for x in db.execute(stmt, params).fetchall()]


def _session(request: Request):
    return store.user_for(request.cookies.get("tn_session"))


def _check(cond, detail: str, code: int = 403):
    if not cond:
        raise HTTPException(code, detail)


def _public_svc(s: dict) -> dict:
    return {
        "id": s["id"],
        "title": s["title"],
        "name": s["freelancer_name"],
        "quote": s["base_price"],
        "days": s["delivery_days"],
        "revisions": s["revisions"],
        "support": s["support_days"],
    }


def _own_service(request: Request, sid: int) -> dict:
    u = _session(request)
    _check(u and ms.get_profile(u["id"])["role"] == "freelancer", "Sign in as the freelancer.")
    s = ms.get_service(sid)
    _check(s and s["active"] and s["freelancer_id"] == u["id"], "Only the listing owner can change this.")
    return s


class Delegation(BaseModel):
    unit: str = Field(min_length=1, max_length=24, pattern=r"^[a-zA-Z][a-zA-Z -]*$")
    policy: Policy


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=240)


@router.get("/freelance", include_in_schema=False)
def freelance_page():
    return FileResponse(FREELANCE_DIR / "index.html", headers={"Cache-Control": "no-store"})


@router.get("/api/freelance/catalog")
def freelance_catalog(request: Request):
    u = _session(request)
    policies = {p["service"]: p for p in _sql("SELECT * FROM tn_policies")}
    rows = []
    for s in ms.list_services():
        p = policies.get(s["id"])
        active = bool(p and p["owner"] == s["freelancer_id"] and p["version"] == s["updated"])
        rows.append({
            **_public_svc(s),
            "mine": bool(u and s["freelancer_id"] == u["id"]),
            "enabled": active,
            "unit": p["unit"] if active else "",
            "units": json.loads(p["body"])["units"] if active else None,
        })
    return {
        "integrated": True,
        "gemini": bool(config.GEMINI_API_KEY),
        "role": ms.get_profile(u["id"])["role"] if u else "guest",
        "listings": rows,
    }


@router.put("/api/freelance/policy/{sid}")
def authorise_policy(request: Request, sid: int, data: Delegation):
    s = _own_service(request, sid)
    policy = data.policy
    _check(
        all(_public_svc(s)[k] == getattr(policy, k) for k in ("quote", "days", "revisions", "support")),
        "Use the service's published fee, days, revisions, and support.",
        422,
    )
    _sql(
        "INSERT OR REPLACE INTO tn_policies VALUES(?,?,?,?,?)",
        (sid, s["freelancer_id"], s["updated"], data.unit, policy.model_dump_json()),
    )
    return {"enabled": True}


@router.delete("/api/freelance/policy/{sid}")
def revoke_policy(request: Request, sid: int):
    s = _own_service(request, sid)
    _sql("DELETE FROM tn_policies WHERE service=? AND owner=?", (sid, s["freelancer_id"]))
    return {"enabled": False}


@router.post("/api/freelance/ask")
def freelance_ask(body: AskIn):
    return rag.answer_marketplace_question(body.question)


@router.post("/api/freelance/run")
def freelance_execute(data: Market, request: Request):
    u = _session(request)
    start = time.perf_counter()
    p = None
    s = None
    if data.service:
        _check(u and ms.get_profile(u["id"])["role"] == "client", "Sign in as a client in TruWork.")
        s = ms.get_service(data.service)
        _check(s and s["active"] and s["freelancer_id"] != u["id"], "Select another owner's active listing.")
        _check(not data.sellers and len(data.clients) == 1, "Use one client and the listing owner's policy.", 422)
        p = _sql("SELECT unit, body FROM tn_policies WHERE service=? AND owner=? AND version=?",
                 (s["id"], s["freelancer_id"], s["updated"]))
        _check(p, "The freelancer has not enabled automatic AI negotiation for this listing.")
        sellers = [Policy.model_validate_json(p[0]["body"])]
        data.project, data.unit = s["title"], p[0]["unit"]
        origin = _public_svc(s)
    else:
        _check(data.sellers, "Add a freelancer policy.", 422)
        sellers = data.sellers
        origin = "Editable simulation. All parties are fictional."

    model = None
    if data.provider == "gemini":
        _check(bool(config.GEMINI_API_KEY) and len(data.clients) == len(sellers) == 1,
               "Gemini requires a configured key and one pair.", 422)
        model = get_llm("gemini")

    report = run(data, sellers, model)
    report.update(
        id=secrets.token_hex(10),
        created=datetime.now(timezone.utc).isoformat(),
        origin=origin,
        elapsed_ms=round((time.perf_counter() - start) * 1000, 2),
        engine="TruNego freelance 1.0",
        service=data.service,
    )
    sha = hashlib.sha256(json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    packet = {"report": report, "sha256": sha}
    if data.service and report["matched"]:
        c_row = _sql("SELECT created FROM users WHERE id=?", (u["id"],))[0]["created"]
        s_row = _sql("SELECT created FROM users WHERE id=?", (s["freelancer_id"],))[0]["created"]
        _sql(
            "INSERT INTO tn_offers(id,client,seller,data,client_created,seller_created) VALUES(?,?,?,?,?,?)",
            (report["id"], u["id"], s["freelancer_id"], json.dumps(packet), c_row, s_row),
        )
    return packet


@router.get("/api/freelance/inbox")
def freelance_inbox(request: Request):
    u = _session(request)
    _check(u, "Sign in first.", 401)
    uid = u["id"]
    created = _sql("SELECT created FROM users WHERE id=?", (uid,))[0]["created"]
    rows = _sql(
        "SELECT * FROM tn_offers WHERE (client=? AND client_created=?) OR (seller=? AND seller_created=?) ORDER BY rowid DESC LIMIT 50",
        (uid, created, uid, created),
    )
    return [
        {
            "packet": json.loads(r["data"]),
            "role": "client" if r["client"] == uid else "seller",
            "seller": bool(r["seller_ok"]),
            "client": bool(r["client_ok"]),
            "project_id": r.get("project_id"),
        }
        for r in rows
    ]


@router.post("/api/freelance/approve/{rid}")
def freelance_approve(rid: str, request: Request):
    u = _session(request)
    _check(u, "Sign in first.", 401)
    uid = u["id"]
    rows = _sql("SELECT * FROM tn_offers WHERE id=?", (rid,))
    _check(rows, "Proposal unavailable.", 404)
    row = rows[0]
    role = "client" if row["client"] == uid else ("seller" if row["seller"] == uid else "")
    _check(role, "This proposal belongs to another account.")
    created = _sql("SELECT created FROM users WHERE id=?", (uid,))[0]["created"]
    _check(row[role + "_created"] == created, "This proposal belongs to another account.")

    _sql(f"UPDATE tn_offers SET {role}_ok=1 WHERE id=?", (rid,))
    row = _sql("SELECT * FROM tn_offers WHERE id=?", (rid,))[0]
    project_id = row.get("project_id")

    # Once both parties approve, create the TruWork project + Electronic Agreement v1
    if row["client_ok"] and row["seller_ok"] and not project_id:
        packet = json.loads(row["data"])
        rep = packet["report"]
        prop = next((p["proposal"] for p in rep["pairs"] if p.get("selected") and p.get("proposal")), None)
        sid = rep.get("service")
        svc = ms.get_service(sid) if sid else None
        if prop and svc:
            unit = rep.get("unit") or "units"
            agreed_terms = {
                "Scope": f"{prop['units']} {unit}",
                "Delivery deadline": f"{prop['days']} days",
                "Revisions": f"{prop['revisions']} revisions",
                "Support period": f"{prop['support']} days",
                "Payment terms": "100% upon mutual agreement signing (Sandbox Test Payment)",
            }
            proj = ms.create_project(
                service_id=svc["id"],
                client_id=row["client"],
                freelancer_id=row["seller"],
                title=svc["title"],
                description=svc["description"],
                room_code=f"FL-{rid[:6].upper()}",
                client_token="",
            )
            proj = ms.update_project(
                proj["id"],
                status="agreement_generated",
                negotiation_outcome="deal",
                agreed_price=float(prop["price"]),
                agreed_terms=agreed_terms,
                client_deal_approved=1,
                freelancer_deal_approved=1,
            )
            content = marketplace._build_agreement_content(proj, svc, version=1)
            ms.create_agreement(proj["id"], content["agreement_uid"], 1, content, marketplace._agreement_hash(content))
            project_id = proj["id"]
            _sql("UPDATE tn_offers SET project_id=? WHERE id=?", (project_id, rid))

    return {"ok": True, "project_id": project_id}
