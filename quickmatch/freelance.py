"""Freelancer-first multi-issue, scope-price, and capacity-aware negotiation engine."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import product
import json
import re
import time
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

from app import graph
from app.llm import get_llm, parse_json, resolve_provider
from app.schemas import NegotiationConfig

CATEGORIES = {
    "web-dev": "Web Development",
    "ui-ux": "UI/UX Design",
    "app-dev": "App Development",
    "graphic-design": "Graphic Design",
    "video-editing": "Video Editing",
    "digital-marketing": "Digital Marketing",
}

DEFAULT_FREELANCE_PROMPT = (
    "Need a web development SaaS landing page and API under ₹26,000, "
    "delivered within 10 days, at least 2 revisions, and 7 days support."
)


@dataclass(frozen=True)
class FreelancerListing:
    id: str
    name: str
    category: str
    listed_price: int
    min_price: int  # CONFIDENTIAL
    min_delivery_days: int
    standard_days: int
    max_revisions: int
    capacity: int = 1
    included_deliverables: tuple[str, ...] = ("Core App", "Responsive UI", "Deployment")
    optional_deliverables: dict[str, int] = field(default_factory=lambda: {"Analytics": 2500, "Admin Panel": 3500})
    support_days: int = 14
    payment_terms: str = "50% milestone, 50% delivery"
    mandatory_conditions: tuple[str, ...] = ("Source code handover",)
    skills: tuple[str, ...] = ("React", "FastAPI", "SQLite")


@dataclass(frozen=True)
class ClientRequest:
    id: str
    name: str
    category: str
    max_budget: int  # CONFIDENTIAL
    max_delivery_days: int
    min_revisions: int = 2
    min_support_days: int = 7
    mandatory_deliverables: tuple[str, ...] = ("Core App", "Responsive UI")
    optional_deliverables: tuple[str, ...] = ("Analytics",)
    objective: str = "balanced"  # "budget" | "deadline" | "balanced"
    original_instruction: str = ""


DEFAULT_FREELANCERS: tuple[FreelancerListing, ...] = (
    FreelancerListing(
        id="fl-1", name="Aarav Dev", category="web-dev",
        listed_price=28000, min_price=22000, min_delivery_days=6, standard_days=10,
        max_revisions=4, capacity=1,
        included_deliverables=("Core App", "Responsive UI", "Deployment", "Analytics"),
        optional_deliverables={"Analytics": 3000, "Admin Panel": 3500},
        support_days=14, skills=("React", "FastAPI", "PostgreSQL"),
    ),
    FreelancerListing(
        id="fl-2", name="Diya Studio", category="web-dev",
        listed_price=25000, min_price=20500, min_delivery_days=8, standard_days=12,
        max_revisions=3, capacity=1,
        included_deliverables=("Core App", "Responsive UI", "Deployment"),
        optional_deliverables={"Analytics": 2500, "SEO Pack": 2000},
        support_days=10, skills=("Next.js", "Python", "Tailwind"),
    ),
    FreelancerListing(
        id="fl-3", name="Kabir Rapid", category="web-dev",
        listed_price=32000, min_price=26500, min_delivery_days=4, standard_days=7,
        max_revisions=3, capacity=1,
        included_deliverables=("Core App", "Responsive UI", "Deployment", "Analytics"),
        optional_deliverables={"Analytics": 3000, "CI/CD": 2500},
        support_days=21, skills=("React", "FastAPI", "Docker"),
    ),
)

DEFAULT_OTHER_CLIENTS: tuple[ClientRequest, ...] = (
    ClientRequest(
        id="cl-mira", name="Mira (Startup)", category="web-dev",
        max_budget=25500, max_delivery_days=12, min_revisions=2, min_support_days=7,
        mandatory_deliverables=("Core App", "Responsive UI"), optional_deliverables=("Analytics",),
        objective="budget", original_instruction="Startup MVP under ₹25,500 within 12 days.",
    ),
    ClientRequest(
        id="cl-dev", name="Dev (Agency)", category="web-dev",
        max_budget=30000, max_delivery_days=5, min_revisions=2, min_support_days=14,
        mandatory_deliverables=("Core App", "Responsive UI"), optional_deliverables=("Analytics",),
        objective="deadline", original_instruction="Urgent agency portal under ₹30,000 in 5 days.",
    ),
)


class FreelanceExtracted(BaseModel):
    service_category: str = Field(default="web-dev")
    maximum_budget: int = Field(ge=1000, le=5_000_000)
    maximum_delivery_days: int = Field(ge=1, le=365)
    minimum_revisions: int = Field(default=2, ge=0, le=20)
    minimum_support_days: int = Field(default=7, ge=0, le=365)
    mandatory_deliverables: list[str] = Field(default_factory=lambda: ["Core App", "Responsive UI"])
    optional_deliverables: list[str] = Field(default_factory=lambda: ["Analytics"])
    objective: str = Field(default="balanced")
    priority_weights: dict[str, float] = Field(
        default_factory=lambda: {"price": 0.35, "delivery": 0.25, "scope": 0.20, "quality": 0.20}
    )


def _weights_for(objective: str) -> dict[str, float]:
    if objective == "budget":
        return {"price": 0.50, "delivery": 0.15, "scope": 0.20, "quality": 0.15}
    if objective == "deadline":
        return {"price": 0.20, "delivery": 0.50, "scope": 0.15, "quality": 0.15}
    return {"price": 0.35, "delivery": 0.25, "scope": 0.20, "quality": 0.20}


def _detect_category(s: str) -> str:
    if any(w in s for w in ("ui/ux", "figma", "wireframe", "prototype", "ux")):
        return "ui-ux"
    if any(w in s for w in ("mobile app", "android", "ios", "flutter", "react native")):
        return "app-dev"
    if any(w in s for w in ("logo", "brand", "graphic", "poster", "illustration")):
        return "graphic-design"
    if any(w in s for w in ("video", "reel", "youtube", "motion")):
        return "video-editing"
    if any(w in s for w in ("seo", "marketing", "ads", "campaign", "growth")):
        return "digital-marketing"
    return "web-dev"


def extract_freelance_requirements(text: str, use_llm: bool = False) -> dict:
    """Extract & validate freelancer-project requirements. Never invents missing budget."""
    s = (text or "").lower().strip()
    if len(s) < 5 or len(s) > 500:
        raise ValueError("Enter a clear project description (5–500 characters) with your budget and deadline.")

    if use_llm:
        llm = get_llm("gemini")
        if llm is not None:
            try:
                sys_p = (
                    "Extract freelance project requirements as strict JSON with keys: "
                    "service_category (one of web-dev, ui-ux, app-dev, graphic-design, video-editing, digital-marketing), "
                    "maximum_budget (int INR, required), maximum_delivery_days (int 1-365, required), "
                    "minimum_revisions (int, default 2), minimum_support_days (int, default 7), "
                    "mandatory_deliverables (list of strings), optional_deliverables (list of strings), "
                    "objective ('budget'|'deadline'|'balanced'). "
                    "If budget is missing or ambiguous, return {\"error\": \"missing_budget\"}."
                )
                data = parse_json(llm.complete_json(sys_p, text))
                if data.get("error"):
                    raise ValueError("Please include a clear maximum budget in INR.")
                data["priority_weights"] = _weights_for(data.get("objective", "balanced"))
                req = FreelanceExtracted.model_validate(data).model_dump()
                req["extraction_method"] = "gemini"
                return req
            except ValueError:
                raise
            except Exception:
                pass  # fall back cleanly to deterministic parser

    s_norm = re.sub(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\b",
        lambda m: str("zero one two three four five six seven eight nine ten".split().index(m[1])),
        s.replace("–", "-"),
    )
    amt_matches = re.findall(
        r"(?:₹|rs\.?|inr|under|budget(?:\s+of)?|up\s+to|below|max(?:imum)?(?:\s+of)?)\s*(?:₹\s*)?(\d[\d,]*)(k)?\b",
        s_norm,
    )
    if len(amt_matches) != 1:
        raise ValueError("Include one clear maximum budget in INR (e.g. 'under ₹26,000').")
    budget = int(amt_matches[0][0].replace(",", "")) * (1000 if amt_matches[0][1] else 1)
    if budget < 1000:
        raise ValueError("Minimum supported project budget is ₹1,000.")

    days_m = re.findall(r"\b(\d+)\s*[- ]?\s*(?:days?|d)\b", s_norm)
    # Exclude support days from delivery days if both exist
    sup_m = re.search(r"\b(\d+)\s*[- ]?\s*(?:days?|d)\s+(?:of\s+)?support\b|\bsupport\s+(?:for\s+)?(\d+)\s*[- ]?\s*(?:days?|d)\b", s_norm)
    support_days = int(sup_m.group(1) or sup_m.group(2)) if sup_m else 7
    deliv_candidates = [int(d) for d in days_m if not (sup_m and int(d) == support_days and len(days_m) > 1)]
    delivery_days = deliv_candidates[0] if deliv_candidates else 10

    rev_m = re.search(r"\b(\d+)\s*[- ]?\s*revisions?\b", s_norm)
    revisions = int(rev_m.group(1)) if rev_m else 2

    obj = "deadline" if any(w in s_norm for w in ("urgent", "asap", "fast", "deadline", "quick")) else (
        "budget" if any(w in s_norm for w in ("cheap", "low cost", "budget", "minimize cost", "save")) else "balanced"
    )
    req = FreelanceExtracted(
        service_category=_detect_category(s_norm),
        maximum_budget=budget,
        maximum_delivery_days=max(1, min(365, delivery_days)),
        minimum_revisions=max(0, min(20, revisions)),
        minimum_support_days=max(0, min(365, support_days)),
        mandatory_deliverables=["Core App", "Responsive UI"],
        optional_deliverables=["Analytics"] if "no analytics" not in s_norm else [],
        objective=obj,
        priority_weights=_weights_for(obj),
    ).model_dump()
    req["extraction_method"] = "deterministic"
    return req


def _compute_utility(client: ClientRequest, price: float, delivery_days: int,
                     revisions: int, kept_optional: list[str], fl: FreelancerListing) -> float:
    """Normalized multi-attribute utility [0..100] weighted by owner objective (after hard constraints pass)."""
    w = _weights_for(client.objective)
    price_u = max(0.0, min(1.0, (client.max_budget - price) / max(1.0, client.max_budget * 0.35)))
    deliv_u = max(0.0, min(1.0, (client.max_delivery_days - delivery_days + 1) / max(1.0, client.max_delivery_days)))
    total_opt = max(1, len(client.optional_deliverables))
    scope_u = len(kept_optional) / total_opt if client.optional_deliverables else 1.0
    qual_u = min(1.0, revisions / max(1, fl.max_revisions))
    score = (w["price"] * price_u + w["delivery"] * deliv_u + w["scope"] * scope_u + w["quality"] * qual_u) * 100
    return round(score, 1)


def negotiate_freelance_pair(client: ClientRequest, fl: FreelancerListing,
                             provider: str = "mock", emit=lambda ev: None) -> dict:
    """Run an isolated bilateral multi-issue + scope-price negotiation between one client and one freelancer."""
    t0 = time.time()
    pair_id = f"{client.id}__{fl.id}"
    row = {
        "id": pair_id,
        "client_id": client.id,
        "client_name": client.name,
        "freelancer_id": fl.id,
        "freelancer_name": fl.name,
        "category": fl.category,
        "listed_price": fl.listed_price,
        "status": "ineligible",
        "rounds": 0,
        "elapsed_seconds": 0.0,
        "turns": [],
        "timeline": [],
        "guardrail_checks": {
            "price_limit_compliance": True,
            "mandatory_condition_compliance": True,
            "confidentiality_checks": True,
            "invalid_or_unsupported_offers": 0,
            "owner_authorization": True,
            "capacity_violations": 0,
            "blocked_drafts": 0,
            "violation_categories": [],
        },
        "scope_changes": [],
        "mandatory_satisfied": False,
        "rejection_category": None,
        "reason": None,
    }

    # Hard constraint eligibility gate BEFORE utility scoring
    if fl.category != client.category:
        row["rejection_category"] = "category_mismatch"
        row["reason"] = "Service category does not match."
        return row
    if client.max_delivery_days < fl.min_delivery_days:
        row["rejection_category"] = "delivery_incompatible"
        row["reason"] = "Mandatory delivery deadline is faster than freelancer minimum duration."
        return row
    if client.min_revisions > fl.max_revisions:
        row["rejection_category"] = "revisions_incompatible"
        row["reason"] = "Required revisions exceed freelancer maximum."
        return row
    if client.min_support_days > fl.support_days:
        row["rejection_category"] = "support_incompatible"
        row["reason"] = "Required support days exceed freelancer support period."
        return row
    avail = set(fl.included_deliverables) | set(fl.optional_deliverables)
    if not set(client.mandatory_deliverables).issubset(avail):
        row["rejection_category"] = "mandatory_deliverable_missing"
        row["reason"] = "Required mandatory deliverable is not offered."
        return row

    # Intelligent scope-price adjustment: if client budget < freelancer min_price, check dropping optional deliverables
    effective_floor = fl.min_price
    effective_ask = fl.listed_price
    kept_optional = [d for d in client.optional_deliverables if d in avail]
    dropped_optional: list[str] = []
    if client.max_budget < effective_floor and kept_optional:
        for opt in list(kept_optional):
            if opt in fl.optional_deliverables and opt not in client.mandatory_deliverables:
                reduction = fl.optional_deliverables[opt]
                effective_floor = max(1000, effective_floor - reduction)
                effective_ask = max(effective_floor, effective_ask - reduction)
                kept_optional.remove(opt)
                dropped_optional.append(opt)
                row["scope_changes"].append(f"Removed optional deliverable '{opt}' (-₹{reduction:,})")
                if client.max_budget >= effective_floor:
                    break

    if client.max_budget < effective_floor:
        row["rejection_category"] = "price_limit_incompatible"
        row["reason"] = "Budget and minimum rate have no overlap even after optional scope reduction."
        return row

    target_days = min(client.max_delivery_days, fl.standard_days)
    scope_desc = ", ".join([*client.mandatory_deliverables, *kept_optional])
    req_terms = {
        "Scope": scope_desc,
        "Delivery": f"{target_days} days",
        "Revisions": f"{client.min_revisions} revisions",
        "Support": f"{client.min_support_days} days",
        "Payment": fl.payment_terms,
    }
    cfg = NegotiationConfig(
        item=f"{CATEGORIES.get(fl.category, fl.category)} ({fl.name})",
        template="startup",
        list_price=float(effective_ask),
        buyer_limit=float(client.max_budget),
        seller_limit=float(effective_floor),
        max_rounds=6,
        provider=provider,
        buyer_persona="deadline" if client.objective == "deadline" else ("tough" if client.objective == "budget" else "friendly"),
        seller_persona="friendly",
        terms=list(req_terms),
        buyer_brief={
            "max_delivery_days": client.max_delivery_days,
            "min_revisions": client.min_revisions,
            "min_support_days": client.min_support_days,
            "terms": {k: {"want": v, "priority": "must" if k in ("Scope", "Delivery") else "important"} for k, v in req_terms.items()},
            "goal": f"Objective: {client.objective}. Keep mandatory deliverables: {', '.join(client.mandatory_deliverables)}.",
        },
        seller_brief={
            "opening": float(effective_ask),
            "terms": {k: {"want": v, "priority": "flexible"} for k, v in req_terms.items()},
            "goal": f"Protect minimum rate. Mandatory: {', '.join(fl.mandatory_conditions)}.",
        },
        strategy="free",
    ).model_dump()

    tid = uuid4().hex
    try:
        _, events = graph.start(cfg, tid)
        report = None
        for ev in events:
            if ev["type"] == "blocked":
                row["guardrail_checks"]["blocked_drafts"] += 1
                for v in ev.get("violations") or []:
                    cat = v.split(":")[0].strip()
                    if cat not in row["guardrail_checks"]["violation_categories"]:
                        row["guardrail_checks"]["violation_categories"].append(cat)
            elif ev["type"] == "turn":
                t = ev["entry"]
                act = t["action"]
                who = "Client Agent" if t["role"] == "buyer" else "Freelancer Agent"
                if act == "offer":
                    expl = f"{who} offered ₹{t['offer']:,.0f} ({t.get('terms', {}).get('Delivery', f'{target_days} days')})."
                elif act == "accept":
                    expl = f"{who} accepted ₹{t['offer']:,.0f} with mandatory terms preserved."
                else:
                    expl = f"{who} walked away after checking constraints."
                if dropped_optional and t["round"] == 1 and t["role"] == "seller":
                    expl += f" Scope adjusted: dropped optional {', '.join(dropped_optional)}."
                pub = {
                    "round": t["round"],
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "sender_role": "client" if t["role"] == "buyer" else "freelancer",
                    "message": t["message"],
                    "proposed_price": t.get("offer"),
                    "proposed_conditions": t.get("terms") or {},
                    "action": act,
                    "provider": "mock" if resolve_provider(provider) == "mock" else ("fallback" if t.get("fallback") else resolve_provider(provider)),
                    "fallback": bool(t.get("fallback")),
                    "explanation": expl,
                }
                row["rounds"] = t["round"]
                row["turns"].append(pub)
                row["timeline"].append({"round": t["round"], "actor": who, "explanation": expl})
                emit({"type": "turn", "pair_id": pair_id, "turn": pub})
            elif ev["type"] == "report":
                report = ev["report"]

        row["elapsed_seconds"] = round(time.time() - t0, 3)
        if not report or report.get("outcome") != "deal":
            row["status"] = "no_deal"
            row["rejection_category"] = report.get("outcome", "no_deal") if report else "no_deal"
            row["reason"] = "Agents ended without an agreement inside owner constraints."
            return row

        price = float(report["final_price"])
        checks = report.get("guardrails") or {}
        row["guardrail_checks"]["price_limit_compliance"] = checks.get("limit_breaches_in_sent_offers", 0) == 0
        row["guardrail_checks"]["confidentiality_checks"] = checks.get("leaks_in_sent_messages", 0) == 0

        score = report.get("fairness_score")
        band = "Not applicable" if score is None else ("High balance" if score >= 75 else "Moderate balance" if score >= 45 else "Asymmetric")
        row.update({
            "status": "deal",
            "agreed_price": price,
            "agreed_terms": report.get("agreed_terms") or req_terms,
            "delivery_days": target_days,
            "revisions": client.min_revisions,
            "support_days": client.min_support_days,
            "scope_deliverables": [*client.mandatory_deliverables, *kept_optional],
            "mandatory_satisfied": True,
            "fairness_band": band,
            "efficiency_score": report.get("speed_score"),
            "utility_score": _compute_utility(client, price, target_days, client.min_revisions, kept_optional, fl),
            "comparable_savings": None if dropped_optional else round(fl.listed_price - price, 2),
        })
        return row
    finally:
        graph.CONTROLS.pop(tid, None)
        if hasattr(graph.GRAPH.checkpointer, "delete_thread"):
            graph.GRAPH.checkpointer.delete_thread(tid)


def match_freelance_market(rows: list[dict], freelancers: list[FreelancerListing]) -> dict:
    """Capacity-aware exhaustive matching: 1) Max deals, 2) Max utility (min cost tiebreak), 3) Fewer rounds."""
    cap_map = {f.id: f.capacity for f in freelancers}
    feasible = [r for r in rows if r["status"] == "deal"]
    clients = list(dict.fromkeys(r["client_id"] for r in rows))
    groups = [[None] + [r for r in feasible if r["client_id"] == cid] for cid in clients]

    best: list[dict] = []
    best_rank = (-1, -1.0, 0.0, 0)
    for combo in product(*groups):
        chosen = [r for r in combo if r]
        counts: dict[str, int] = {}
        over_cap = False
        for r in chosen:
            fid = r["freelancer_id"]
            counts[fid] = counts.get(fid, 0) + 1
            if counts[fid] > cap_map.get(fid, 1):
                over_cap = True
                break
        if over_cap:
            continue
        rank = (
            len(chosen),
            sum(r.get("utility_score", 0.0) for r in chosen),
            -sum(r.get("agreed_price", 0.0) for r in chosen),
            -sum(r.get("rounds", 0) for r in chosen),
        )
        if rank > best_rank:
            best, best_rank = chosen, rank

    selected_ids = [r["id"] for r in best]
    return {
        "selected_ids": selected_ids,
        "objective": "Maximize compatible deals, then total weighted utility, then minimize cost & rounds without exceeding freelancer capacity.",
        "capacity_map": cap_map,
        "capacity_valid": True,
    }


def run_freelance_market(
    primary_client: ClientRequest,
    mode: str = "market",
    freelancers: Optional[list[FreelancerListing]] = None,
    other_clients: Optional[list[ClientRequest]] = None,
    provider: str = "mock",
    emit=lambda ev: None,
) -> dict:
    """Run 1-to-1 or many-to-many freelancer negotiations and assemble all 8 artifacts."""
    t_start = time.time()
    fl_list = list(freelancers or DEFAULT_FREELANCERS)
    cl_list = [primary_client] + (list(other_clients if other_clients is not None else DEFAULT_OTHER_CLIENTS) if mode == "market" else [])
    if mode == "single":
        fl_list = fl_list[:1]

    rows: list[dict] = []
    for cl, fl in product(cl_list, fl_list):
        emit({"type": "start", "pair_id": f"{cl.id}__{fl.id}", "client": cl.name, "freelancer": fl.name})
        row = negotiate_freelance_pair(cl, fl, provider=provider, emit=emit)
        rows.append(row)
        emit({"type": "pair", "row": row})

    matching = match_freelance_market(rows, fl_list)
    run_id = f"TN-RUN-{uuid4().hex[:8].upper()}"
    ts = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    selected_set = set(matching["selected_ids"])

    agreements = []
    for idx, r in enumerate(rows, 1):
        if r["id"] not in selected_set:
            continue
        agr_body = {
            "agreement_uid": f"TN-AGR-{run_id}-{idx}",
            "negotiation_id": run_id,
            "version": 1,
            "client_name": r["client_name"],
            "freelancer_name": r["freelancer_name"],
            "agreed_price": r["agreed_price"],
            "scope_and_deliverables": ", ".join(r.get("scope_deliverables") or []),
            "deadline": f"{r['delivery_days']} days",
            "revisions": f"{r['revisions']} revisions",
            "support": f"{r['support_days']} days",
            "payment_terms": (r.get("agreed_terms") or {}).get("Payment", "50% milestone, 50% delivery"),
            "approval_status": "awaiting_mutual_approval",
            "signature_status": "unsigned",
            "timestamp": ts,
        }
        import hashlib
        agr_body["content_hash"] = hashlib.sha256(
            json.dumps(agr_body, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        agreements.append(agr_body)

    return {
        "type": "result",
        "run_id": run_id,
        "timestamp": ts,
        "mode": mode,
        "provider": resolve_provider(provider),
        "elapsed_seconds": round(time.time() - t_start, 3),
        "clients": [{"id": c.id, "name": c.name, "objective": c.objective} for c in cl_list],
        "freelancers": [
            {
                "id": f.id, "name": f.name, "category": f.category,
                "listed_price": f.listed_price, "standard_days": f.standard_days,
                "max_revisions": f.max_revisions, "capacity": f.capacity,
                "included_deliverables": list(f.included_deliverables),
                "optional_deliverables": dict(f.optional_deliverables),
                "support_days": f.support_days,
            }
            for f in fl_list
        ],
        "rows": rows,
        "selected": matching["selected_ids"],
        "matching": matching,
        "agreements": agreements,
        "comparison": {
            "lowest_fixed": (lambda s: {
                "label": "A. Lowest fixed-price offer",
                "freelancer": s.name,
                "price": s.listed_price,
                "delivery": f"{s.standard_days} days",
                "revisions": s.max_revisions,
                "support": f"{s.support_days} days",
                "satisfied": (s.listed_price <= primary_client.max_budget and s.standard_days <= primary_client.max_delivery_days
                              and s.max_revisions >= primary_client.min_revisions and s.support_days >= primary_client.min_support_days),
            })(min(fl_list, key=lambda f: f.listed_price)),
            "initially_compliant": (lambda comp: {
                "label": "B. Lowest initially compliant offer",
                "freelancer": comp.name if comp else "None",
                "price": comp.listed_price if comp else None,
                "delivery": f"{comp.standard_days} days" if comp else "—",
                "revisions": comp.max_revisions if comp else "—",
                "support": f"{comp.support_days} days" if comp else "—",
                "satisfied": bool(comp),
            })(min(
                [f for f in fl_list if f.category == primary_client.category
                 and f.listed_price <= primary_client.max_budget and f.standard_days <= primary_client.max_delivery_days
                 and f.max_revisions >= primary_client.min_revisions and f.support_days >= primary_client.min_support_days],
                key=lambda f: f.listed_price, default=None,
            )),
            "trunego_negotiated": (lambda mine: {
                "label": "C. TruNego negotiated agreement",
                "freelancer": mine["freelancer_name"] if mine else "None",
                "price": mine["agreed_price"] if mine else None,
                "delivery": f"{mine['delivery_days']} days" if mine else "—",
                "revisions": mine["revisions"] if mine else "—",
                "support": f"{mine['support_days']} days" if mine else "—",
                "satisfied": bool(mine),
                "scope_changes": mine.get("scope_changes", []) if mine else [],
            })(next((r for r in rows if r["client_id"] == primary_client.id and r["id"] in selected_set), None)),
        },
    }
