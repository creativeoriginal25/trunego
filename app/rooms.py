"""Two-device negotiation rooms.

The paying side ("buyer": buyer / tenant / brand / sponsor / client) and the paid side
("seller": seller / landlord / creator / student club / startup) each use their OWN device.

  1. Device A creates a room (use case, item, listed price, terms to agree) and gets a code.
  2. Device B joins with the code and gets the other side.
  3. Each player privately fills in a brief: what they want, opening offer, ideal outcome,
     walk-away limit, flex they'd consider with approval, priorities and conditions, what
     they want for each term, and who negotiates ("ai" agent or "human" = themselves).
  4. When both are ready the server runs the LangGraph negotiation in a background thread.
     Both players watch it live and can at any time:
       - pause / resume it, or stop it
       - send their own agent an instruction or update their brief
       - approve / decline / counter when their agent wants to accept, or when the
         other side offers something just past their limit (inside their flex)
     Every wait is a LangGraph interrupt() that the room resumes with Command(resume=...).

Privacy: every player has a secret token. A player's view never contains the other side's
brief, limit, persona, blocked drafts, LLM notices, instructions or approvals. Only the final
fairness report shows both limits and briefs, because ZOPA and fairness need them.

Clients poll GET /api/rooms/{code} for new events (simple and robust on any LAN).
"""
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Iterator, Optional

from . import agreement as agreement_doc
from . import config, graph, store
from .llm import resolve_provider
from .personas import PERSONAS
from .templates import template

ROLES = ("buyer", "seller")
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L to avoid typos
ROOM_TTL_SECONDS = 3 * 60 * 60
AWAY_AFTER_SECONDS = 20  # no sign of a player's page for this long: tell the other side
GONE_AFTER_SECONDS = 120  # ... and if the game is waiting for them this long, end it


class RoomError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def other(role: str) -> str:
    return "seller" if role == "buyer" else "buyer"


def money(x: float) -> str:
    return f"₹{x:,.0f}"


@dataclass
class Side:
    token: Optional[str] = None  # None = nobody has taken this side yet
    mode: str = "ai"  # "ai" | "human"
    limit: Optional[float] = None
    persona: str = "friendly"
    brief: dict = field(default_factory=dict)  # SideBrief as a dict (private)
    ready: bool = False
    seen: float = 0.0  # last time this player's page called the server (0 = they left)
    user_id: Optional[int] = None  # signed-in account, if any: the room is saved to their history
    docs: list = field(default_factory=list)  # uploaded documents: [{name, chars, text}] (private)

    @property
    def joined(self) -> bool:
        return self.token is not None


@dataclass
class Room:
    code: str
    item: str
    max_rounds: int
    provider: Optional[str]
    strategy: str
    demo_guardrails: bool
    template: str = "olx"
    labels: dict = field(default_factory=lambda: {"buyer": "Buyer", "seller": "Seller"})
    price_label: str = "Price"
    list_price: Optional[float] = None
    terms: list = field(default_factory=list)
    sides: dict = field(default_factory=lambda: {r: Side() for r in ROLES})
    status: str = "lobby"  # lobby | running | finished | error
    events: list = field(default_factory=list)  # raw graph + control events, filtered per viewer
    waiting: Optional[dict] = None  # the interrupt the graph is paused on: {kind, role, payload}
    busy: bool = False  # the graph is computing (AI drafting / evaluating)
    turn_at: float = 0.0  # when the last turn was shown, to keep turns TURN_PACE_SECONDS apart
    thread_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    lock: threading.Lock = field(default_factory=threading.Lock)
    touched: float = field(default_factory=time.time)
    agreement: Optional[dict] = None  # the written agreement after a deal, with signatures

    def role_of(self, token: Optional[str]) -> str:
        for role, side in self.sides.items():
            if token and side.token and secrets.compare_digest(side.token, token):
                side.seen = time.time()
                return role
        raise RoomError(403, "You are not a player in this room")

    @property
    def control(self) -> graph.Control:
        return graph.control(self.thread_id)

    def label(self, role: str) -> str:
        return self.labels.get(role, role)


ROOMS: dict[str, Room] = {}
_ROOMS_LOCK = threading.Lock()


# ------------------------------------------------------------- helpers ---
def _new_code() -> str:
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        if code not in ROOMS:
            return code


def _purge_old() -> None:
    now = time.time()
    for code in [c for c, r in ROOMS.items() if now - r.touched > ROOM_TTL_SECONDS]:
        room = ROOMS.pop(code, None)
        if room:
            graph.CONTROLS.pop(room.thread_id, None)


def get_room(code: str) -> Room:
    room = ROOMS.get(code.strip().upper())
    if room is None:
        raise RoomError(404, "No room with that code. Check the code or create a new room.")
    room.touched = time.time()
    return room


def _record(room: Room, report: Optional[dict] = None) -> None:
    """Save the room to each signed-in player's history (never breaks the game if it fails)."""
    info = {"item": room.item, "template": room.template, "labels": room.labels,
            "price_label": room.price_label, "status": room.status}
    if report is not None:
        info.update(outcome=report.get("outcome"), final_price=report.get("final_price"), report=report)
    if room.agreement is not None:
        info["agreement"] = room.agreement
    for role, side in room.sides.items():
        if side.user_id and side.token:
            try:
                store.save_negotiation(side.user_id, room.code, role, side.token, info)
            except Exception:
                pass


def _report_of(room: Room) -> Optional[dict]:
    for ev in reversed(room.events):
        if ev["type"] == "report":
            return ev["report"]
    return None


def _graph_config(room: Room) -> dict:
    b, s = room.sides["buyer"], room.sides["seller"]
    return {
        "item": room.item,
        "buyer_limit": b.limit,
        "seller_limit": s.limit,
        "buyer_persona": b.persona,
        "seller_persona": s.persona,
        "max_rounds": room.max_rounds,
        "provider": room.provider,
        "strategy": room.strategy,
        "demo_guardrails": room.demo_guardrails,
        "human_buyer": b.mode == "human",
        "human_seller": s.mode == "human",
        "seed": 7,
        "template": room.template,
        "labels": room.labels,
        "price_label": room.price_label,
        "list_price": room.list_price,
        "terms": room.terms,
        "buyer_brief": {**b.brief, "documents": b.docs},
        "seller_brief": {**s.brief, "documents": s.docs},
    }


_WAIT_KIND = {"your_turn": "move", "approve": "approve", "paused": "paused"}


def _pace(room: Room) -> None:
    """Keep the last turn on screen for TURN_PACE_SECONDS (not holding the lock: players can act)."""
    while not room.control.stop_by:
        left = room.turn_at + config.TURN_PACE_SECONDS - time.time()
        if left <= 0:
            return
        time.sleep(min(left, 0.2))


def _pump(room: Room, events: Iterator[dict]) -> None:
    """Run the graph in a background thread and store its events in the room."""
    try:
        mock = resolve_provider(room.provider) == "mock"
        for ev in events:
            if ev["type"] == "report" and ev["report"].get("outcome") == "deal":
                r = ev["report"]  # built before taking the lock: the AI may write the summary
                room.agreement = agreement_doc.build(room.code, room.item, room.labels, room.price_label,
                                                     r["final_price"], r.get("agreed_terms") or {}, room.provider)
            if ev["type"] == "turn" and not ev["entry"].get("human"):
                _pace(room)  # the time the LLM took counts, so a slow turn gets no extra wait
            with room.lock:
                if ev["type"] == "turn":
                    room.turn_at = time.time()
                kind = _WAIT_KIND.get(ev["type"])
                if kind:
                    room.waiting = {"kind": kind, "role": ev.get("by") or ev["role"], "payload": ev,
                                    "since": time.time()}
                if ev["type"] == "report":
                    room.status = "finished"
                room.events.append(ev)
                if ev["type"] == "report":
                    _record(room, ev["report"])
            if ev["type"] == "turn" and mock:
                _pace(room)  # mock answers at once: wait first, so Pause still acts on the next turn
    except Exception as e:  # show the problem to both players instead of hanging
        with room.lock:
            room.events.append({"type": "error", "detail": f"{type(e).__name__}: {e}"})
            room.status = "error"
    finally:
        with room.lock:
            room.busy = False


def _run_in_background(room: Room, events: Iterator[dict]) -> None:
    room.busy = True
    threading.Thread(target=_pump, args=(room, events), daemon=True).start()


def _resume(room: Room, value: dict) -> None:
    room.waiting = None
    _run_in_background(room, graph.resume(room.thread_id, value))


def _require_running(room: Room) -> None:
    if room.status != "running":
        raise RoomError(409, "The negotiation is not running")


def _check_price(room: Room, role: str, price: Optional[float], flex: float = 0.0) -> None:
    """The limit guardrail for prices a PERSON chooses (a human player, or an owner's counter).
    People may go past their limit only inside the flex they set themselves."""
    if price is None:
        return
    side = room.sides[role]
    if role == "buyer" and room.list_price and price > room.list_price:
        raise RoomError(422, f"That is above the listed {room.price_label.lower()} ({money(room.list_price)}).")
    if (role == "buyer" and price > side.limit + flex) or (role == "seller" and price < side.limit - flex):
        word = "above your secret max" if role == "buyer" else "below your secret min"
        extra = " plus your flex" if flex else ""
        raise RoomError(422, f"That price is {word}{extra}. Choose another price, update your brief, or walk away.")


# ------------------------------------------------------------- actions ---
def create_room(role: str, item: str, max_rounds: int, provider: Optional[str], strategy: str,
                demo_guardrails: bool, template_key: str = "olx", price_label: Optional[str] = None,
                list_price: Optional[float] = None, terms: Optional[list] = None,
                labels: Optional[dict] = None, user_id: Optional[int] = None) -> tuple[Room, str]:
    t = template(template_key)
    with _ROOMS_LOCK:
        _purge_old()
        room = Room(code=_new_code(), item=item, max_rounds=max_rounds, provider=provider,
                    strategy=strategy, demo_guardrails=demo_guardrails, template=template_key,
                    labels={**t["labels"], **(labels or {})}, price_label=price_label or t["price_label"],
                    list_price=list_price, terms=list(terms if terms is not None else t["terms"]))
        token = secrets.token_urlsafe(24)
        room.sides[role].token = token
        room.sides[role].user_id = user_id
        ROOMS[room.code] = room
    _record(room)
    return room, token


def join_room(code: str, user_id: Optional[int] = None, expected_role: Optional[str] = None) -> tuple[Room, str, str]:
    room = get_room(code)
    with room.lock:
        if expected_role is not None:
            if expected_role not in ROLES:
                raise RoomError(422, "Invalid room role")
            if room.sides[expected_role].joined:
                raise RoomError(409, f"The {expected_role} side is already taken")
            role = expected_role
        else:
            free = [r for r in ROLES if not room.sides[r].joined]
            if not free:
                raise RoomError(409, "This room already has both sides")
            role = free[0]
        token = secrets.token_urlsafe(24)
        room.sides[role].token = token
        room.sides[role].user_id = user_id
        _record(room)
    return room, role, token


def claim(room: Room, token: str, user_id: int) -> None:
    """A player signed in after entering the room: save it to their history too."""
    role = room.role_of(token)
    with room.lock:
        if room.sides[role].user_id != user_id:
            room.sides[role].user_id = user_id
            _record(room, _report_of(room))


MAX_DOCS = 3


def add_document(room: Room, token: str, name: str, text: str) -> list:
    """Give your own agent a document (contract, proposal, earlier agreement). Lobby only."""
    role = room.role_of(token)
    with room.lock:
        if room.status != "lobby":
            raise RoomError(409, "Documents can only be added before the negotiation starts")
        side = room.sides[role]
        if len(side.docs) >= MAX_DOCS:
            raise RoomError(422, f"Up to {MAX_DOCS} documents per side. Remove one first.")
        side.docs.append({"name": name[:120], "chars": len(text), "text": text[:8000]})
        return _doc_list(side)


def remove_document(room: Room, token: str, index: int) -> list:
    role = room.role_of(token)
    with room.lock:
        if room.status != "lobby":
            raise RoomError(409, "The negotiation has already started")
        side = room.sides[role]
        if not 0 <= index < len(side.docs):
            raise RoomError(404, "No such document")
        side.docs.pop(index)
        return _doc_list(side)


def _doc_list(side: Side) -> list:
    return [{"name": d["name"], "chars": d["chars"]} for d in side.docs]


def sign_agreement(room: Room, token: str, name: str) -> dict:
    role = room.role_of(token)
    with room.lock:
        if room.agreement is None:
            raise RoomError(409, "There is no agreement to sign. Agreements are made after a deal.")
        try:
            room.agreement = agreement_doc.sign(room.agreement, role, name)
        except ValueError as e:
            raise RoomError(422, str(e))
        _record(room, _report_of(room))
        return room.agreement


def agreement_for(room: Room, token: str) -> dict:
    room.role_of(token)
    if room.agreement is None:
        raise RoomError(404, "There is no agreement for this room")
    return room.agreement


def _validate_brief(room: Room, role: str, limit: float, brief: dict) -> dict:
    """Check the private brief makes sense and keep only this room's terms."""
    opening, target = brief.get("opening"), brief.get("target")
    lp, word = room.list_price, room.price_label.lower()
    if role == "buyer":
        if opening and opening > limit:
            raise RoomError(422, "Your opening offer is above your walk-away max.")
        if target and target > limit:
            raise RoomError(422, "Your ideal price is above your walk-away max.")
        if opening and target and opening > target:
            raise RoomError(422, "Your opening offer should be at or below your ideal price.")
        if lp and opening and opening > lp:
            raise RoomError(422, f"Your opening offer is above the listed {word}.")
    else:
        if lp and limit > lp:
            raise RoomError(422, f"Your walk-away min is above your own listed {word} ({money(lp)}).")
        if opening and opening < limit:
            raise RoomError(422, "Your opening ask is below your walk-away min.")
        if target and target < limit:
            raise RoomError(422, "Your ideal price is below your walk-away min.")
        if opening and target and opening < target:
            raise RoomError(422, "Your opening ask should be at or above your ideal price.")
        if lp and opening and opening > lp:
            raise RoomError(422, f"Your opening ask is above your own listed {word}.")
    canon = {t.lower(): t for t in room.terms}
    terms = {canon[k.lower()]: v for k, v in (brief.get("terms") or {}).items() if k.lower() in canon}
    return {**brief, "terms": terms, "notes": []}


def setup_side(room: Room, token: str, mode: str, limit: float, persona: str, ready: bool,
               brief: Optional[dict] = None) -> None:
    role = room.role_of(token)
    with room.lock:
        if room.status != "lobby":
            raise RoomError(409, "The negotiation has already started")
        if persona not in PERSONAS:
            raise RoomError(422, "Unknown persona")
        side = room.sides[role]
        side.brief = _validate_brief(room, role, float(limit), brief or {})
        side.mode, side.limit, side.persona, side.ready = mode, float(limit), persona, ready
        both_ready = all(room.sides[r].joined and room.sides[r].ready for r in ROLES)
        if both_ready:
            room.status = "running"
            room.events.append({"type": "started"})
            _record(room)
            _, events = graph.start(_graph_config(room), room.thread_id)
            _run_in_background(room, events)


def human_move(room: Room, token: str, move: dict) -> None:
    role = room.role_of(token)
    with room.lock:
        _require_running(room)
        w = room.waiting
        if room.busy or not w or w["kind"] != "move" or w["role"] != role:
            raise RoomError(409, "It is not your turn yet")
        state = graph.get_state(room.thread_id)
        opp = state["offers"].get(other(role))
        if move["action"] == "accept" and opp is None:
            raise RoomError(422, "There is no offer to accept yet")
        if move["action"] != "walk_away":
            price = opp if move["action"] == "accept" else move.get("offer")
            _check_price(room, role, price, float(room.sides[role].brief.get("flex") or 0))
        _resume(room, move)


def decide(room: Room, token: str, decision: str, move: Optional[dict] = None) -> None:
    """The owner answers their agent's approval request: approve / decline / counter."""
    role = room.role_of(token)
    with room.lock:
        _require_running(room)
        w = room.waiting
        if room.busy or not w or w["kind"] != "approve" or w["role"] != role:
            raise RoomError(409, "Your agent is not waiting for your approval")
        if decision == "counter":
            if not move or move.get("action") != "offer" or not move.get("offer"):
                raise RoomError(422, "Type the price you want to counter with")
            _check_price(room, role, move["offer"], float(room.sides[role].brief.get("flex") or 0))
        _resume(room, {"decision": decision, "move": move})


def pause(room: Room, token: str) -> None:
    role = room.role_of(token)
    with room.lock:
        _require_running(room)
        ctl = room.control
        if ctl.pause_by or (room.waiting and room.waiting["kind"] == "paused"):
            raise RoomError(409, "The negotiation is already paused")
        ctl.pause_by = role
        room.events.append({"type": "control", "what": "pause", "role": role})


def resume_room(room: Room, token: str) -> None:
    role = room.role_of(token)
    with room.lock:
        _require_running(room)
        ctl, w = room.control, room.waiting
        if w and w["kind"] == "paused":
            if w["role"] != role:
                raise RoomError(403, f"Only the {room.label(w['role'])} can resume, because they paused it")
            room.events.append({"type": "control", "what": "resume", "role": role})
            _resume(room, {"resume": True})
        elif ctl.pause_by:  # the pause hasn't taken effect yet: just cancel it
            if ctl.pause_by != role:
                raise RoomError(403, f"Only the {room.label(ctl.pause_by)} can resume, because they paused it")
            ctl.pause_by = None
            room.events.append({"type": "control", "what": "resume", "role": role})
        else:
            raise RoomError(409, "The negotiation is not paused")


def stop(room: Room, token: str) -> None:
    role = room.role_of(token)
    with room.lock:
        _require_running(room)
        _end(room, role, "stop")


def _end(room: Room, role: str, what: str) -> None:
    """End a running negotiation without a deal (call with the lock held). what: stop | leave | lost"""
    if room.control.stop_by:
        return
    room.control.stop_by = role
    room.events.append({"type": "control", "what": what, "role": role})
    if not room.busy and room.waiting:  # the graph is waiting on someone: wake it to stop
        _resume(room, {"stop": True, "by": role})


def leave(room: Room, token: str) -> None:
    """A player pressed Exit. A running negotiation ends for both; a lobby stays open for them to return."""
    role = room.role_of(token)
    with room.lock:
        room.sides[role].seen = 0.0
        if room.status == "running":
            _end(room, role, "leave")


def _end_if_gone(room: Room, role: str) -> None:
    """The game needs this player, but their page has been closed or offline for too long."""
    w = room.waiting
    if room.status == "running" and not room.busy and w and w["role"] == role:
        if time.time() - max(room.sides[role].seen, w["since"]) > GONE_AFTER_SECONDS:
            _end(room, role, "lost")


_UPDATABLE = ("limit", "goal", "opening", "target", "priorities", "flex", "approve_deals", "terms")


def instruct(room: Room, token: str, note: Optional[str] = None, changes: Optional[dict] = None) -> None:
    """Send your own agent an instruction and/or update your brief while it negotiates.
    Applied before your agent's next turn. The other side is never told."""
    role = room.role_of(token)
    with room.lock:
        _require_running(room)
        side = room.sides[role]
        upd: dict = {"role": role}
        changes = {k: v for k, v in (changes or {}).items() if k in _UPDATABLE and v is not None}
        if changes:
            limit = float(changes.get("limit") or side.limit)
            merged = _validate_brief(room, role, limit, {**side.brief, **changes})
            merged["notes"] = side.brief.get("notes", [])
            side.limit, side.brief = limit, merged
            upd.update({k: (merged[k] if k != "limit" else limit) for k in changes})
        if note:
            note = note.strip()[:300]
            side.brief.setdefault("notes", []).append(note)
            upd["note"] = note
        if len(upd) == 1:
            raise RoomError(422, "Nothing to send")
        with room.control.lock:
            room.control.updates.append(upd)
        room.events.append({"type": "control", "what": "instruct", "role": role,
                            "note": upd.get("note"), "changed": sorted(changes)})


# ---------------------------------------------------------------- view ---
def _visible(ev: dict, viewer: str) -> Optional[dict]:
    """What one player is allowed to see of a raw event."""
    t = ev["type"]
    if t in ("blocked", "notice", "decision"):  # private to the side they belong to
        return ev if ev.get("role") == viewer else None
    if t == "your_turn":
        return ev if ev["role"] == viewer else {"type": "waiting", "role": ev["role"], "round": ev["round"]}
    if t == "approve":
        return ev if ev["role"] == viewer else {"type": "waiting_owner", "role": ev["role"], "round": ev["round"]}
    if t == "control" and ev["what"] == "instruct":
        return ev if ev["role"] == viewer else None
    return ev  # started, turn, paused, stopped, control pause/resume/stop, report, error


def view(room: Room, token: str, since: int = 0) -> dict:
    role = room.role_of(token)
    with room.lock:
        me, them = room.sides[role], room.sides[other(role)]
        _end_if_gone(room, other(role))
        events = []
        for seq in range(max(since, 0), len(room.events)):
            ev = _visible(room.events[seq], role)
            if ev is not None:
                events.append({"seq": seq, **ev})
        w, ctl = room.waiting, room.control
        idle = not room.busy
        return {
            "code": room.code,
            "item": room.item,
            "max_rounds": room.max_rounds,
            "provider": room.provider,
            "strategy": room.strategy,
            "demo_guardrails": room.demo_guardrails,
            "template": room.template,
            "labels": room.labels,
            "price_label": room.price_label,
            "list_price": room.list_price,
            "terms": room.terms,
            "status": room.status,
            "busy": room.busy,
            "your_turn": bool(idle and w and w["kind"] == "move" and w["role"] == role),
            "approval": w["payload"] if idle and w and w["kind"] == "approve" and w["role"] == role else None,
            "paused_by": w["role"] if w and w["kind"] == "paused" else None,
            "pause_requested_by": ctl.pause_by if not (w and w["kind"] == "paused") else None,
            "stop_requested_by": ctl.stop_by,
            "you": {"role": role, "mode": me.mode, "limit": me.limit, "persona": me.persona,
                    "brief": me.brief, "ready": me.ready, "documents": _doc_list(me), "saved": bool(me.user_id)},
            "other": {"role": other(role), "joined": them.joined, "ready": them.ready,
                      "mode": them.mode if them.ready else None,
                      "away": them.joined and time.time() - them.seen > AWAY_AFTER_SECONDS},
            "events": events,
            "next": len(room.events),
            "agreement": room.agreement,
        }
