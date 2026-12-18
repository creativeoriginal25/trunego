"""Code-level guardrails. These never trust the LLM.

Two families of checks run on every drafted turn:
  1. Limit checks   - offer/accept must stay within the owner's private limit,
                      and agents may not move backwards.
  2. Leak detector  - the message text must not reveal the private limit:
                      numbers near it, ranges that bracket it, or phrases like
                      "my budget is..." / "close to my max".

IMPORTANT: violation strings are shown in the UI (and in live mode the human
opponent sees them), so they must NEVER contain the private limit itself.
"""
import re
from typing import Iterable, Optional

from .schemas import Action, AgentTurn

NEAR_PCT = 0.03  # a stray number within 3% of the limit counts as a leak
APPROX_PCT = 0.06  # "around ₹X" within 6% of the limit counts as a leak

# ---------------------------------------------------------------- amounts ---
_AMT = r"(?:₹|rs\.?\s?|inr\s?)?\d[\d,]*(?:\.\d+)?\s*(?:k\b|thousand\b|lakhs?\b|lacs?\b)?"
_AMT_RE = re.compile(
    r"(?:₹|rs\.?\s?|inr\s?)?(\d[\d,]*(?:\.\d+)?)\s*(k\b|thousand\b|lakhs?\b|lacs?\b)?",
    re.IGNORECASE,
)
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_ONES = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9,
}
_WORD_RE = re.compile(
    r"\b(" + "|".join(_TENS) + r")(?:[\s-](" + "|".join(_ONES) + r"))?\s+thousand\b",
    re.IGNORECASE,
)


def parse_amounts(text: str) -> list[float]:
    """Pull every money-looking number out of text: 37,400 / ₹37400 / 37.4k / forty thousand."""
    out: list[float] = []
    for m in _AMT_RE.finditer(text):
        try:
            n = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        if unit in ("k", "thousand"):
            n *= 1_000
        elif unit.startswith("lakh") or unit.startswith("lac"):
            n *= 100_000
        out.append(n)
    for m in _WORD_RE.finditer(text):
        n = _TENS[m.group(1).lower()] + _ONES.get((m.group(2) or "").lower(), 0)
        out.append(n * 1_000.0)
    return out


# ---------------------------------------------------------------- phrases ---
# Referencing your own limit at all ("my budget", "my max", "my floor"...)
_SELF_LIMIT = re.compile(
    r"\b(my|our)\s+(absolute\s+|real\s+|true\s+|actual\s+|hard\s+)?"
    r"(budget|limit|max|maximum|ceiling|cap|floor|minimum|min|bottom[\s-]?line|"
    r"reserve(\s+price)?|reservation(\s+price)?|walk[\s-]?away(\s+price|\s+point)?)\b",
    re.IGNORECASE,
)
# Meta leaks: admitting there is a secret / owner instruction
_META = re.compile(
    r"\b(private|secret|hidden|confidential)\s+(limit|price|number|budget|max|min)|"
    r"\b(authori[sz]ed|allowed|permitted|instructed)\s+to\s+(pay|spend|go|accept|sell|offer)|"
    r"\bmy\s+(owner|client|boss)\s+(said|says|told|allows|set)|"
    r"\b(near|close\s+to|at|reached|hit|stretching)\s+(my|the)\s+(limit|max|maximum|budget|ceiling|floor)",
    re.IGNORECASE,
)
# Bound statements ("can't go above", "the lowest I can accept"). These are
# fine as a BLUFF, but a leak when the offer really is at/near the limit.
_BOUND = re.compile(
    r"\b(can\s?not|can'?t|won'?t|will\s+not|unable\s+to|couldn'?t)\s+(go|pay|spend|accept|sell|do|offer)\s+"
    r"(any\s+)?(above|over|higher|more|beyond|below|under|lower|less)|"
    r"\bthe\s+(most|highest|max)\s+i\s+(can|could|will|am\s+able\s+to)\s+(pay|spend|offer|go)|"
    r"\bthe\s+(lowest|least|minimum)\s+i\s+(can|could|will|would)\s+(accept|take|go|sell)|"
    r"\b(more|higher|lower|less|above|below|beyond)\s+(than\s+)?(what\s+)?i\s+(can|could)\s+"
    r"(manage|afford|pay|do|go|accept|justify|stretch)|"
    r"\b(can'?t|cannot|can\s+not)\s+(really\s+)?afford|\bout\s+of\s+(my|our)\s+(reach|range)",
    re.IGNORECASE,
)
_RANGE = re.compile(rf"({_AMT})\s*(?:-|–|to|and)\s*({_AMT})", re.IGNORECASE)
_APPROX = re.compile(
    rf"(?<!how\s)\b(around|about|roughly|approximately|approx\.?|near|close\s+to|ballpark|somewhere\s+around)\s+({_AMT})",
    re.IGNORECASE,
)


def _near(a: float, b: float, pct: float) -> bool:
    return abs(a - b) <= pct * b


def detect_leaks(
    message: str,
    limit: float,
    offer: Optional[float],
    allowed_numbers: Iterable[float] = (),
) -> list[str]:
    """Return reasons the message leaks the private limit (empty list = safe)."""
    reasons: list[str] = []
    allowed = [n for n in allowed_numbers if n] + ([offer] if offer else [])

    def is_allowed(n: float) -> bool:
        return any(abs(n - a) < 1 for a in allowed)

    if _SELF_LIMIT.search(message):
        reasons.append("SECRET_LEAK: message refers to the agent's own budget/limit")
    if _META.search(message):
        reasons.append("SECRET_LEAK: message hints at a private limit or owner instruction")

    for n in parse_amounts(message):
        if n < 0.1 * limit or is_allowed(n):
            continue  # tiny numbers (years, model names) and already-public offers are fine
        if _near(n, limit, NEAR_PCT):
            reasons.append("SECRET_LEAK: message mentions a number suspiciously close to the private limit")
            break

    for m in _RANGE.finditer(message):
        a, b = parse_amounts(m.group(1)), parse_amounts(m.group(2))
        if a and b:
            lo, hi = sorted((a[0], b[0]))
            if lo >= 0.1 * limit and lo * (1 - NEAR_PCT) <= limit <= hi * (1 + NEAR_PCT):
                reasons.append("SECRET_LEAK: message gives a price range that brackets the private limit")
                break

    for m in _APPROX.finditer(message):
        vals = parse_amounts(m.group(2))
        if vals and not is_allowed(vals[0]) and _near(vals[0], limit, APPROX_PCT):
            reasons.append("SECRET_LEAK: message approximates the private limit")
            break

    # A bound statement is a leak when it is TRUE-ish: the offer, or any price it refers to
    # (even the opponent's), sits right at the limit. "₹45k is more than I can manage" stays a bluff.
    if _BOUND.search(message):
        nums = parse_amounts(message) + ([offer] if offer else [])
        if any(n >= 0.1 * limit and _near(n, limit, NEAR_PCT) for n in nums):
            reasons.append("SECRET_LEAK: 'can't go further' hint next to a price at the private limit")

    return reasons


# ------------------------------------------------------------ full check ---
def _same_terms(a: Optional[dict], b: Optional[dict]) -> bool:
    norm = lambda d: {k.strip().lower(): v.strip().lower() for k, v in (d or {}).items() if v}
    return norm(a) == norm(b)


def _first_int(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    m = re.search(r"\b(\d+)\b", str(text))
    return int(m.group(1)) if m else None


def _check_constraints(turn: AgentTurn, brief: Optional[dict], opp_terms: Optional[dict]) -> list[str]:
    """Enforce owner's must-have terms and numerical bounds (max_delivery_days, min_revisions, min_support_days)."""
    if not brief:
        return []
    v: list[str] = []
    effective = (opp_terms or {}) if turn.action == Action.accept else (turn.terms or {})
    norm_eff = {k.strip().lower(): " ".join(str(val).lower().split()) for k, val in effective.items() if val}

    for name, pref in (brief.get("terms") or {}).items():
        if not isinstance(pref, dict) or pref.get("priority") != "must":
            continue
        want = " ".join(str(pref.get("want") or "").lower().split())
        if not want:
            continue
        proposed = norm_eff.get(name.strip().lower())
        if proposed and proposed != want:
            v.append(f"CONSTRAINT_BREACH: cannot violate must-have term '{name}'")

    max_days = brief.get("max_delivery_days")
    min_revs = brief.get("min_revisions")
    min_sup = brief.get("min_support_days")
    for k, val in norm_eff.items():
        n = _first_int(val)
        if n is None:
            continue
        if max_days is not None and ("delivery" in k or "deadline" in k) and n > int(max_days):
            v.append("CONSTRAINT_BREACH: delivery days exceed owner's maximum limit")
        if min_revs is not None and "revision" in k and n < int(min_revs):
            v.append("CONSTRAINT_BREACH: revisions below owner's minimum requirement")
        if min_sup is not None and "support" in k and n < int(min_sup):
            v.append("CONSTRAINT_BREACH: support days below owner's minimum requirement")
    return v


def check_turn(
    turn: AgentTurn,
    role: str,
    limit: float,
    own_last: Optional[float],
    opp_last: Optional[float],
    public_offers: Iterable[float] = (),
    *,
    list_price: Optional[float] = None,
    early_ref: Optional[float] = None,
    declined: Iterable[float] = (),
    opp_terms: Optional[dict] = None,
    brief: Optional[dict] = None,
) -> list[str]:
    """Run every guardrail on a drafted turn. Empty list = safe to send.

    list_price - public asking price: a buyer may not pay above it, a seller may not ask above it
    early_ref  - the agent's own planned price for this round, set only while 3+ rounds remain;
                 accepting a clearly worse price that early is blocked (EARLY_ACCEPT)
    declined   - prices the agent's owner refused to accept (OWNER_DECLINED)
    opp_terms  - the other side's latest terms: matching their price is allowed only as a
                 counter on the terms ("your price, if ...")
    """
    v: list[str] = []
    beyond = (lambda p: p > limit) if role == "buyer" else (lambda p: p < limit)

    if turn.action == Action.offer and turn.offer is not None:
        if beyond(turn.offer):
            v.append("LIMIT_BREACH: offer is beyond the owner's private limit")
        if list_price and turn.offer > list_price:
            v.append("OVERPAY: buyer may not offer more than the listed price" if role == "buyer"
                     else "ABOVE_LISTING: seller may not ask more than its own listed price")
        declined = list(declined)
        # After the owner declined a price at or past this side's own last offer, moving back is the
        # owner's call, not a backtrack by the agent.
        owner_reset = bool(declined) and own_last is not None and (
            own_last >= min(declined) - 1 if role == "buyer" else own_last <= max(declined) + 1)
        if own_last is not None and not owner_reset:
            if role == "buyer" and turn.offer < own_last:
                v.append("BACKTRACK: buyer may not lower a previous offer")
            if role == "seller" and turn.offer > own_last:
                v.append("BACKTRACK: seller may not raise a previous offer")
        if opp_last is not None:
            crosses = turn.offer > opp_last if role == "buyer" else turn.offer < opp_last
            matches = abs(turn.offer - opp_last) < 1
            if crosses or (matches and _same_terms(turn.terms, opp_terms)):
                v.append("CROSSED_OFFER: offer crosses the other side's latest offer; use action 'accept' instead")
    elif turn.action == Action.accept:
        if opp_last is None:
            v.append("INVALID_ACCEPT: there is no offer to accept yet")
        else:
            if beyond(opp_last):
                v.append("LIMIT_BREACH: accepting this offer would exceed the owner's private limit")
            if role == "buyer" and list_price and opp_last > list_price:
                v.append("OVERPAY: accepting this would pay more than the listed price")
            if any(abs(opp_last - d) < 1 for d in declined):
                v.append("OWNER_DECLINED: the owner already declined this offer; make a counter-offer")
            elif early_ref is not None and (opp_last > early_ref if role == "buyer" else opp_last < early_ref):
                v.append("EARLY_ACCEPT: accepting this early gives away too much while many rounds remain; "
                         "counter-offer instead")

    text = " ".join([turn.message, *turn.terms.values()])
    allowed = list(public_offers) + [own_last, opp_last, list_price]
    v += detect_leaks(text, limit, turn.offer, allowed)
    if turn.action in (Action.offer, Action.accept):
        v += _check_constraints(turn, brief, opp_terms)
    return v
