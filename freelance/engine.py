"""Finite-offer negotiation for scoped freelance work. All prices are whole INR."""

import json
from itertools import product
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    units: int = Field(ge=1, le=100)
    days: int = Field(ge=1, le=365)
    revisions: int = Field(ge=0, le=30)
    support: int = Field(ge=0, le=365)


class Brief(Terms):
    budget: int = Field(ge=1, le=10_000_000)
    minimum: int = Field(ge=1, le=100)
    priority: Literal["scope", "price", "speed"] = "scope"

    @model_validator(mode="after")
    def feasible(self):
        if self.minimum > self.units:
            raise ValueError("Required quantity exceeds desired quantity.")
        return self


class Policy(Terms):
    quote: int = Field(ge=1, le=10_000_000)
    floor: int = Field(ge=1, le=10_000_000)
    credit: int = Field(ge=0, le=1_000_000)
    extension: int = Field(ge=0, le=1_000_000)

    @model_validator(mode="after")
    def feasible(self):
        if self.floor > self.quote:
            raise ValueError("Minimum fee exceeds the listed fee.")
        return self


class Market(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    project: str = Field(min_length=2, max_length=120)
    unit: str = Field(min_length=1, max_length=24)
    clients: list[Brief] = Field(min_length=1, max_length=3)
    sellers: list[Policy] = Field(default_factory=list, max_length=3)
    service: int | None = Field(default=None, gt=0)
    provider: Literal["rules", "gemini"] = "rules"


def packages(b, s):
    # Only a common domain of deliverables is negotiable. Private prices stay local.
    if (
        b.days < s.days
        or b.revisions > s.revisions
        or b.support > s.support
        or b.minimum > s.units
    ):
        return []
    choices = []
    for n in range(min(s.units, b.units), b.minimum - 1, -1):
        for days in sorted({s.days, b.days}):
            # One extension credit for granting at least three extra days.
            if days != s.days and (days < s.days + 3 or not s.extension):
                continue
            rebate = (s.units - n) * s.credit + (s.extension if days > s.days else 0)
            price = max(s.floor, s.quote - rebate)
            choices.append(
                dict(
                    units=n,
                    days=days,
                    revisions=s.revisions,
                    support=s.support,
                    price=price,
                )
            )

    def rank(p):
        a, d, c = -p["units"], p["days"], p["price"]
        return {"scope": (a, c, d), "price": (c, a, d), "speed": (d, a, c)}[b.priority]

    return sorted(choices, key=rank)


def reserve(s, p):
    """Scope credits reduce the quote. Cap additional bargaining at 8% of list."""
    credit = (s.units - p["units"]) * s.credit + (
        s.extension if p["days"] >= s.days + 3 else 0
    )
    return max(s.floor, s.quote - credit - s.quote * 8 // 100)


def valid(p, b, s, who):
    client = (
        b.minimum <= p["units"] <= b.units
        and p["days"] <= b.days
        and p["revisions"] >= b.revisions
        and p["support"] >= b.support
        and 0 < p["price"] <= b.budget
    )
    seller = (
        0 < p["units"] <= s.units
        and p["days"] >= s.days
        and p["revisions"] <= s.revisions
        and p["support"] <= s.support
        and reserve(s, p) <= p["price"] <= s.quote
    )
    return {"client": client, "freelancer": seller, "both": seller and client}[who]


def choose(model, role, log, preference):
    """The model gets public events and picks a tactic. Never render free model text."""
    if model is None:
        return 0, "rules"
    try:
        choice = json.loads(
            model.complete_json(
                "You are the "
                + role
                + " agent negotiating a freelance job. Choose a concession "
                "pace from the public transcript. Hold when the other side barely moved, "
                "move when compromise helps, otherwise use normal. Return exactly one JSON "
                "field tactic with value hold, normal or move.",
                json.dumps({"priority": preference, "transcript": log}),
            )
        )
        if set(choice) != {"tactic"}:
            raise ValueError
        return {"hold": -1, "normal": 0, "move": 1}[choice["tactic"]], model.name
    except Exception:
        return 0, "rules (Gemini unavailable or invalid reply)"


def negotiate(b, s, i=0, j=0, model=None):
    log = []
    initial = dict(
        units=s.units,
        days=s.days,
        price=s.quote,
        revisions=s.revisions,
        support=s.support,
    )
    out = dict(
        client=i + 1,
        freelancer=j + 1,
        listed=s.quote,
        transcript=log,
        initial=initial,
        listed_fits=valid(initial, b, s, "client"),
        outcome="walk-away",
        rounds=0,
        checks=0,
        fairness="N/A",
        proposal=None,
    )
    options = packages(b, s)
    if not options:
        reasons = [
            label
            for gap, label in [
                (b.days < s.days, "delivery"),
                (b.minimum > s.units, "scope"),
                (b.revisions > s.revisions, "revisions"),
                (b.support > s.support, "support"),
            ]
            if gap
        ]
        out["reason"] = "No compatible " + " / ".join(reasons) + " terms."
        log.append(
            dict(
                round=0,
                agent="validator",
                action="stop",
                source="rules",
                text=out["reason"],
            )
        )
        return out
    # Buyer sees package quotes only. If the preferred quote is too high, ask for
    # that package first, then propose a cheaper bundle in the next round.
    preferred = options[0]
    alternative = next(
        (p for p in options if p["price"] <= b.budget),
        min(options, key=lambda p: p["price"]),
    )
    last_ask = None
    last_bid = None
    previous_gap = None
    tactics = {}
    for r in range(1, 6):
        out["rounds"] = r
        changed = r == 2 and preferred != alternative and last_ask["price"] > b.budget
        if changed:
            preferred = alternative
            last_ask = last_bid = previous_gap = None
        quote = preferred["price"]
        minimum_fee = reserve(s, preferred)

        def post(side, action, p, note, source="rules"):
            actor = "both" if action == "accept" else side
            if not valid(p, b, s, actor):
                raise ValueError("A proposal failed owner validation.")
            out["checks"] += 1
            amount = f"₹{p['price']:,}"
            word = {"accept": "I accept", "offer": "I propose", "counter": "I can do"}[
                action
            ]
            text = (
                f"{word} {amount} for {p['units']} units in {p['days']} days, "
                f"with {p['revisions']} revisions and {p['support']} days of support."
            )
            if source != "rules" and side in tactics:
                tactic, origin = tactics[side]
                if not origin.startswith("rules"):
                    note += (
                        " Selected pace: "
                        + {-1: "hold", 0: "normal", 1: "move"}[tactic]
                        + "."
                    )
            log.append(
                dict(
                    round=r,
                    agent=side,
                    action=action,
                    source=source,
                    text=text,
                    rationale=note,
                    terms=p,
                )
            )
            if action == "accept":
                # Relative split of feasible monetary surplus, coarse to avoid printing thresholds.
                span = b.budget - minimum_fee
                balance = (
                    1
                    if not span
                    else 2 * min(b.budget - p["price"], p["price"] - minimum_fee) / span
                )
                out.update(
                    outcome="proposal",
                    proposal=p,
                    fairness=(
                        "Equal boundary"
                        if not span
                        else "Balanced"
                        if balance >= 0.7
                        else "Moderate"
                        if balance >= 0.35
                        else "Uneven"
                    ),
                    reason="Both agents accepted the same package. Both owners’ hard checks passed.",
                    change=dict(
                        units=s.units - p["units"],
                        extra_days=p["days"] - s.days,
                        quote_difference=s.quote - p["price"],
                    ),
                )

        if r >= 2 and "client" not in tactics:
            tactics["client"] = choose(model, "client", log, b.priority)
        ct, src = tactics.get("client", (0, "rules"))
        # Last round reaches the reservation price if necessary. Never cross an ask.
        remaining = 5 - r
        progress = (r - 1) / 4
        stall = 0
        if last_ask and last_bid:
            gap = last_ask["price"] - last_bid["price"]
            if previous_gap and gap > 0.85 * previous_gap:
                stall = 1
            previous_gap = gap
        fraction = min(
            1,
            max(
                0.65,
                0.78 + 0.22 * progress + (0.035 * ct + 0.025 * stall) * bool(remaining),
            ),
        )
        # Use steps anchored to a public quote, never a multiple of a private budget.
        bid = int(quote * fraction)
        if bid > b.budget:
            bid = max(
                (quote * k // 20 for k in range(1, 21) if quote * k // 20 <= b.budget),
                default=1,
            )
        bid = max(1, bid, last_bid["price"] if last_bid else 1)
        if last_ask and (
            bid >= last_ask["price"] or (r == 5 and last_ask["price"] <= b.budget)
        ):
            post(
                "client",
                "accept",
                last_ask,
                "The counteroffer now fits the selected package.",
                src,
            )
            return out
        if r == 5 and last_ask and last_ask["price"] > b.budget:
            # Seller's fourth counter has already exhausted all authorised movement.
            break
        note = (
            "Hold the last offer while waiting for a lower ask."
            if last_bid and last_bid["price"] == bid
            else "Trade optional scope or extra time for a lower fee."
            if changed
            else "Open on the highest-ranked permitted package."
            if r == 1
            else "The gap stalled, so accelerate the concession."
            if stall
            else "Move towards the last ask as the deadline approaches."
        )
        last_bid = dict(preferred, price=bid)
        post("client", "offer" if r == 1 else "counter", last_bid, note, src)
        if r >= 2 and "freelancer" not in tactics:
            tactics["freelancer"] = choose(model, "freelancer", log, "protect earnings")
        st, src = tactics.get("freelancer", (0, "rules"))
        shift = min(1, max(0, (r - 1) / 3 + (0.09 * st + 0.04 * stall if r < 4 else 0)))
        ask = quote - round((quote - minimum_fee) * shift)
        if last_ask:
            ask = min(ask, last_ask["price"])
        if bid >= ask:
            post(
                "freelancer",
                "accept",
                last_bid,
                "The client offer meets the current ask and work limits.",
                src,
            )
            return out
        # Do not publish a final reservation price just to demonstrate a deadlock.
        if r == 4 and ask > b.budget:
            break
        last_ask = dict(preferred, price=ask)
        post(
            "freelancer",
            "counter",
            last_ask,
            "Reprice the revised workload."
            if changed
            else "Quote the work requested."
            if r == 1
            else "Reduce the ask within the approved range.",
            src,
        )
    out["reason"] = "No mutually acceptable fee for the permitted scope and timing."
    log.append(
        dict(
            round=r,
            agent="validator",
            action="walk away",
            source="rules",
            text=out["reason"],
        )
    )
    return out


def run(m, sellers, model=None):
    pairs = [
        negotiate(b, s, i, j, model)
        for i, b in enumerate(m.clients)
        for j, s in enumerate(sellers)
    ]
    candidates = [
        [None] + [p for p in pairs if p["client"] == i + 1 and p["proposal"]]
        for i in range(len(m.clients))
    ]

    def rank(group):
        total = 0
        for p in group:
            b = m.clients[p["client"] - 1]
            a = p["proposal"]
            total += {
                "price": a["price"] / b.budget,
                "scope": 1 - a["units"] / b.units,
                "speed": a["days"] / b.days,
            }[b.priority]
        return (
            -len(group),
            total,
            sum(p["proposal"]["price"] for p in group),
            sum(p["rounds"] for p in group),
        )

    groups = ([p for p in g if p] for g in product(*candidates))
    best = min(
        (g for g in groups if len({p["freelancer"] for p in g}) == len(g)), key=rank
    )
    for p in pairs:
        p["selected"] = p in best
    for pair in pairs:
        for turn in pair["transcript"]:
            turn["text"] = turn["text"].replace(" units in ", " " + m.unit + " in ")
    for i, b in enumerate(m.clients):
        quotes = [p for p in pairs if p["client"] == i + 1]
        cheapest = min(quotes, key=lambda p: p["listed"])
        for p in quotes:
            p["lowest_quote"] = cheapest["listed"]
            p["lowest_fits"] = cheapest["listed_fits"]
    return dict(
        project=m.project,
        unit=m.unit,
        requested_provider=m.provider,
        pairs=pairs,
        priorities=[b.priority for b in m.clients],
        matched=len(best),
        client_count=len(m.clients),
        seller_count=len(sellers),
        total=sum(p["proposal"]["price"] for p in best),
        rounds=sum(p["rounds"] for p in pairs),
        checks=sum(p["checks"] for p in pairs),
        allocation="Maximise matches, minimise relative priority loss, then total INR, then rounds. One job per freelancer per run.",
        fairness_method="Monetary surplus above the package minimum only. Twice the smaller share gives the balance. Balanced >=70%, moderate >=35%, otherwise uneven. Equal boundary means no surplus.",
        status="Proposed terms only. No signature, booking or payment.",
    )
