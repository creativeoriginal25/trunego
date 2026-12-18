"""Local entry point. Mount the existing TruWork app when installed alongside it."""

import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .engine import Market, Policy, run

HERE = Path(__file__).resolve().parent
integrated = (HERE.parent / "app" / "main.py").is_file()
app = FastAPI(title="TruNego • Freelance negotiation", version="1.0.0")
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
)
if integrated:
    from app import config, store
    from app import marketplace_store as ms
    from app.llm import GeminiClient
    from app.main import STATIC
    from app.main import app as original


@app.middleware("http")
async def local(request: Request, call_next):
    origin = request.headers.get("origin")
    if (
        request.method != "GET"
        and origin
        and origin != str(request.base_url).rstrip("/")
    ):
        return JSONResponse(
            {"detail": "Use this window’s local website."}, status_code=403
        )
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    error = exc.errors()[0]
    return JSONResponse(
        {"detail": ".".join(map(str, error["loc"][1:])) + " — " + error["msg"]}, 422
    )


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
@app.get("/quickmatch", include_in_schema=False)
def index():
    return FileResponse(HERE / "index.html")


def check(value, message, code=403):
    if not value:
        raise HTTPException(code, message)


def session(request):
    if integrated:
        return store.user_for(request.cookies.get("tn_session"))


def sql(stmt, params=()):
    with store._lock:
        db = store._db()
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS tn_policies(
                service INTEGER PRIMARY KEY, owner INTEGER, version REAL, unit TEXT, body TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS tn_offers(
                id TEXT PRIMARY KEY, client INTEGER, seller INTEGER, data TEXT,
                client_ok INTEGER DEFAULT 0, seller_ok INTEGER DEFAULT 0,
                client_created REAL, seller_created REAL)""")
            return [dict(x) for x in db.execute(stmt, params).fetchall()]


def identity(uid):
    return sql("SELECT created FROM users WHERE id=?", (uid,))[0]["created"]


def published(s):
    return sql(
        "SELECT unit,body FROM tn_policies WHERE service=? AND owner=? AND version=?",
        (s["id"], s["freelancer_id"], s["updated"]),
    )


def public(s):
    return dict(
        id=s["id"],
        title=s["title"],
        name=s["freelancer_name"],
        quote=s["base_price"],
        days=s["delivery_days"],
        revisions=s["revisions"],
        support=s["support_days"],
    )


@app.get("/api/freelance/catalog")
def catalog(request: Request):
    u = session(request)
    rows = []
    if integrated:
        policies = {p["service"]: p for p in sql("SELECT * FROM tn_policies")}
        for s in ms.list_services():
            p = policies.get(s["id"])
            active = bool(
                p and p["owner"] == s["freelancer_id"] and p["version"] == s["updated"]
            )
            rows.append(
                dict(
                    **public(s),
                    mine=bool(u and s["freelancer_id"] == u["id"]),
                    enabled=active,
                    unit=p["unit"] if active else "",
                    units=json.loads(p["body"])["units"] if active else None,
                )
            )
    return dict(
        integrated=integrated,
        gemini=bool(integrated and config.GEMINI_API_KEY),
        role=ms.get_profile(u["id"])["role"] if u else "guest",
        listings=rows,
    )


class Delegation(BaseModel):
    unit: str = Field(min_length=1, max_length=24, pattern=r"^[a-zA-Z][a-zA-Z -]*$")
    policy: Policy


def own(request, sid):
    u = session(request)
    check(
        u and ms.get_profile(u["id"])["role"] == "freelancer",
        "Sign in as the freelancer.",
    )
    s = ms.get_service(sid)
    check(
        s and s["active"] and s["freelancer_id"] == u["id"],
        "Only the listing owner can change this.",
    )
    return s


@app.put("/api/freelance/policy/{sid}")
def authorise(request: Request, sid: int, data: Delegation):
    s = own(request, sid)
    policy = data.policy
    check(
        all(
            public(s)[k] == getattr(policy, k)
            for k in ("quote", "days", "revisions", "support")
        ),
        "Reopen the service. Use its published fee, days, revisions and support. Fees must be whole INR.",
        422,
    )
    sql(
        "INSERT OR REPLACE INTO tn_policies VALUES(?,?,?,?,?)",
        (sid, s["freelancer_id"], s["updated"], data.unit, policy.model_dump_json()),
    )
    return {"enabled": True}


@app.delete("/api/freelance/policy/{sid}")
def revoke(request: Request, sid: int):
    s = own(request, sid)
    sql(
        "DELETE FROM tn_policies WHERE service=? AND owner=?", (sid, s["freelancer_id"])
    )
    return {"enabled": False}


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=180)


@app.post("/api/freelance/ask")
def ask(data: Question):
    # Bounded retrieval. No generated prose, private policy lookup or chat memory.
    text = data.question.lower().replace(",", "")
    words = re.findall("[a-z]+|[0-9]+", text)
    vocab = set(
        "who what which how many much is are the a do you can me show list find available offers offer price cost fee rate rates time days support revisions delivery services service for in under below within up to rs inr my i need all of and with includes include cheapest please".split()
    )
    terms = set(
        "web website development design logo branding app mobile ui ux graphic digital marketing seo video editing react python fastapi flutter figma".split()
    )
    filters = set(words) & terms
    ceiling = re.search(r"(under|below|within|up to)\s*(?:₹|rs|inr)?\s*(\d+)\b", text)
    numbers = [w for w in words if w.isdigit()]
    if (
        (not filters and not set(words) & {"services", "service"})
        or set(words) - vocab - terms - set(numbers)
        or (numbers and (not ceiling or numbers != [ceiling[2]]))
    ):
        return dict(
            answer="I can only look up published freelance services, fees, delivery, revisions and support. Try “Web services under ₹30000”.",
            sources=[],
        )
    if not integrated:
        return dict(
            answer="Open this add-on inside TruNego to query the TruWork database.",
            sources=[],
        )
    rows = []
    for s in ms.list_services():
        hay = " ".join(s[k] for k in ["title", "description", "category_label"]).lower()
        if ceiling and s["base_price"] > int(ceiling[2]) - (
            ceiling[1] in ("under", "below")
        ):
            continue
        if all({"website": "web"}.get(k, k) in hay for k in filters):
            rows.append(public(s))
    return dict(
        answer="Matching active TruWork listings"
        if rows
        else "No published match. Try a different service or price.",
        sources=sorted(rows, key=lambda x: x["quote"])[:8],
    )


def digest(report):
    return hashlib.sha256(
        json.dumps(
            report, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


@app.post("/api/freelance/run")
def execute(data: Market, request: Request):
    u = session(request)
    start = time.perf_counter()
    if data.service:
        check(
            u and ms.get_profile(u["id"])["role"] == "client",
            "Sign in as a client in TruWork.",
        )
        s = ms.get_service(data.service)
        check(
            s and s["active"] and s["freelancer_id"] != u["id"],
            "Select another owner’s active listing.",
        )
        check(
            not data.sellers and len(data.clients) == 1,
            "Use one client and the listing owner’s policy.",
            422,
        )
        p = published(s)
        check(p, "The freelancer has not enabled automatic proposals for this listing.")
        sellers = [Policy.model_validate_json(p[0]["body"])]
        data.project, data.unit = s["title"], p[0]["unit"]
        origin = public(s)
    else:
        check(data.sellers, "Add a freelancer policy.", 422)
        sellers = data.sellers
        origin = "Editable simulation. All parties are fictional."
    model = None
    if data.provider == "gemini":
        check(
            integrated
            and config.GEMINI_API_KEY
            and len(data.clients) == len(sellers) == 1,
            "Gemini requires a configured key and one pair.",
            422,
        )
        model = GeminiClient(config.GEMINI_API_KEY, config.GEMINI_MODEL)
        model.attempts = 1
    report = run(data, sellers, model)
    report.update(
        id=secrets.token_hex(10),
        created=datetime.now(timezone.utc).isoformat(),
        origin=origin,
        elapsed_ms=round((time.perf_counter() - start) * 1000, 2),
        engine="TruNego freelance 1.0",
        service=data.service,
    )
    packet = {"report": report, "sha256": digest(report)}
    if data.service and report["matched"]:
        check(
            published(ms.get_service(data.service)) == p,
            "Policy changed. Please retry.",
            409,
        )
        sql(
            "INSERT INTO tn_offers(id,client,seller,data,client_created,seller_created) VALUES(?,?,?,?,?,?)",
            (
                report["id"],
                u["id"],
                s["freelancer_id"],
                json.dumps(packet),
                identity(u["id"]),
                identity(s["freelancer_id"]),
            ),
        )
    return packet


@app.get("/api/freelance/inbox")
def inbox(request: Request):
    u = session(request)
    check(u, "Sign in first.")
    uid = u["id"]
    created = identity(uid)
    rows = sql(
        """SELECT * FROM tn_offers WHERE (client=? AND client_created=?)
                OR (seller=? AND seller_created=?) ORDER BY rowid DESC LIMIT 50""",
        (uid, created, uid, created),
    )
    return [
        dict(
            packet=json.loads(x["data"]),
            role="client" if x["client"] == uid else "seller",
            seller=bool(x["seller_ok"]),
            client=bool(x["client_ok"]),
        )
        for x in rows
    ]


@app.post("/api/freelance/approve/{rid}")
def approve(rid: str, request: Request):
    u = session(request)
    check(u, "Sign in first.")
    uid = u["id"]
    row = sql("SELECT * FROM tn_offers WHERE id=?", (rid,))
    check(row, "Proposal unavailable.", 404)
    row = row[0]
    role = "client" if row["client"] == uid else "seller"
    check(
        row[role] == uid and row[role + "_created"] == identity(uid),
        "This proposal belongs to another account.",
    )
    sql(f"UPDATE tn_offers SET {role}_ok=1 WHERE id=?", (rid,))
    return {"ok": True}


if integrated:
    # Serve a transcript-only version from memory. Original files stay intact.
    def page(name):
        return (STATIC / name).read_text(encoding="utf-8")

    html = re.sub(
        r'<div class="arena-wrap">.*?(?=<p class="hint" id="strategyNote")',
        "",
        page("marketplace.html"),
        flags=re.S,
    )
    html = html.replace('href="/live">TruNego Arena', 'href="/quickmatch">QuickMatch')
    html = html.replace("Live Negotiation Arena", "Negotiation transcript").replace(
        "enter the arena", "start"
    )
    js = re.sub(
        r"function syncRoboticArena.*?(?=function showView)",
        "",
        page("marketplace.js"),
        flags=re.S,
    )
    js = re.sub(
        r'const frame = \$\("mktArena"\);.*?syncRoboticArena\(turns, null\);',
        "if (outcome && !finishing) { finishing=true; stopPolling(); await finalizeSync(); return; }",
        js,
        flags=re.S,
    )
    js = js.replace("Waiting for arena", "Waiting for the other party").replace(
        '<button type="button" class="pill" data-detail=',
        '<a class="pill" href="/quickmatch?service=${s.id}">QuickMatch</a><button type="button" class="pill" data-detail=',
    )

    @app.get("/marketplace", include_in_schema=False)
    @app.get("/static/marketplace.html", include_in_schema=False)
    def market():
        return HTMLResponse(html)

    @app.get("/static/marketplace.js", include_in_schema=False)
    def script():
        return Response(js, media_type="text/javascript")

    @app.get("/static/arena.html", include_in_schema=False)
    def removed():
        return Response(status_code=410)

    @app.get("/static/app.js", include_in_schema=False)
    def live_script():
        script = re.sub(
            r"const arenaReady = .*?(?=function frontArena)",
            "const arenaReady = Promise.resolve(false);\n",
            page("app.js"),
            flags=re.S,
        )
        script = script.replace("frame.contentWindow.liveReset();", "show('sNego');")
        script = re.sub(
            r"frontArena\(true\);\s*frame.contentWindow.liveSummary[^;]+;",
            "show('sReport');",
            script,
        )
        return Response(script, media_type="text/javascript")

    @app.get("/account", include_in_schema=False)
    @app.get("/live", include_in_schema=False)
    @app.get("/static/index.html", include_in_schema=False)
    def transcript():
        return HTMLResponse(
            re.sub(
                r'<iframe id="stageView".*?</iframe>',
                '<div hidden id="stageView"></div>',
                page("index.html"),
                flags=re.S,
            )
        )

    app.mount("/", original)
