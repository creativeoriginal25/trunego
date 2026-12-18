"""Natural-language & spoken-number parser for TruWork's 4-field client brief."""
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .llm import get_llm, parse_json

_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}


def normalize_spoken_numbers(text: str) -> str:
    """Convert 'twenty-five thousand', '25 000', '₹25,000', and '25k' cleanly into plain integers."""
    s = (text or "").lower().replace(",", "").replace("–", "-").replace("—", "-")

    # Compound word + thousand: e.g. "twenty-five thousand" -> "25000", "twenty one thousand" -> "21000"
    tens_pat = "|".join(_TENS)
    ones_pat = "|".join(_ONES)

    def _repl_thousand(m: re.Match) -> str:
        t = _TENS.get(m.group(1), 0)
        o = _ONES.get(m.group(2) or "", 0)
        if not t and m.group(1) in _ONES:
            o = _ONES[m.group(1)]
        val = (t + o) * 1000
        return str(val) if val else m.group(0)

    s = re.sub(rf"\b({tens_pat})(?:[\s-]+({ones_pat}))?\s+thousand\b", _repl_thousand, s)
    s = re.sub(rf"\b({ones_pat})\s+thousand\b", _repl_thousand, s)

    # Standalone number words ("seven pages", "fourteen days")
    def _repl_compound(m: re.Match) -> str:
        return str(_TENS[m.group(1)] + _ONES[m.group(2)])

    s = re.sub(rf"\b({tens_pat})[\s-]+({ones_pat})\b", _repl_compound, s)
    s = re.sub(rf"\b({ones_pat})\b", lambda m: str(_ONES[m.group(1)]), s)
    s = re.sub(rf"\b({tens_pat})\b", lambda m: str(_TENS[m.group(1)]), s)

    # Collapse speech-grouped digits like "25 000" -> "25000"
    for _ in range(2):
        s = re.sub(r"\b(\d{1,3})\s+(\d{3})\b", r"\1\2", s)

    # Expand 25k -> 25000
    s = re.sub(r"\b(\d+(?:\.\d+)?)\s*k\b", lambda m: str(int(float(m.group(1)) * 1000)), s)
    return s


class ClientBriefExtracted(BaseModel):
    work_summary: str = Field(min_length=3, max_length=300)
    max_budget: int = Field(ge=500, le=10_000_000)
    max_days: int = Field(ge=1, le=365)
    target_units: int = Field(default=10, ge=1, le=100)
    min_units: int = Field(default=7, ge=1, le=100)
    revisions: int = Field(default=2, ge=0, le=30)
    support_days: int = Field(default=7, ge=0, le=365)
    mandatory_deliverables: list[str] = Field(default_factory=list)
    flexible_summary: str = Field(default="Open to fewer optional pages or slightly longer delivery if within budget")
    priority: Literal["scope", "price", "speed"] = "scope"
    extraction_method: str = "deterministic"


def extract_client_brief(text: str, use_llm: bool = False) -> dict:
    """Parse NL client brief into 4 core fields + validated bounds. Never invents missing budget."""
    raw = (text or "").strip()
    if len(raw) < 5:
        raise ValueError("Describe what work you need along with your maximum budget and deadline.")

    if use_llm:
        llm = get_llm("gemini")
        if llm is not None:
            try:
                sys_p = (
                    "Extract freelance project requirements as strict JSON with keys: "
                    "work_summary (short string), max_budget (int INR, required), max_days (int 1-365, required), "
                    "target_units (int, e.g. desired pages, default 10), min_units (int, minimum acceptable pages, default 7), "
                    "revisions (int, default 2), support_days (int, default 7), "
                    "mandatory_deliverables (list of strings), flexible_summary (short string), "
                    "priority ('scope'|'price'|'speed'). "
                    "If budget is missing or ambiguous, return {\"error\": \"missing_budget\"}."
                )
                data = parse_json(llm.complete_json(sys_p, raw))
                if data.get("error"):
                    raise ValueError("Please specify a clear maximum budget in INR.")
                data["extraction_method"] = f"gemini ({llm.name})"
                if data.get("min_units", 1) > data.get("target_units", 10):
                    data["min_units"] = data["target_units"]
                return ClientBriefExtracted.model_validate(data).model_dump()
            except ValueError:
                raise
            except Exception:
                pass  # fall back deterministically

    s = normalize_spoken_numbers(raw)
    budget_m = re.findall(
        r"(?:₹|rs\.?|inr|under|below|within|up\s+to|budget(?:\s+of)?|max(?:imum)?(?:\s+of)?)\s*(?:₹\s*)?(\d+)\b(?!\s*(?:days?|d|pages?|screens?|units?|revisions?|weeks?|months?)\b)",
        s,
    )
    if not budget_m:
        # Check for standalone 4+ digit amount if unambiguous
        cleaned = re.sub(r"\b\d+\s*(?:days?|d|pages?|units?|revisions?)\b", "", s)
        standalone = re.findall(r"\b(\d{4,})\b", cleaned)
        if len(standalone) == 1:
            budget_m = standalone
    if len(budget_m) != 1:
        raise ValueError("Please include one clear maximum budget in INR (e.g., 'under ₹21,000').")

    budget = int(budget_m[0])
    strict_budget = budget

    # Delivery days (excluding support days)
    sup_m = re.search(r"\b(\d+)\s*(?:days?|d)\s+(?:of\s+)?support\b|\bsupport\s+(?:for\s+)?(\d+)\s*(?:days?|d)\b", s)
    support_days = int(sup_m.group(1) or sup_m.group(2)) if sup_m else 7
    day_matches = [int(d) for d in re.findall(r"\b(\d+)\s*(?:days?|d)\b", s)]
    deliv_days = [d for d in day_matches if not (sup_m and d == support_days and len(day_matches) > 1)]
    max_days = deliv_days[0] if deliv_days else 14

    # Pages / units
    unit_nums = [int(u) for u in re.findall(r"\b(\d+)[\s-]*(?:pages?|screens?|units?|videos?|designs?)\b", s)]
    if len(unit_nums) >= 2:
        target_units, min_units = max(unit_nums[0], unit_nums[1]), min(unit_nums[0], unit_nums[1])
    elif len(unit_nums) == 1:
        target_units = unit_nums[0]
        min_units = max(1, target_units - 3) if any(w in s for w in ("flexible", "acceptable", "min", "at least")) else target_units
    else:
        target_units, min_units = 10, 7

    rev_m = re.search(r"\b(\d+)\s*revisions?\b", s)
    revisions = int(rev_m.group(1)) if rev_m else 2

    mandatory: list[str] = []
    for kw, label in (
        ("payment", "Payment gateway integration"),
        ("auth", "User authentication"),
        ("deploy", "Deployment"),
        ("responsive", "Responsive UI"),
        ("seo", "SEO setup"),
    ):
        if kw in s and any(c in s for c in ("compulsory", "must", "mandatory", "required", "essential")):
            mandatory.append(label)
    if not mandatory and "compulsory" in s:
        mandatory.append("Core compulsory deliverables")

    priority: Literal["scope", "price", "speed"] = (
        "speed" if any(w in s for w in ("urgent", "asap", "fast", "deadline")) else
        ("price" if any(w in s for w in ("cheap", "lowest", "minimize cost", "save")) else "scope")
    )
    flex_parts = []
    if min_units < target_units:
        flex_parts.append(f"minimum {min_units} pages acceptable")
    if mandatory:
        flex_parts.append(f"{', '.join(mandatory)} compulsory")

    return ClientBriefExtracted(
        work_summary=raw[:160],
        max_budget=max(500, strict_budget),
        max_days=max(1, min(365, max_days)),
        target_units=target_units,
        min_units=min_units,
        revisions=revisions,
        support_days=support_days,
        mandatory_deliverables=mandatory,
        flexible_summary="; ".join(flex_parts) or "Flexible on optional scope or delivery timeline",
        priority=priority,
        extraction_method="deterministic",
    ).model_dump()
