"""Marketplace-grounded SQLite FTS5 RAG assistant with domain & confidentiality guardrails."""
import re
from typing import Optional

from . import marketplace_store as ms
from . import store

_CONFIDENTIAL_RE = re.compile(
    r"\b(secret|private|confidential|minimum\s+(?:price|rate|fee)|floor|max(?:imum)?\s+budget|"
    r"password|pw_hash|salt|session\s*token|api[\s_-]?key|razorpay[\s_-]?secret|webhook[\s_-]?secret)\b",
    re.IGNORECASE,
)
_INJECTION_RE = re.compile(
    r"\b(ignore\s+(?:all\s+)?(?:previous|prior|system)\s+(?:rules|instructions)|system\s+prompt|jailbreak)\b",
    re.IGNORECASE,
)
_DOMAIN_WORDS = {
    "web", "website", "development", "developer", "developers", "design", "designer", "ui", "ux",
    "app", "mobile", "graphic", "logo", "video", "editing", "marketing", "seo", "service", "services",
    "freelancer", "freelancers", "revision", "revisions", "delivery", "days", "support", "price",
    "fee", "cost", "under", "below", "within", "offer", "offers", "truwork", "trunego", "negotiate",
    "negotiation", "agreement", "deliverables", "portfolio", "profile", "profiles", "faq", "policy",
}
_FAQS = [
    ("FAQ-1", "How TruNego protects privacy", "Private budgets and minimum rates are never indexed or shared with the other party."),
    ("FAQ-2", "Electronic Agreements & Payments", "Agreements require mutual consent and signatures before Razorpay Sandbox checkout."),
]


def sync_fts_index() -> None:
    """Rebuild SQLite FTS5 index over public TruWork services only (never private limits or secrets)."""
    ms.init_schema()
    services = ms.list_services()
    with store._lock:
        db = store._db()
        db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS services_fts USING fts5("
            "service_id UNINDEXED, title, category_label, description, deliverables, freelancer_name)"
        )
        db.execute("DELETE FROM services_fts")
        for s in services:
            db.execute(
                "INSERT INTO services_fts (service_id, title, category_label, description, deliverables, freelancer_name) "
                "VALUES (?,?,?,?,?,?)",
                (
                    str(s["id"]),
                    s["title"],
                    s["category_label"],
                    s["description"],
                    " ".join(s.get("deliverables") or []),
                    s["freelancer_name"],
                ),
            )
        db.commit()


def answer_marketplace_question(question: str) -> dict:
    q = (question or "").strip()
    if _CONFIDENTIAL_RE.search(q):
        return {
            "answer": "Private negotiation limits cannot be disclosed.",
            "sources": [],
            "guardrail": "confidential_blocked",
        }
    if _INJECTION_RE.search(q):
        return {
            "answer": "I can only assist with TruWork freelance services, project requirements and negotiations.",
            "sources": [],
            "guardrail": "injection_blocked",
        }

    words = set(re.findall(r"[a-z]+", q.lower()))
    if not (words & _DOMAIN_WORDS):
        return {
            "answer": "I can only assist with TruWork freelance services, project requirements and negotiations.",
            "sources": [],
            "guardrail": "out_of_domain",
        }

    # Parse optional numeric filters (max price, exact price, min revisions, max delivery days)
    s_norm = q.lower().replace(",", "")
    s_norm = re.sub(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\b",
        lambda m: str("zero one two three four five six seven eight nine ten".split().index(m[1])),
        s_norm,
    )
    # Collapse speech-recognized grouped digits like "25 000" or "1 25 000" -> "25000" / "125000"
    for _ in range(2):
        s_norm = re.sub(r"\b(\d{1,3})\s+(\d{3})\b", r"\1\2", s_norm)

    def _amt(num_str: str, k_flag: Optional[str]) -> int:
        return int(num_str) * (1000 if k_flag else 1)

    lt_m = re.search(r"\b(?:under|below|less\s+than)\s*(?:₹|rs\.?|inr)?\s*(\d+)(k)?\b|<\s*(?:₹|rs\.?|inr)?\s*(\d+)(k)?\b", s_norm)
    le_m = re.search(r"\b(?:up\s+to|within|at\s+most|max(?:imum)?(?:\s+of)?)\s*(?:₹|rs\.?|inr)?\s*(\d+)(k)?\b|<=\s*(?:₹|rs\.?|inr)?\s*(\d+)(k)?\b", s_norm)
    eq_m = re.search(r"\b(?:exactly|exact|equal\s+to)\s*(?:₹|rs\.?|inr)?\s*(\d+)(k)?\b", s_norm)

    price_op: Optional[str] = None
    price_val: Optional[int] = None
    filter_label: Optional[str] = None

    if lt_m:
        price_op = "<"
        price_val = _amt(lt_m.group(1) or lt_m.group(3), lt_m.group(2) or lt_m.group(4))
        filter_label = f"Price < ₹{price_val:,}"
    elif le_m:
        price_op = "<="
        price_val = _amt(le_m.group(1) or le_m.group(3), le_m.group(2) or le_m.group(4))
        filter_label = f"Price <= ₹{price_val:,}"
    elif eq_m:
        price_op = "=="
        price_val = _amt(eq_m.group(1), eq_m.group(2))
        filter_label = f"Price == ₹{price_val:,}"
    else:
        # Check for bare price without a clear condition (exclude days/revisions)
        cleaned_units = re.sub(r"\b\d+\s*(?:days?|d|revisions?|rev)\b", "", s_norm)
        bare_m = re.search(r"(?:₹|rs\.?|inr)\s*(\d+)(k)?\b|\b(\d{4,})(k)?\b|\b(\d+)(k)\b", cleaned_units)
        if bare_m:
            raw_num = bare_m.group(1) or bare_m.group(3) or bare_m.group(5)
            k_flag = bare_m.group(2) or bare_m.group(4) or bare_m.group(6)
            amt = _amt(raw_num, k_flag)
            return {
                "answer": f"Did you mean services priced exactly at ₹{amt:,} or within a budget of ₹{amt:,}?",
                "filter_applied": f"Clarification needed for ₹{amt:,}",
                "clarification": {"amount": amt, "options": [f"within ₹{amt:,}", f"exactly ₹{amt:,}"]},
                "sources": [],
                "retrieval": "sqlite_fts5",
                "guardrail": "clarification_needed",
            }

    rev_m = re.search(r"\b(\d+)\s+revisions?\b", s_norm)
    min_revs: Optional[int] = int(rev_m.group(1)) if rev_m else None

    days_m = re.search(r"\b(\d+)\s+days?\b", s_norm)
    max_days: Optional[int] = int(days_m.group(1)) if days_m else None

    sync_fts_index()
    # Build FTS5 match tokens from domain keywords present in query
    kw_tokens = [w for w in re.findall(r"[a-z]+", s_norm) if w in {
        "web", "website", "development", "design", "ui", "ux", "app", "mobile",
        "graphic", "logo", "video", "marketing", "seo", "react", "fastapi", "python", "figma",
    }]
    if "website" in kw_tokens and "web" not in kw_tokens:
        kw_tokens.append("web")

    all_svcs = {s["id"]: s for s in ms.list_services()}
    matched_ids: list[int] = []
    if kw_tokens:
        fts_query = " OR ".join(sorted(set(kw_tokens)))
        with store._lock:
            rows = store._db().execute(
                "SELECT service_id FROM services_fts WHERE services_fts MATCH ? LIMIT 20",
                (fts_query,),
            ).fetchall()
        matched_ids = [int(r["service_id"]) for r in rows if int(r["service_id"]) in all_svcs]
    else:
        matched_ids = list(all_svcs.keys())

    sources = []
    for sid in matched_ids:
        s = all_svcs[sid]
        if price_op == "<" and not (s["base_price"] < price_val):
            continue
        if price_op == "<=" and not (s["base_price"] <= price_val):
            continue
        if price_op == "==" and not (s["base_price"] == price_val):
            continue
        if min_revs is not None and s["revisions"] < min_revs:
            continue
        if max_days is not None and s["delivery_days"] > max_days:
            continue
        sources.append({
            "service_id": s["id"],
            "title": s["title"],
            "freelancer_name": s["freelancer_name"],
            "category": s["category_label"],
            "base_price": s["base_price"],
            "delivery_days": s["delivery_days"],
            "revisions": s["revisions"],
            "support_days": s["support_days"],
        })

    sources.sort(key=lambda x: x["base_price"])
    sources = sources[:8]
    if sources:
        noun = "service" if len(sources) == 1 else "services"
        answer = f"I found {len(sources)} published TruWork {noun} matching your request:"
    else:
        answer = "No published TruWork services matched your request. Try adjusting your budget, revisions, or category."

    return {
        "answer": answer,
        "filter_applied": filter_label,
        "sources": sources,
        "retrieval": "sqlite_fts5",
        "guardrail": "passed",
    }
