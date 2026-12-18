"""Isolated FastAPI router for /quickmatch (1-to-1 and 3x3 many-to-many negotiation)."""
import base64
import json
import logging
from pathlib import Path
from queue import Queue
from threading import Lock, Thread
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.llm import resolve_provider
from quickmatch.engine import (
    DEFAULT,
    ITEM,
    OTHERS,
    SHOPS,
    Buyer,
    ExtractedRequirements,
    extract_requirements,
    parse_goal,
    run_market,
)

router = APIRouter(tags=["QuickMatch"])
QUICKMATCH_DIR = Path(__file__).resolve().parent.parent / "quickmatch"
_lock = Lock()


class ExtractIn(BaseModel):
    goal: str = Field(min_length=1, max_length=320)
    use_llm: bool = False


class QuickMatchRunIn(BaseModel):
    goal: str = Field(min_length=1, max_length=320)
    mode: Literal["market", "single"] = "market"
    shop: int = Field(ge=0, le=2, default=1)
    live: bool = False
    override: Optional[ExtractedRequirements] = None


@router.get("/quickmatch", include_in_schema=False)
def quickmatch_page():
    return FileResponse(QUICKMATCH_DIR / "index.html", headers={"Cache-Control": "no-store"})


@router.get("/api/quickmatch/settings")
def quickmatch_settings():
    return {
        "example": DEFAULT,
        "item": ITEM,
        "provider": resolve_provider(),
        "sellers": [
            {"name": s.name, "ask": s.ask, "days": s.standard_days, "years": s.standard_years}
            for s in SHOPS
        ],
        "buyers": ["You", *(b.name for b in OTHERS)],
    }


@router.post("/api/quickmatch/extract")
def quickmatch_extract(body: ExtractIn):
    try:
        return {"ok": True, "requirements": extract_requirements(body.goal, use_llm=body.use_llm)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


class VoiceIn(BaseModel):
    audio_base64: str = Field(min_length=8, max_length=5_000_000)
    mime_type: str = Field(default="audio/webm", max_length=60)


@router.post("/api/quickmatch/voice")
def quickmatch_voice(body: VoiceIn):
    """Python backend fallback: transcribe recorded mic audio via Gemini when browser SpeechRecognition is unavailable."""
    from app import config
    if not config.GEMINI_API_KEY:
        raise HTTPException(409, "Gemini API key not configured for server-side voice transcription.")
    try:
        from google import genai
        from google.genai import types
        raw = base64.b64decode(body.audio_base64.split(",")[-1])
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        resp = client.models.generate_content(
            model=config.GEMINI_FALLBACK_MODELS[0] if config.GEMINI_FALLBACK_MODELS else config.GEMINI_MODEL,
            contents=[
                types.Part.from_bytes(data=raw, mime_type=body.mime_type),
                "Transcribe the user's spoken buying request accurately as plain text only.",
            ],
        )
        return {"ok": True, "text": (resp.text or "").strip()}
    except Exception as e:
        raise HTTPException(502, f"Voice transcription failed: {e}") from None


@router.post("/api/quickmatch/run")
def quickmatch_run(body: QuickMatchRunIn, request: Request):
    if request.headers.get("X-TruNego-Demo") != "1":
        raise HTTPException(403, "Use the QuickMatch page.")
    active_provider = resolve_provider()
    if body.live and active_provider == "mock":
        raise HTTPException(409, "No live provider is configured.")

    try:
        if body.override is not None:
            o = body.override
            cap = o.maximum_budget - (1 if o.strict_under else 0)
            buyer = Buyer("You", cap, o.maximum_delivery_days, o.minimum_warranty_years)
        else:
            buyer = parse_goal(body.goal)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    if not _lock.acquire(False):
        raise HTTPException(409, "Negotiation already in progress. Wait for it to finish.")

    queue: Queue = Queue()

    def worker():
        try:
            chosen = active_provider if body.live else "mock"
            queue.put(run_market(buyer, body.mode, body.shop, chosen, queue.put))
        except Exception:
            logging.exception("QuickMatch run failed")
            queue.put({"type": "error", "message": "Run interrupted. Check the server and try offline mode."})
        finally:
            _lock.release()
            queue.put(None)

    Thread(target=worker, daemon=True).start()

    def lines():
        while (event := queue.get()) is not None:
            yield json.dumps(event, allow_nan=False) + "\n"

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
