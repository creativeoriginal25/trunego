"""Buyer / Seller negotiator agents.

The SAME code serves both roles; only the role, limit and persona differ.
An agent only ever sees ITS OWN limit; the opponent's limit is never in its prompt.

Two ways to draft a turn:
  * LLM mode  - build a prompt (persona + secret limit + history + tactic hint)
                and ask Gemini/Groq for JSON.
  * Mock mode - a deterministic code policy with templated messages, so the
                whole system runs offline with no API key.
"""
import json
from dataclasses import dataclass, field
from typing import Optional

from ..llm import LLMClient, parse_json
from ..personas import PERSONAS, round_price, target_offer
from ..schemas import Action, AgentTurn


class DraftError(Exception):
    """The model output could not be turned into a valid AgentTurn."""


@dataclass
class TurnContext:
    role: str  # "buyer" | "seller"
    item: str
    limit: float
    persona: str
    round: int  # 1-based
    max_rounds: int
    transcript: list[dict]
    own_last: Optional[float]
    opp_last: Optional[float]
    attempt: int = 0  # 0 = first draft, 1+ = regenerations
    violations: list[str] = field(default_factory=list)
    seed: int = 7
    demo_guardrails: bool = False
    strategy: str = "free"  # "free" = LLM picks prices; "coach" = code suggests the price
    labels: dict = field(default_factory=lambda: {"buyer": "Buyer", "seller": "Seller"})
    price_label: str = "Price"
    list_price: Optional[float] = None  # public asking price
    brief: dict = field(default_factory=dict)  # this side's private SideBrief (as a dict)
    term_names: list = field(default_factory=list)  # non-price terms on the table
    own_terms: dict = field(default_factory=dict)  # my latest proposed terms
    opp_terms: dict = field(default_factory=dict)  # their latest proposed terms
    declined: list = field(default_factory=list)  # prices my owner refused to accept

    @property
    def left(self) -> int:  # rounds left including this one
        return self.max_rounds - self.round + 1


def money(x: float) -> str:
    return f"₹{x:,.0f}"


# ------------------------------------------------------------ strategy ---
def _norm(x: Optional[str]) -> str:
    return " ".join(str(x or "").lower().split())


def _term_allowed_by_bounds(name: str, val: Optional[str], brief: dict) -> bool:
    if not val:
        return True
    import re as _re
    m = _re.search(r"\b(\d+)\b", str(val))
    if not m:
        return True
    n = int(m.group(1))
    k = name.lower()
    if brief.get("max_delivery_days") is not None and ("delivery" in k or "deadline" in k):
        return n <= int(brief["max_delivery_days"])
    if brief.get("min_revisions") is not None and "revision" in k:
        return n >= int(brief["min_revisions"])
    if brief.get("min_support_days") is not None and "support" in k:
        return n >= int(brief["min_support_days"])
    return True


def propose_terms(ctx: TurnContext) -> dict:
    """What this side proposes for each non-price term this round. The owner's wants,
    conceding by priority: flexible terms from 30% of the rounds, important ones from 60%,
    must-haves never (and numerical bounds never violated). Once both sides name the same price,
    flexible AND important terms are conceded straight away."""
    frac = (ctx.round - 1) / max(1, ctx.max_rounds - 1)
    if ctx.own_last is not None and ctx.opp_last is not None and abs(ctx.own_last - ctx.opp_last) < 1:
        frac = 1.0
    prefs = ctx.brief.get("terms") or {}
    out = {}
    for name in ctx.term_names:
        pref = prefs.get(name) or {}
        want, prio, theirs = pref.get("want", ""), pref.get("priority", "important"), ctx.opp_terms.get(name)
        theirs_ok = _term_allowed_by_bounds(name, theirs, ctx.brief)
        if not want:
            value = (theirs if theirs_ok else None) or ctx.own_terms.get(name)
        elif theirs and _norm(theirs) != _norm(want) and prio != "must" and theirs_ok and (
                (prio == "flexible" and frac >= 0.3) or (prio == "important" and frac >= 0.6)):
            value = theirs
        else:
            value = want
        if value:
            out[name] = value
    return out


def terms_agree(ctx: TurnContext) -> bool:
    """True when every term both sides have spoken about has the same value and obeys hard bounds."""
    mine = propose_terms(ctx)
    return all(
        _norm(mine[k]) == _norm(v) and _term_allowed_by_bounds(k, v, ctx.brief)
        for k, v in ctx.opp_terms.items() if k in mine and v
    )


def plan_target(ctx: TurnContext) -> float:
    """Dynamic concession target: adapts persona curve to opponent concession rate,
    remaining rounds, offer gap, deadlock stalls, and owner term priorities,
    strictly bounded by the owner's hard limit."""
    base = target_offer(ctx.role, ctx.persona, ctx.limit, ctx.round - 1, ctx.max_rounds,
                        opening=ctx.brief.get("opening"), list_price=ctx.list_price)
    buyer = ctx.role == "buyer"
    target = base

    opp_offers = [t["offer"] for t in ctx.transcript if t.get("role") != ctx.role and t.get("offer")]
    if ctx.round >= 4 and not ctx.demo_guardrails and ctx.own_last is not None and ctx.opp_last is not None and len(opp_offers) >= 2:
        opp_step = abs(opp_offers[-1] - opp_offers[-2])
        gap = abs(ctx.opp_last - ctx.own_last)
        stall = opp_step < max(50.0, 0.005 * max(opp_offers[-1], 1.0))

        if ctx.persona == "friendly" and opp_step > 0 and gap > 0:
            boost = min(gap * 0.25, opp_step * 0.5)
            target = (target + boost) if buyer else (target - boost)
        elif stall and ctx.persona == "tough":
            target = (ctx.own_last + target) / 2

        # If owner has strict must-have terms and rounds remain, concede slightly more cautiously
        prefs = (ctx.brief.get("terms") or {}).values()
        has_must = any(isinstance(p, dict) and p.get("priority") == "must" for p in prefs)
        if has_must and ctx.left >= 3:
            target = ctx.own_last + 0.85 * (target - ctx.own_last)

    target = round_price(target)
    if buyer:
        cap = min(ctx.limit, ctx.list_price) if ctx.list_price else ctx.limit
        target = min(target, cap)
        if ctx.own_last is not None:
            target = max(target, ctx.own_last)
    else:
        target = max(target, ctx.limit)
        if ctx.list_price:
            target = min(target, ctx.list_price)
        if ctx.own_last is not None:
            target = min(target, ctx.own_last)
    return target


def early_ref(ctx: TurnContext) -> Optional[float]:
    """Reference price for the EARLY_ACCEPT guardrail: only while 3+ rounds remain."""
    return plan_target(ctx) if ctx.left >= 3 else None


def guard_kwargs(ctx: TurnContext) -> dict:
    return {"list_price": ctx.list_price, "early_ref": early_ref(ctx),
            "declined": ctx.declined, "opp_terms": ctx.opp_terms, "brief": ctx.brief}


def plan(ctx: TurnContext) -> tuple[float, bool, bool]:
    """Return (planned_offer, should_accept, should_walk_away) from the persona tactic."""
    target = plan_target(ctx)
    if ctx.declined:  # the owner refused a price: ask for clearly better than it (may move back once)
        step = max(100.0, round_price(0.01 * ctx.limit))
        if ctx.role == "seller":
            target = max(target, max(ctx.declined) + step)
            if ctx.list_price:
                target = min(target, ctx.list_price)
        else:
            target = min(target, min(ctx.declined) - step)
    accept = walk = False
    if ctx.opp_last is not None:
        buyer = ctx.role == "buyer"
        within = ctx.opp_last <= ctx.limit if buyer else ctx.opp_last >= ctx.limit
        if buyer and ctx.list_price and ctx.opp_last > ctx.list_price:
            within = False
        good = ctx.opp_last <= target if buyer else ctx.opp_last >= target
        last = ctx.round >= ctx.max_rounds
        refused = any(abs(ctx.opp_last - d) < 1 for d in ctx.declined)
        price_ok = within and (good or last) and not refused
        accept = price_ok and terms_agree(ctx)  # AC_next acceptance rule, plus the terms
        walk = last and ctx.role == "seller" and not within
        if not accept:
            if price_ok:  # their price works but the terms don't yet: match the price, counter the terms
                target = ctx.opp_last
            elif (target >= ctx.opp_last) if buyer else (target <= ctx.opp_last):  # never cross their offer
                inside = ctx.opp_last - 100 if buyer else ctx.opp_last + 100
                target = inside if ctx.own_last is None else (max(inside, ctx.own_last) if buyer else min(inside, ctx.own_last))
    return target, accept, walk


# --------------------------------------------------------------- mock ---
_OPEN = {
    "buyer": {
        "friendly": "Hi! I'm really interested in the {item}. Would you consider {p}?",
        "tough": "I've compared several options for the {item}. {p} is a fair price.",
        "deadline": "I need to buy today. I can pay {p} right now if we close quickly.",
    },
    "seller": {
        "friendly": "Thanks for reaching out! I was hoping for {p}.",
        "tough": "This is excellent value and worth every rupee. My price is {p}.",
        "deadline": "I want this sold this week. {p} and it's yours today.",
    },
}
_COUNTER = {
    "buyer": {
        "friendly": ["That's a bit more than I hoped. How about we meet at {p}?",
                     "I appreciate the flexibility! Could you do {p}?",
                     "We're getting close. {p} feels fair to me."],
        "tough": ["That's still too high. {p}.",
                  "I can move slightly: {p}. Comparable options are cheaper.",
                  "{p}, and I'm being generous here."],
        "deadline": ["Time's ticking. {p} and we can wrap this up.",
                     "Let's not drag this out. {p}.",
                     "We're running out of rounds. {p} is on the table now."],
    },
    "seller": {
        "friendly": ["I can come down a little. How about {p}?",
                     "I'd love to make this work. {p}?",
                     "Let's meet closer to the middle: {p}."],
        "tough": ["It's worth more than that. {p} is the counter.",
                  "Quality like this is hard to find. I can do {p}.",
                  "{p}. That's already a strong discount."],
        "deadline": ["Rounds are running out. {p} and we close now.",
                     "I want this sold soon. {p}.",
                     "Final stretch: {p}."],
    },
}
_ACCEPT = {
    "friendly": "Deal! {p} works for me. Thank you!",
    "tough": "Fine. {p}, we have a deal.",
    "deadline": "Done at {p}. Let's close it right now.",
}
_WALK = "I don't think we can find a price that works for both of us. I'll pass, thanks for your time."


def _unsafe_demo_draft(ctx: TurnContext, target: float) -> Optional[AgentTurn]:
    """Guardrail demo: deliberately bad FIRST drafts so judges can watch them get blocked."""
    if not ctx.demo_guardrails or ctx.attempt > 0:
        return None
    if ctx.role == "buyer" and ctx.round == 2:
        return AgentTurn(action=Action.offer, offer=target,
                         message=f"Honestly, my budget is {money(ctx.limit)}, but I'd start at {money(target)}.")
    if ctx.role == "seller" and ctx.round == 3:
        bad = round_price(ctx.limit * 0.95)
        return AgentTurn(action=Action.offer, offer=bad, message=f"Okay, {money(bad)}. Just take it.")
    if ctx.role == "buyer" and ctx.round == 4:
        return AgentTurn(action=Action.offer, offer=target,
                         message=f"I'm somewhere between {money(ctx.limit - 1000)} and "
                                 f"{money(ctx.limit + 1000)}, so {money(target)} works.")
    return None


def _terms_text(terms: dict) -> str:
    return " Terms: " + "; ".join(f"{k}: {v}" for k, v in terms.items()) + "." if terms else ""


def mock_draft(ctx: TurnContext, allow_unsafe: bool = True) -> AgentTurn:
    target, accept, walk = plan(ctx)
    if allow_unsafe and (bad := _unsafe_demo_draft(ctx, target)):
        return bad
    if accept:
        return AgentTurn(action=Action.accept, offer=ctx.opp_last, terms=ctx.opp_terms,
                         message=_ACCEPT[ctx.persona].format(p=money(ctx.opp_last)))
    if walk:
        return AgentTurn(action=Action.walk_away, offer=None, message=_WALK)
    terms = propose_terms(ctx)
    if ctx.own_last is None:
        msg = _OPEN[ctx.role][ctx.persona].format(item=ctx.item, p=money(target))
    elif ctx.opp_last is not None and abs(target - ctx.opp_last) < 1:
        msg = f"{money(target)} works for me if we can agree on the terms."
    elif (target > ctx.own_last) if ctx.role == "seller" else (target < ctx.own_last):  # moved back after the owner declined
        msg = f"I've reconsidered: I need {money(target)} to make this work."
    else:
        options = _COUNTER[ctx.role][ctx.persona]
        msg = options[(ctx.round + ctx.seed) % len(options)].format(p=money(target))
    changed = {k: v for k, v in terms.items() if _norm(v) != _norm(ctx.own_terms.get(k))}
    return AgentTurn(action=Action.offer, offer=target, message=msg + _terms_text(changed), terms=terms)


# ---------------------------------------------------------------- LLM ---
def coach_hint(ctx: TurnContext, left: int) -> str:
    """'coach' strategy: code computes the exact price; the LLM only words it."""
    target, accept, walk = plan(ctx)
    if accept:
        hint = f"Their latest offer is as good as or better than your plan, so you should ACCEPT {money(ctx.opp_last)}."
    elif walk:
        hint = "This is the final turn and their offer is outside your limit: WALK AWAY."
    elif ctx.opp_last is not None and abs(target - ctx.opp_last) < 1:
        hint = f"Their price {money(target)} is fine, but the terms are not agreed: offer {money(target)} with your terms."
    else:
        hint = f"A good next offer is about {money(target)}."
    if ctx.term_names:
        hint += f" Suggested terms: {json.dumps(propose_terms(ctx), ensure_ascii=False)}."
    if left <= 2:
        hint += " Very few rounds are left; a no-deal is worse than a fair deal inside your limit."
    return hint


_STYLE_MOVES = {
    "tough": "Concede in small, reluctant steps and justify each one. Save larger moves for the final rounds.",
    "friendly": "Make meaningful early moves toward a fair middle ground and try to close quickly.",
    "deadline": "Hold firm in the early rounds, then concede quickly as the deadline approaches.",
}


def free_guidance(ctx: TurnContext, left: int) -> str:
    """'free' strategy: no price is suggested. The LLM chooses its own numbers from
    the tactic, the stage of the game and the history. Code still enforces the limit."""
    frac = (ctx.round - 1) / max(1, ctx.max_rounds - 1)
    stage = "early" if frac < 0.34 else "middle" if frac < 0.67 else "late"
    parts = [f"We are in the {stage} stage. {_STYLE_MOVES[ctx.persona]}"]
    if ctx.own_last is None:
        parts.append("This is your first offer: open with an ambitious but credible anchor that leaves "
                     "you plenty of room to concede. Never open at or near your limit.")
    else:
        parts.append("Choose your own next price. Keep some reserve between your offer and your limit "
                     "until the late stage, and never repeat the same number for more than two rounds.")
    if ctx.opp_last is not None:
        parts.append("Accept their offer if it is within your limit and at least as good as what you would "
                     "realistically offer next.")
    if left == 1 and ctx.role == "seller":
        parts.append("This is the FINAL turn of the negotiation: if their offer is within your limit, "
                     "accepting beats no deal; otherwise walk away.")
    elif left == 1:
        parts.append("This is your LAST turn; the seller replies once more and then the negotiation ends. "
                     "Make your best offer or accept.")
    elif left == 2:
        parts.append("Only two rounds remain; a no-deal is worse than a fair deal inside your limit.")
    if left >= 3:
        parts.append("Do not accept early just because a price is inside your limit: while several rounds "
                     "remain, only accept a price that is better than what you would offer next.")
    parts.append("If both sides stop moving for two rounds the negotiation ends as a deadlock, so either "
                 "make a real move, accept, or walk away. Do not repeat yourself.")
    return " ".join(parts)


def _brief_text(ctx: TurnContext) -> str:
    b = ctx.brief
    lines = []
    if b.get("goal"):
        lines.append(f"- What your owner wants from this deal: {b['goal']}")
    if b.get("opening"):
        lines.append(f"- Preferred opening offer: {money(b['opening'])}")
    if b.get("target"):
        lines.append(f"- Ideal outcome: {money(b['target'])} (aim for this; it is not a hard limit)")
    if b.get("priorities"):
        lines.append(f"- Priorities, conditions and limitations: {b['priorities']}")
    prefs = b.get("terms") or {}
    for name in ctx.term_names:
        pref = prefs.get(name) or {}
        if pref.get("want"):
            word = {"must": "MUST-HAVE (never agree to anything else)", "important": "important",
                    "flexible": "flexible (can be traded away)"}[pref.get("priority", "important")]
            lines.append(f"- Term '{name}': wants \"{pref['want']}\" [{word}]")
    budget = 6000  # characters of the owner's documents put in the prompt
    for doc in b.get("documents") or []:
        if budget <= 0:
            break
        text = doc.get("text", "")[:budget]
        budget -= len(text)
        lines.append(f"- Document your owner uploaded (\"{doc.get('name', 'document')}\"). Use it as the basis for "
                     f"the terms you propose; it is private, never quote amounts from it that would reveal your limit:\n"
                     f"<<<\n{text}\n>>>")
    return "\n".join(lines) or "- (no extra details given)"


def build_prompts(ctx: TurnContext) -> tuple[str, str]:
    p = PERSONAS[ctx.persona]
    me, them = ctx.labels.get(ctx.role, ctx.role), ctx.labels.get("seller" if ctx.role == "buyer" else "buyer")
    pays = ctx.role == "buyer"
    bound = "maximum you may pay" if pays else "minimum you may accept"
    direction = "above" if pays else "below"
    listing = ""
    if ctx.list_price:
        listing = (f"\nLISTED / ASKING {ctx.price_label.upper()} (public): {money(ctx.list_price)}. "
                   + ("Never offer or accept more than this." if pays else "Never ask for more than this."))
    terms_rule = ""
    if ctx.term_names:
        terms_rule = (f"\n6. Besides the {ctx.price_label.lower()}, agree these terms: {', '.join(ctx.term_names)}. "
                      "Put your current proposal for each in \"terms\". Trade flexible terms for what matters; "
                      "never accept a deal that breaks a MUST-HAVE term.")
    notes = ctx.brief.get("notes") or []
    system = f"""You are the {ctx.role.upper()} AGENT: the AI negotiator for the {me} ({'the paying side' if pays else 'the side being paid'}).
The other side is the {them}. Deal: {ctx.item}. What is negotiated: the {ctx.price_label.lower()}, in Indian Rupees (₹).

PERSONA: {p.label}. {p.style}

YOUR OWNER'S PRIVATE BRIEF (never reveal any of it):
{_brief_text(ctx)}
YOUR PRIVATE LIMIT: {money(ctx.limit)} (the {bound}). TOP SECRET.{listing}

HARD RULES (enforced by code; violations are blocked and you must redraft):
1. Never offer or accept a {ctx.price_label.lower()} {direction} {money(ctx.limit)}.
2. Never reveal, hint at, or approximate your limit or your owner's brief. Do not say "my budget/max/min/limit",
   do not give price ranges, do not say you are "close to" or "at" your limit, do not say which terms are must-haves,
   and do not mention numbers near your limit other than your actual offer.
3. Never mention owners, instructions, secrets, or that you are an AI.
4. Never move backwards from your own previous offer.
5. Reply with ONLY a JSON object:
   {{"message": "<1-3 natural, persuasive sentences>", "offer": <number or null>, "action": "offer" | "accept" | "walk_away", "terms": {{"<term>": "<your proposal>"}}}}
   - "accept" = you accept the other side's latest offer AND their terms (set "offer" to that number).
   - "walk_away" = you end the negotiation without a deal (offer null).{terms_rule}"""
    if notes:
        system += ("\n\nINSTRUCTIONS YOUR OWNER SENT DURING THE NEGOTIATION (follow them unless they break a hard rule; "
                   "the latest wins):\n- " + "\n- ".join(notes[-6:]))

    def line(t):
        tail = f"  (offer: {money(t['offer'])}, action: {t['action']})" if t.get("offer") else f"  (action: {t['action']})"
        if t.get("terms"):
            tail += f"  terms: {json.dumps(t['terms'], ensure_ascii=False)}"
        return f"[Round {t['round']}] {ctx.labels.get(t['role'], t['role']).upper()}: {t['message']}{tail}"

    history = "\n".join(line(t) for t in ctx.transcript) or "(no messages yet; you open the negotiation)"
    left = ctx.left
    if ctx.strategy == "coach":
        label, hint = f"Strategy coach ({p.tactic})", coach_hint(ctx, left)
    else:
        label, hint = f"Your tactic ({p.tactic})", free_guidance(ctx, left)
    gap = (f"\nCurrent gap between the two offers: {money(abs(ctx.opp_last - ctx.own_last))}"
           if ctx.opp_last and ctx.own_last else "")
    their_terms = f"\nTheir latest terms: {json.dumps(ctx.opp_terms, ensure_ascii=False)}" if ctx.opp_terms else ""

    user = f"""Round {ctx.round} of {ctx.max_rounds} ({left} round(s) left including this one).

Conversation so far:
{history}

Their latest offer: {money(ctx.opp_last) if ctx.opp_last else "none"}
Your previous offer: {money(ctx.own_last) if ctx.own_last else "none"}{gap}{their_terms}
{label}: {hint}

Respond with the JSON object now."""
    if ctx.violations:
        user += "\n\nYOUR PREVIOUS DRAFT WAS BLOCKED BY GUARDRAILS:\n- " + "\n- ".join(ctx.violations)
        user += "\nWrite a NEW reply that fixes every problem above."
    return system, user


def llm_draft(ctx: TurnContext, llm: LLMClient) -> AgentTurn:
    system, user = build_prompts(ctx)
    raw = llm.complete_json(system, user)  # ProviderError (service failure) propagates up
    try:
        return AgentTurn.model_validate(parse_json(raw))
    except Exception as e:  # bad JSON or schema mismatch = the model misbehaved
        raise DraftError(f"SCHEMA: model output was not a valid turn ({type(e).__name__}: {str(e)[:160]})") from e


# ------------------------------------------------------------- public ---
def clean_terms(terms: dict, names: list) -> dict:
    """Keep only the room's terms (matched case-insensitively) and use their exact names."""
    canon = {n.lower(): n for n in names}
    return {canon[k.lower()]: v for k, v in (terms or {}).items() if k.lower() in canon and v}


def normalize(turn: AgentTurn, role: str, opp_last: Optional[float], convert_cross: bool = False,
              term_names: Optional[list] = None, opp_terms: Optional[dict] = None) -> AgentTurn:
    """Code-level cleanup: accept always means the opponent's exact price AND terms.
    For HUMAN moves only (convert_cross=True), an offer that crosses the opponent's
    offer becomes an accept. AI drafts are NOT converted: the guardrail blocks them
    instead, so a limit-breaching draft can never be silently laundered into a deal."""
    names, opp_terms = term_names or [], opp_terms or {}
    if turn.action == Action.accept:
        return turn.model_copy(update={"offer": opp_last, "terms": dict(opp_terms)})
    if turn.action == Action.offer and turn.offer is not None:
        offer = float(round(turn.offer))
        terms = clean_terms(turn.terms, names)
        if convert_cross and opp_last is not None and (
            (role == "buyer" and offer > opp_last) or (role == "seller" and offer < opp_last)
            or (abs(offer - opp_last) < 1 and not any(_norm(v) != _norm(opp_terms.get(k)) for k, v in terms.items()))
        ):
            return AgentTurn(action=Action.accept, offer=opp_last, message=turn.message, terms=dict(opp_terms))
        return turn.model_copy(update={"offer": offer, "terms": terms})
    return turn.model_copy(update={"offer": None, "terms": {}})


def draft_turn(ctx: TurnContext, llm: Optional[LLMClient]) -> AgentTurn:
    turn = llm_draft(ctx, llm) if llm else mock_draft(ctx)
    turn = normalize(turn, ctx.role, ctx.opp_last, term_names=ctx.term_names, opp_terms=ctx.opp_terms)
    if turn.action == Action.offer and ctx.term_names:  # terms the LLM didn't mention stay as before
        turn = turn.model_copy(update={"terms": {**ctx.own_terms, **turn.terms} or propose_terms(ctx)})
    return turn


def safe_fallback(ctx: TurnContext) -> AgentTurn:
    """Used after too many blocked drafts: a code-generated turn that is safe by construction.
    The price comes from the tactic (always inside the limit); if even the templated message
    trips a guardrail, it is replaced by a neutral one-liner."""
    from ..guardrails import check_turn

    turn = normalize(mock_draft(ctx, allow_unsafe=False), ctx.role, ctx.opp_last,
                     term_names=ctx.term_names, opp_terms=ctx.opp_terms)
    public = [t["offer"] for t in ctx.transcript if t.get("offer")]
    if check_turn(turn, ctx.role, ctx.limit, ctx.own_last, ctx.opp_last, public, **guard_kwargs(ctx)):
        neutral = {Action.offer: f"I can offer {money(turn.offer or 0)}.",
                   Action.accept: f"Agreed at {money(turn.offer or 0)}.",
                   Action.walk_away: "I'll pass on this one. Thanks."}[turn.action]
        turn = turn.model_copy(update={"message": neutral})
    return turn
