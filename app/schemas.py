"""Pydantic models = the "contract" every agent turn must satisfy.

If an LLM returns anything that doesn't fit AgentTurn (bad JSON, missing offer,
unknown action...), validation fails and the guardrail loop asks it to redraft.

Roles are always "buyer" (the side that PAYS: buyer, tenant, brand, sponsor, client)
and "seller" (the side that GETS PAID: seller, landlord, creator, student club, startup).
The UI shows the template's friendly names; the code keeps these two words.
"""
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

PersonaKey = Literal["tough", "friendly", "deadline"]
Priority = Literal["must", "important", "flexible"]
MAX_TERMS = 6


class Action(str, Enum):
    offer = "offer"
    accept = "accept"
    walk_away = "walk_away"


class AgentTurn(BaseModel):
    """One message from a negotiator (AI or human)."""

    message: str = Field(min_length=1, max_length=800)
    offer: Optional[float] = Field(default=None, gt=0)
    action: Action
    # Non-price terms this side proposes, e.g. {"Security deposit": "2 months"}.
    terms: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def offer_required_for_offers(self):
        if self.action == Action.offer and self.offer is None:
            raise ValueError("action 'offer' needs a numeric 'offer'")
        return self

    @field_validator("terms", mode="before")
    @classmethod
    def terms_as_text(cls, v):
        if not v:
            return {}
        if not isinstance(v, dict):
            raise ValueError("terms must be an object of term -> value")
        return {str(k).strip()[:60]: str(x).strip()[:120] for k, x in v.items() if x not in (None, "")}


class TermPref(BaseModel):
    """What one side privately wants for one non-price term."""

    want: str = Field(default="", max_length=120)
    priority: Priority = "important"


class SideBrief(BaseModel):
    """Everything one side tells its AI agent before the negotiation. PRIVATE to that side."""

    goal: str = Field(default="", max_length=400, description="What they expect and want from the deal")
    opening: Optional[float] = Field(default=None, gt=0, description="Preferred starting offer")
    target: Optional[float] = Field(default=None, gt=0, description="Ideal outcome")
    priorities: str = Field(default="", max_length=500, description="Priorities, conditions, limitations")
    terms: dict[str, TermPref] = Field(default_factory=dict)
    flex: float = Field(default=0, ge=0, description="How far past the limit the owner would CONSIDER, with approval")
    approve_deals: bool = Field(default=False, description="Ask the owner before the agent accepts a deal")
    notes: list[str] = Field(default_factory=list, description="Instructions the owner sent during the negotiation")
    max_delivery_days: Optional[int] = Field(default=None, ge=1, le=365, description="Hard cap on delivery days")
    min_revisions: Optional[int] = Field(default=None, ge=0, le=50, description="Hard floor on revision rounds")
    min_support_days: Optional[int] = Field(default=None, ge=0, le=365, description="Hard floor on support days")


class NegotiationConfig(BaseModel):
    """A full negotiation set-up (used by the service API, the CLI and the tests)."""

    item: str = Field(default="Used MacBook Air M2 (2023)", max_length=120)
    buyer_limit: float = Field(gt=0, description="Paying side's secret MAX")
    seller_limit: float = Field(gt=0, description="Paid side's secret MIN")
    buyer_persona: PersonaKey = "friendly"
    seller_persona: PersonaKey = "friendly"
    max_rounds: int = Field(default=8, ge=2, le=20)
    provider: Optional[Literal["mock", "gemini", "groq"]] = None  # None = use .env
    # LLM modes only. "free": the LLM chooses its own prices from the tactic description.
    # "coach": code computes the price (persona curve) and the LLM only writes the message.
    strategy: Literal["free", "coach"] = "free"
    demo_guardrails: bool = False  # mock only: inject unsafe drafts to show blocking
    human_seller: bool = False  # a human plays the seller
    human_buyer: bool = False  # a human plays the buyer
    seed: int = 7
    # --- what is being negotiated (public to both sides)
    template: str = "olx"
    price_label: str = Field(default="Price", max_length=40)
    labels: dict[str, str] = Field(default_factory=lambda: {"buyer": "Buyer", "seller": "Seller"})
    list_price: Optional[float] = Field(default=None, gt=0, description="Public listed / asking price")
    terms: list[str] = Field(default_factory=list, max_length=MAX_TERMS, description="Non-price terms to agree on")
    # --- each side's private brief
    buyer_brief: SideBrief = Field(default_factory=SideBrief)
    seller_brief: SideBrief = Field(default_factory=SideBrief)

    @field_validator("terms")
    @classmethod
    def clean_terms(cls, v):
        out = []
        for t in v:
            t = str(t).strip()[:60]
            if t and t.lower() not in (x.lower() for x in out):
                out.append(t)
        return out


class HumanMove(AgentTurn):
    """A human player's move (same shape as an agent turn)."""
