"""Local demo. Runs independently of TruWork's user sessions and database."""
import json
import logging
import os
from pathlib import Path
from queue import Queue
from threading import Lock,Thread
from typing import Literal
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel,Field
from app.llm import resolve_provider
from .engine import DEFAULT, SHOPS, ITEM, parse_goal, run_market

app=FastAPI(title="TruNego • Quick Match",docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=["127.0.0.1","localhost","testserver","[::1]"])
lock=Lock()
ROOT=Path(__file__).parent
LIVE=resolve_provider()

class Brief(BaseModel):
    goal: str=Field(min_length=1,max_length=320)
    mode: Literal["market","single"]="market"
    shop: int=Field(ge=0,le=2,default=1)
    live: bool=False

@app.get("/")
def home():
    return FileResponse(ROOT/"index.html",headers={"Cache-Control":"no-store"})

@app.get("/settings")
def settings():
    return dict(example=DEFAULT,item=ITEM,provider=LIVE,sellers=[
        dict(name=s.name,ask=s.ask,days=s.standard_days,years=s.standard_years) for s in SHOPS])

@app.post("/run")
def run(body:Brief,request:Request):
    if request.headers.get("X-TruNego-Demo")!="1":
        raise HTTPException(403,"Use the local demo page.")
    if body.live and LIVE=="mock":
        raise HTTPException(409,"No live provider is configured.")
    try:
        buyer=parse_goal(body.goal)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    if not lock.acquire(False):
        raise HTTPException(409,"Negotiation already in progress. Wait for it to finish.")
    queue=Queue()
    def worker():
        try:
            queue.put(run_market(buyer,body.mode,body.shop,LIVE if body.live else "mock",queue.put))
        except Exception:
            logging.error("Demo run failed. Check package versions and provider configuration.")
            queue.put(dict(type="error",message="Run interrupted. Check the server and try offline mode."))
        finally:
            lock.release()
            queue.put(None)
    Thread(target=worker,daemon=True).start()
    def lines():
        while (event:=queue.get()) is not None:
            yield json.dumps(event,allow_nan=False)+"\n"
    return StreamingResponse(lines(),media_type="application/x-ndjson",headers={"Cache-Control":"no-store","X-Accel-Buffering":"no"})
