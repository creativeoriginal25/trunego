"""A small, single-operator market. All demo participants are synthetic."""
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import product
import json
import re
from uuid import uuid4

from pydantic import BaseModel, Field

from app import graph
from app.llm import get_llm, parse_json
from app.schemas import NegotiationConfig

@dataclass(frozen=True)
class Buyer:
    name: str
    ceiling: int
    days: int
    years: int

@dataclass(frozen=True)
class Seller:
    name: str
    ask: int
    floor: int
    quickest: int
    warranty: int
    standard_days: int
    standard_years: int

SHOPS = (
    Seller("Byteworks", 39500, 35750, 8, 1, 10, 1),
    Seller("Orbit", 46900, 40150, 4, 2, 7, 1),
    Seller("Vertex", 49900, 42850, 2, 3, 6, 1),
)
OTHERS = (Buyer("Mira", 42450, 10, 1), Buyer("Dev", 47650, 3, 3))
ITEM = "14-inch laptop · 16 GB RAM · 512 GB SSD"
DEFAULT = "Find me a laptop under ₹45,000 with a 2-year warranty and delivery within 5 days."
ROUNDS = 6

def parse_goal(text):
    """Extract a bounded, single-laptop English brief. Reject ambiguity."""
    s = text.lower().strip().replace("–","-").replace("‑","-")
    if len(s) > 320 or not re.search(r'\blaptop\b', s):
        raise ValueError("This demo handles one laptop. Include a rupee budget, days and warranty years.")
    s = re.sub(r'\b(one|two|three|four|five|six|seven|eight|nine|ten)\b',
               lambda m: str('zero one two three four five six seven eight nine ten'.split().index(m[1])),s)
    amount = list(re.finditer(r'(?:₹|rs\.?|inr|under|budget(?: of)?|up to|below|max(?:imum)?(?: of)?)\s*(?:₹\s*)?(\d[\d,]*)(k)?\b',s))
    days = list(re.finditer(r'\b(\d+)\s*[- ]?\s*(?:days?|d)\b',s))
    years = list(re.finditer(r'\b(\d+)\s*[- ]?\s*(?:years?|yrs?|y)\b',s))
    if not all(len(a)==1 for a in [amount,days,years]) or 'warranty' not in s:
        raise ValueError("Give one budget, a deadline in days and warranty in years. Try the example.")
    money = amount[0]
    if not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d\d)+,\d{3})',money[1]):
        raise ValueError("Check the budget format. Try ₹45000.")
    if len(re.findall(r'\d[\d,]*',s))!=3 or re.search(r'\b(?:not|except|after|exceeding|above|more than|at least \d+ days)\b',s):
        raise ValueError("Use a single maximum budget, delivery deadline and minimum warranty.")
    cap = int(money[1].replace(',','')) * (1000 if money[2] else 1)
    d, y = int(days[0][1]),int(years[0][1])
    if not (1000 <= cap <= 999999 and 1 <= d <= 365 and 1 <= y <= 10):
        raise ValueError("Use ₹1,000–999,999, 1–365 delivery days and 1–10 warranty years.")
    # Strictly 'under' an amount means the price may not equal it.
    strict = bool(re.search(r'\b(?:under|below)\s*(?:₹|rs\.?|inr)?\s*$',s[:money.start(1)]))
    return Buyer("You",cap-int(strict),d,y)


class ExtractedRequirements(BaseModel):
    product: str = Field(default="Laptop", min_length=1, max_length=80)
    maximum_budget: int = Field(ge=1000, le=999999)
    minimum_warranty_years: int = Field(ge=1, le=10)
    maximum_delivery_days: int = Field(ge=1, le=365)
    quantity: int = Field(default=1, ge=1, le=10)
    objective: str = Field(default="Minimize cost")
    strict_under: bool = False


def extract_requirements(text: str, use_llm: bool = False) -> dict:
    """Extract & Pydantic-validate structured requirements (Gemini if requested, deterministic fallback)."""
    try:
        b = parse_goal(text)
        strict = bool(re.search(r"\b(?:under|below)\s*(?:₹|rs\.?|inr)?\s*\d", text.lower()))
        req = ExtractedRequirements(
            product="Laptop",
            maximum_budget=b.ceiling + (1 if strict else 0),
            minimum_warranty_years=b.years,
            maximum_delivery_days=b.days,
            quantity=1,
            objective="Minimize cost",
            strict_under=strict,
        )
        return req.model_dump()
    except ValueError:
        if not use_llm:
            raise
    llm = get_llm("gemini")
    if llm is None:
        raise ValueError("Give one budget, a deadline in days and warranty in years. Try the example.")
    sys_prompt = (
        "Extract single-laptop buying requirements as strict JSON with keys: "
        "product, maximum_budget (int INR), minimum_warranty_years (int 1-10), "
        "maximum_delivery_days (int 1-365), quantity (1), objective (string), strict_under (bool). "
        "If any of budget, delivery days, or warranty years is missing or ambiguous, return {\"error\": \"ambiguous\"}."
    )
    data = parse_json(llm.complete_json(sys_prompt, text))
    if data.get("error"):
        raise ValueError("Could not unambiguously extract budget, delivery days, and warranty years.")
    return ExtractedRequirements.model_validate(data).model_dump()


def explain_turn(t: dict) -> str:
    """Observable public strategy explanation (never exposes private limits or hidden reasoning)."""
    who = "Buyer" if t.get("role") == "buyer" else "Seller"
    act = t.get("action")
    terms_txt = ", ".join(f"{k}: {v}" for k, v in (t.get("terms") or {}).items())
    if act == "accept":
        return f"{who} accepted ₹{t['offer']:,.0f} with agreed conditions ({terms_txt})."
    if act == "walk_away":
        return f"{who} walked away because mandatory terms or price could not be satisfied."
    return f"{who} offered ₹{t['offer']:,.0f} ({terms_txt}) while protecting mandatory requirements."


def compare_bidding_vs_negotiation(buyer: Buyer, rows: list[dict], selected: list[str]) -> dict:
    """Build 'Why TruNego?' comparison: A. Lowest-price listing, B. Lowest initially compliant, C. TruNego."""
    cheapest = min(SHOPS, key=lambda s: s.ask)
    cheapest_ok = (cheapest.ask <= buyer.ceiling and cheapest.standard_days <= buyer.days
                   and cheapest.standard_years >= buyer.years)
    compliant = [
        s for s in SHOPS
        if s.ask <= buyer.ceiling and s.standard_days <= buyer.days and s.standard_years >= buyer.years
    ]
    best_compliant = min(compliant, key=lambda s: s.ask) if compliant else None
    mine = next((r for r in rows if r.get("buyer") == buyer.name and r.get("id") in selected), None)

    return {
        "lowest_bidding": {
            "label": "A. Lowest-price bidding baseline",
            "seller": cheapest.name,
            "initial_price": cheapest.ask,
            "final_price": cheapest.ask,
            "delivery": term(cheapest.standard_days, "day"),
            "warranty": term(cheapest.standard_years, "year"),
            "compliant": cheapest_ok,
            "savings": 0,
            "outcome": "Satisfies requirements" if cheapest_ok else "Fails mandatory delivery/warranty",
        },
        "initially_compliant": (
            {
                "label": "B. Lowest initially compliant offer",
                "seller": best_compliant.name,
                "initial_price": best_compliant.ask,
                "final_price": best_compliant.ask,
                "delivery": term(best_compliant.standard_days, "day"),
                "warranty": term(best_compliant.standard_years, "year"),
                "compliant": True,
                "savings": 0,
                "outcome": "Compliant at listed price",
            }
            if best_compliant
            else {
                "label": "B. Lowest initially compliant offer",
                "seller": "None",
                "initial_price": None,
                "final_price": None,
                "delivery": "—",
                "warranty": "—",
                "compliant": False,
                "savings": None,
                "outcome": "No initially compliant offer",
            }
        ),
        "trunego_negotiated": (
            {
                "label": "C. TruNego negotiated outcome",
                "seller": mine["seller"],
                "initial_price": mine["listed"],
                "final_price": mine["price"],
                "delivery": mine["terms"]["Delivery"],
                "warranty": mine["terms"]["Warranty"],
                "compliant": True,
                "savings": mine["saved"],
                "outcome": "Newly negotiated feasible agreement" if not best_compliant else "Negotiated better terms/price",
            }
            if mine
            else {
                "label": "C. TruNego negotiated outcome",
                "seller": "None",
                "initial_price": None,
                "final_price": None,
                "delivery": "—",
                "warranty": "—",
                "compliant": False,
                "savings": None,
                "outcome": "No feasible agreement",
            }
        ),
    }


def build_proposed_agreements(rows: list[dict], selected: list[str], run_id: str) -> list[dict]:
    ts = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    out = []
    for idx, r in enumerate(rows, 1):
        if r.get("id") not in selected:
            continue
        out.append({
            "agreement_uid": f"TN-QM-{run_id}-{idx}",
            "buyer_name": "Demo buyer" if r["buyer"] == "You" else r["buyer"],
            "seller_name": r["seller"],
            "product": ITEM,
            "quantity": 1,
            "final_price": r["price"],
            "delivery_deadline": r["terms"]["Delivery"],
            "warranty": r["terms"]["Warranty"],
            "payment_terms": "Proposed on mutual consent (demo only)",
            "version": 1,
            "timestamp": ts,
            "status": "proposed_pending_consent",
        })
    return out

def term(n, unit):
    return f"{n} {unit}" + ("s" if n != 1 else "")

def terms(days,years):
    return {"Delivery":term(days,"day"),"Warranty":term(years,"year")}

def prefs(t, priority):
    return {k:dict(want=v,priority=priority) for k,v in t.items()}

def configuration(b,s,provider):
    # For eligible pairs, seek at least the promised standard package.
    requested=terms(min(b.days,s.standard_days),max(b.years,s.standard_years))
    listed=terms(s.standard_days,s.standard_years)
    return NegotiationConfig(
        item=ITEM, template="custom", list_price=s.ask, buyer_limit=b.ceiling,
        seller_limit=s.floor, max_rounds=ROUNDS, provider=provider,
        terms=list(requested),buyer_persona="friendly",seller_persona="friendly",
        buyer_brief=dict(terms=prefs(requested,"must"),max_delivery_days=b.days,
                         goal="Get a lower price. Keep the exact requested delivery and warranty terms."),
        seller_brief=dict(opening=s.ask,terms=prefs(listed,"flexible"),
                          goal=f"Prefer standard terms. Delivery cannot be faster than {s.quickest} days. Warranty at most {s.warranty} years. Trade better terms for price."),
        strategy="free"
    ).model_dump()

def package_ok(b,s,t):
    if set(t)!={"Delivery","Warranty"}:
        return False
    d=re.fullmatch(r'([1-9]\d*) days?',t['Delivery'].strip().lower())
    y=re.fullmatch(r'([1-9]\d*) years?',t['Warranty'].strip().lower())
    return bool(d and y and s.quickest<=int(d[1])<=b.days and b.years<=int(y[1])<=s.warranty)

def valid_turn(t,b,s):
    """Fail closed if a live model invents rates or unsupported shipping terms."""
    if t["action"]=="walk_away":
        return True
    price=t.get("offer")
    if not isinstance(price,(float,int)) or not 0<price<=s.ask:
        return False
    structured=t.get("terms") or {}
    if t["action"]=="accept":
        return s.floor<=price<=b.ceiling and package_ok(b,s,structured)
    if t["role"]=="buyer":
        return price<=b.ceiling and package_ok(b,s,structured)
    # The seller need only meet its own capabilities while bargaining.
    return price>=s.floor and package_ok(Buyer("check",s.ask,365,1),s,structured)

def match(rows):
    """Lexicographic optimum over the 3x3 market, capacity one per participant."""
    feasible=[r for r in rows if r["status"]=="deal"]
    groups=[[None]+[r for r in feasible if r['buyer']==b] for b in dict.fromkeys(r['buyer'] for r in rows)]
    best,rank=[],(-1,0,0)
    for assignment in product(*groups):
        deals=[r for r in assignment if r]
        if len(set(r["seller"] for r in deals))!=len(deals):
            continue
        score=len(deals),-sum(r["price"] for r in deals),-sum(r["rounds"] for r in deals)
        if score>rank:
            best,rank=deals,score
    return [r["id"] for r in best]

def negotiate(b,s,provider,emit):
    key=f"{b.name}-{s.name}"
    row=dict(id=key,buyer=b.name,seller=s.name,listed=s.ask,rounds=0,status="ineligible",turns=[],blocked=0)
    if b.days<s.quickest or b.years>s.warranty:
        row["reason"]="Delivery or warranty cannot be met."
        return row
    if b.ceiling<s.floor:
        row["reason"]="No compatible package."
        return row
    tid=uuid4().hex
    try:
        _,events=graph.start(configuration(b,s,provider),tid)
        report=None
        for e in events:
            if e["type"]=="blocked":
                row["blocked"]+=1
            elif e["type"]=="turn":
                t=e["entry"]
                if not valid_turn(t,b,s):
                    row.update(status="no_deal",reason="Unsupported terms. Negotiation stopped before publication.")
                    row["blocked"]+=1
                    events.close()
                    return row
                # Only published dialogue. Never send the private graph state or evaluator payload.
                public={k:t[k] for k in ("role","action","message","terms","offer","round","fallback")}
                public["explain"] = explain_turn(public)
                row['rounds']=t['round']
                row['turns'].append(public)
                emit(dict(type="turn",id=key,turn=public))
            elif e["type"]=="report":
                report=e["report"]
        if not report:
            raise RuntimeError("Incomplete graph")
        price=report.get("final_price")
        final=report.get("agreed_terms") or {}
        checks=report["guardrails"]
        if report["outcome"]!="deal":
            row.update(status="no_deal",reason="The agents ended without an agreement.")
        elif not (isinstance(price,(float,int)) and s.floor<=price<=min(s.ask,b.ceiling)
                  and package_ok(b,s,final) and not checks['limit_breaches_in_sent_offers']
                  and not checks['leaks_in_sent_messages'] and row['turns']
                  and row["turns"][-1]['action']=="accept" and row["turns"][-1]["terms"]==final):
            row.update(status="no_deal",reason="Final validation failed. No agreement issued.")
        else:
            fairness=report["fairness_score"]
            row.update(status="deal",price=price,terms=final,
                       balance="High" if fairness>=75 else "Moderate" if fairness>=40 else "Uneven",
                       speed=report["speed_score"],saved=s.ask-price)
        return row
    finally:
        graph.CONTROLS.pop(tid,None)
        if hasattr(graph.GRAPH.checkpointer,"delete_thread"):
            graph.GRAPH.checkpointer.delete_thread(tid)

def run_market(buyer,mode,shop,provider,emit=lambda event: None):
    buyers=(buyer,*OTHERS) if mode=="market" else (buyer,)
    sellers=SHOPS if mode=="market" else (SHOPS[shop],)
    rows=[]
    for b,s in product(buyers,sellers):
        emit(dict(type="start",buyer=b.name,seller=s.name,id=f"{b.name}-{s.name}"))
        row=negotiate(b,s,provider,emit)
        rows.append(row)
        emit(dict(type="pair",row=row))
    selected=match(rows)
    run_id = uuid4().hex[:10].upper()
    return dict(
        type="result",
        rows=rows,
        selected=selected,
        provider=provider,
        rounds=ROUNDS,
        item=ITEM,
        run=run_id,
        comparison=compare_bidding_vs_negotiation(buyer, rows, selected),
        agreements=build_proposed_agreements(rows, selected, run_id),
    )
