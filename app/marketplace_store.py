"""SQLite persistence for the TruWork freelance marketplace.

Extends TruNego's existing SQLite database (via store._db() and store._lock)
without modifying or deleting existing user accounts or negotiation history.
"""
import json
import secrets
import time
from typing import Optional

from . import store

CATEGORIES = {
    "web-dev": "Web Development",
    "ui-ux": "UI/UX Design",
    "app-dev": "App Development",
    "graphic-design": "Graphic Design",
    "video-editing": "Video Editing",
    "digital-marketing": "Digital Marketing",
}

_MARKETPLACE_SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL DEFAULT 'client',
  headline TEXT NOT NULL DEFAULT '',
  bio TEXT NOT NULL DEFAULT '',
  skills TEXT NOT NULL DEFAULT '[]',
  hourly_rate REAL,
  location TEXT NOT NULL DEFAULT '',
  portfolio_url TEXT NOT NULL DEFAULT '',
  updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS services (
  id INTEGER PRIMARY KEY,
  freelancer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  description TEXT NOT NULL,
  base_price REAL NOT NULL,
  delivery_days INTEGER NOT NULL,
  revisions INTEGER NOT NULL DEFAULT 2,
  support_days INTEGER NOT NULL DEFAULT 7,
  deliverables TEXT NOT NULL DEFAULT '[]',
  thumbnail_url TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created REAL NOT NULL,
  updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  service_id INTEGER NOT NULL REFERENCES services(id),
  client_id INTEGER NOT NULL REFERENCES users(id),
  freelancer_id INTEGER NOT NULL REFERENCES users(id),
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  room_code TEXT,
  client_room_token TEXT,
  freelancer_room_token TEXT,
  status TEXT NOT NULL DEFAULT 'negotiation_initiated',
  negotiation_outcome TEXT,
  agreed_price REAL,
  agreed_terms TEXT NOT NULL DEFAULT '{}',
  fairness_summary TEXT,
  client_deal_approved INTEGER NOT NULL DEFAULT 0,
  freelancer_deal_approved INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agreements (
  id INTEGER PRIMARY KEY,
  agreement_uid TEXT UNIQUE NOT NULL,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  version INTEGER NOT NULL DEFAULT 1,
  content_json TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending_signatures',
  created REAL NOT NULL,
  UNIQUE (project_id, version)
);

CREATE TABLE IF NOT EXISTS agreement_signatures (
  id INTEGER PRIMARY KEY,
  agreement_id INTEGER NOT NULL REFERENCES agreements(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  role TEXT NOT NULL,
  typed_name TEXT NOT NULL,
  consent INTEGER NOT NULL,
  signed_at REAL NOT NULL,
  agreement_version INTEGER NOT NULL,
  content_hash TEXT NOT NULL,
  UNIQUE (agreement_id, user_id)
);

CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  agreement_id INTEGER NOT NULL REFERENCES agreements(id),
  client_id INTEGER NOT NULL REFERENCES users(id),
  razorpay_order_id TEXT UNIQUE NOT NULL,
  razorpay_payment_id TEXT UNIQUE,
  amount_paise INTEGER NOT NULL,
  currency TEXT NOT NULL DEFAULT 'INR',
  status TEXT NOT NULL DEFAULT 'created',
  receipt_id TEXT NOT NULL,
  sandbox INTEGER NOT NULL DEFAULT 1,
  created REAL NOT NULL,
  updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_events (
  id INTEGER PRIMARY KEY,
  event_id TEXT UNIQUE,
  order_id TEXT,
  payment_id TEXT,
  event_type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
);
"""

_SEED_SERVICES = [
    ("Full-Stack React & FastAPI Web App", "web-dev",
     "Production-ready responsive web application with REST APIs, authentication, and clean deployment setup.",
     28000, 10, 3, 14, ["Responsive Frontend", "FastAPI Backend", "Database Setup", "Deployment Guide"]),
    ("SaaS Product UI/UX Design System", "ui-ux",
     "Complete Figma design system, interactive prototypes, and mobile/desktop responsive screens.",
     18000, 7, 3, 7, ["Wireframes", "High-Fidelity Screens", "Component Library", "Interactive Prototype"]),
    ("Cross-Platform Mobile App MVP", "app-dev",
     "Android & iOS mobile application MVP with smooth navigation, API integration, and store-ready build.",
     35000, 14, 2, 14, ["iOS & Android Build", "Auth & Push Setup", "API Integration", "Source Code"]),
    ("Brand Identity & Logo Pack", "graphic-design",
     "Memorable brand identity including custom logo variations, typography, color palette, and social kit.",
     9500, 5, 4, 7, ["Primary & Icon Logos", "Brand Guidelines PDF", "Social Media Kit", "Vector Source Files"]),
    ("YouTube & Reels High-Retention Edit", "video-editing",
     "Fast-paced storytelling edit with motion graphics, color grading, sound design, and captions.",
     6500, 4, 2, 5, ["4K Master Export", "Vertical Cutdowns", "Motion Captions", "Thumbnail Concept"]),
    ("Performance Marketing & SEO Sprint", "digital-marketing",
     "30-day growth sprint covering technical SEO audit, landing page copy, and Meta/Google ad creatives.",
     14000, 7, 2, 14, ["SEO Audit Report", "Ad Copy & Creatives", "Tracking Setup", "Weekly Analytics"]),
]


def init_schema() -> None:
    """Create marketplace tables if missing and seed initial showcase services."""
    with store._lock:
        db = store._db()
        db.executescript(_MARKETPLACE_SCHEMA)
        count = db.execute("SELECT COUNT(*) FROM services").fetchone()[0]
        if count == 0:
            now = time.time()
            demo_email = "studio.demo@truwork.local"
            row = db.execute("SELECT id FROM users WHERE email=?", (demo_email,)).fetchone()
            if not row:
                salt = secrets.token_hex(16)
                pw_hash = store._hash_pw(secrets.token_urlsafe(32), salt)
                cur = db.execute(
                    "INSERT INTO users (email, name, pw_hash, salt, created) VALUES (?,?,?,?,?)",
                    (demo_email, "Aarav Studio", pw_hash, salt, now),
                )
                fid = cur.lastrowid
            else:
                fid = row["id"]
            db.execute(
                "INSERT OR IGNORE INTO profiles (user_id, role, headline, bio, skills, hourly_rate, location, updated) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (fid, "freelancer", "Senior Full-Stack & Product Studio",
                 "Verified Hack Overflow showcase studio delivering web, mobile, design, and growth projects.",
                 json.dumps(["React", "FastAPI", "Figma", "Flutter", "SEO"]), 1500.0, "Hyderabad, India", now),
            )
            for title, cat, desc, price, days, revs, sup, deliv in _SEED_SERVICES:
                db.execute(
                    "INSERT INTO services (freelancer_id, title, category, description, base_price, "
                    "delivery_days, revisions, support_days, deliverables, created, updated) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (fid, title, cat, desc, price, days, revs, sup, json.dumps(deliv), now, now),
                )
        db.commit()


def _profile_dict(row) -> Optional[dict]:
    if not row:
        return None
    return {
        "user_id": row["user_id"],
        "role": row["role"],
        "headline": row["headline"],
        "bio": row["bio"],
        "skills": json.loads(row["skills"] or "[]"),
        "hourly_rate": row["hourly_rate"],
        "location": row["location"],
        "portfolio_url": row["portfolio_url"],
        "updated": row["updated"],
    }


def get_profile(user_id: int) -> dict:
    init_schema()
    with store._lock:
        db = store._db()
        row = db.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            now = time.time()
            db.execute("INSERT OR IGNORE INTO profiles (user_id, role, updated) VALUES (?,?,?)",
                       (user_id, "client", now))
            db.commit()
            row = db.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,)).fetchone()
        return _profile_dict(row)


def upsert_profile(user_id: int, role: str, headline: str = "", bio: str = "",
                   skills: Optional[list[str]] = None, hourly_rate: Optional[float] = None,
                   location: str = "", portfolio_url: str = "") -> dict:
    init_schema()
    now = time.time()
    clean_skills = [str(s).strip()[:40] for s in (skills or []) if str(s).strip()][:12]
    with store._lock:
        db = store._db()
        db.execute(
            "INSERT INTO profiles (user_id, role, headline, bio, skills, hourly_rate, location, portfolio_url, updated) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET role=excluded.role, headline=excluded.headline, "
            "bio=excluded.bio, skills=excluded.skills, hourly_rate=excluded.hourly_rate, "
            "location=excluded.location, portfolio_url=excluded.portfolio_url, updated=excluded.updated",
            (user_id, role, headline.strip()[:120], bio.strip()[:800], json.dumps(clean_skills),
             hourly_rate, location.strip()[:80], portfolio_url.strip()[:200], now),
        )
        db.commit()
    return get_profile(user_id)


def get_user_basic(user_id: int) -> Optional[dict]:
    with store._lock:
        row = store._db().execute("SELECT id, email, name FROM users WHERE id=?", (user_id,)).fetchone()
        return {"id": row["id"], "email": row["email"], "name": row["name"]} if row else None


def _service_dict(row) -> dict:
    return {
        "id": row["id"],
        "freelancer_id": row["freelancer_id"],
        "freelancer_name": row["freelancer_name"],
        "freelancer_headline": row["freelancer_headline"] or "",
        "title": row["title"],
        "category": row["category"],
        "category_label": CATEGORIES.get(row["category"], row["category"]),
        "description": row["description"],
        "base_price": row["base_price"],
        "delivery_days": row["delivery_days"],
        "revisions": row["revisions"],
        "support_days": row["support_days"],
        "deliverables": json.loads(row["deliverables"] or "[]"),
        "thumbnail_url": row["thumbnail_url"],
        "active": bool(row["active"]),
        "created": row["created"],
        "updated": row["updated"],
    }


def list_services(category: Optional[str] = None, query: Optional[str] = None,
                  freelancer_id: Optional[int] = None) -> list[dict]:
    init_schema()
    sql = (
        "SELECT s.*, u.name AS freelancer_name, p.headline AS freelancer_headline "
        "FROM services s "
        "JOIN users u ON u.id = s.freelancer_id "
        "LEFT JOIN profiles p ON p.user_id = s.freelancer_id "
        "WHERE s.active = 1"
    )
    params: list = []
    if category and category in CATEGORIES:
        sql += " AND s.category = ?"
        params.append(category)
    if freelancer_id is not None:
        sql += " AND s.freelancer_id = ?"
        params.append(freelancer_id)
    if query and query.strip():
        q = f"%{query.strip().lower()}%"
        sql += " AND (LOWER(s.title) LIKE ? OR LOWER(s.description) LIKE ? OR LOWER(u.name) LIKE ?)"
        params.extend([q, q, q])
    sql += " ORDER BY s.id DESC"
    with store._lock:
        rows = store._db().execute(sql, params).fetchall()
    return [_service_dict(r) for r in rows]


def get_service(service_id: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        row = store._db().execute(
            "SELECT s.*, u.name AS freelancer_name, p.headline AS freelancer_headline "
            "FROM services s JOIN users u ON u.id = s.freelancer_id "
            "LEFT JOIN profiles p ON p.user_id = s.freelancer_id WHERE s.id = ?",
            (service_id,),
        ).fetchone()
    return _service_dict(row) if row else None


def create_service(freelancer_id: int, data: dict) -> dict:
    init_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        cur = db.execute(
            "INSERT INTO services (freelancer_id, title, category, description, base_price, "
            "delivery_days, revisions, support_days, deliverables, thumbnail_url, created, updated) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (freelancer_id, data["title"], data["category"], data["description"], data["base_price"],
             data["delivery_days"], data.get("revisions", 2), data.get("support_days", 7),
             json.dumps(data.get("deliverables") or []), data.get("thumbnail_url") or "", now, now),
        )
        db.commit()
        sid = cur.lastrowid
    return get_service(sid)


def deactivate_service(service_id: int, freelancer_id: int) -> bool:
    with store._lock:
        db = store._db()
        cur = db.execute("UPDATE services SET active=0, updated=? WHERE id=? AND freelancer_id=?",
                         (time.time(), service_id, freelancer_id))
        db.commit()
        return cur.rowcount > 0


# ------------------------------------------------------------ projects ---
def create_project(service_id: int, client_id: int, freelancer_id: int, title: str,
                   description: str, room_code: str, client_token: str) -> dict:
    init_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        cur = db.execute(
            "INSERT INTO projects (service_id, client_id, freelancer_id, title, description, "
            "room_code, client_room_token, status, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (service_id, client_id, freelancer_id, title, description, room_code, client_token,
             "negotiation_initiated", now, now),
        )
        db.commit()
        pid = cur.lastrowid
    return get_project(pid)


def _project_dict(row) -> dict:
    return {
        "id": row["id"],
        "service_id": row["service_id"],
        "client_id": row["client_id"],
        "freelancer_id": row["freelancer_id"],
        "client_name": row["client_name"],
        "freelancer_name": row["freelancer_name"],
        "title": row["title"],
        "description": row["description"],
        "room_code": row["room_code"],
        "client_room_token": row["client_room_token"],
        "freelancer_room_token": row["freelancer_room_token"],
        "status": row["status"],
        "negotiation_outcome": row["negotiation_outcome"],
        "agreed_price": row["agreed_price"],
        "agreed_terms": json.loads(row["agreed_terms"] or "{}"),
        "fairness_summary": json.loads(row["fairness_summary"]) if row["fairness_summary"] else None,
        "client_deal_approved": bool(row["client_deal_approved"]),
        "freelancer_deal_approved": bool(row["freelancer_deal_approved"]),
        "created": row["created"],
        "updated": row["updated"],
    }


def get_project(project_id: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        row = store._db().execute(
            "SELECT p.*, cu.name AS client_name, fu.name AS freelancer_name "
            "FROM projects p "
            "JOIN users cu ON cu.id = p.client_id "
            "JOIN users fu ON fu.id = p.freelancer_id "
            "WHERE p.id = ?",
            (project_id,),
        ).fetchone()
    return _project_dict(row) if row else None


def list_projects_for_user(user_id: int) -> list[dict]:
    init_schema()
    with store._lock:
        rows = store._db().execute(
            "SELECT p.*, cu.name AS client_name, fu.name AS freelancer_name "
            "FROM projects p "
            "JOIN users cu ON cu.id = p.client_id "
            "JOIN users fu ON fu.id = p.freelancer_id "
            "WHERE p.client_id = ? OR p.freelancer_id = ? ORDER BY p.updated DESC",
            (user_id, user_id),
        ).fetchall()
    return [_project_dict(r) for r in rows]


def update_project(project_id: int, **fields) -> Optional[dict]:
    allowed = {
        "freelancer_room_token", "status", "negotiation_outcome", "agreed_price",
        "agreed_terms", "fairness_summary", "client_deal_approved", "freelancer_deal_approved",
    }
    cols = {k: v for k, v in fields.items() if k in allowed}
    for k in ("agreed_terms", "fairness_summary"):
        if k in cols and cols[k] is not None and not isinstance(cols[k], str):
            cols[k] = json.dumps(cols[k], default=str)
    if not cols:
        return get_project(project_id)
    cols["updated"] = time.time()
    sets = ", ".join(f"{k}=?" for k in cols)
    with store._lock:
        db = store._db()
        db.execute(f"UPDATE projects SET {sets} WHERE id=?", (*cols.values(), project_id))
        db.commit()
    return get_project(project_id)


# ---------------------------------------------------------- agreements ---
def create_agreement(project_id: int, agreement_uid: str, version: int, content: dict, content_hash: str) -> dict:
    now = time.time()
    with store._lock:
        db = store._db()
        if version > 1:
            db.execute("UPDATE agreements SET status='superseded' WHERE project_id=? AND status='pending_signatures'",
                       (project_id,))
        cur = db.execute(
            "INSERT INTO agreements (agreement_uid, project_id, version, content_json, content_hash, status, created) "
            "VALUES (?,?,?,?,?,?,?)",
            (agreement_uid, project_id, version, json.dumps(content, ensure_ascii=False), content_hash,
             "pending_signatures", now),
        )
        db.commit()
        aid = cur.lastrowid
    return get_agreement_by_id(aid)


def _agreement_dict(row, sigs: list) -> dict:
    return {
        "id": row["id"],
        "agreement_uid": row["agreement_uid"],
        "project_id": row["project_id"],
        "version": row["version"],
        "content": json.loads(row["content_json"]),
        "content_hash": row["content_hash"],
        "status": row["status"],
        "created": row["created"],
        "signatures": [
            {
                "user_id": s["user_id"],
                "role": s["role"],
                "typed_name": s["typed_name"],
                "consent": bool(s["consent"]),
                "signed_at": s["signed_at"],
                "agreement_version": s["agreement_version"],
                "content_hash": s["content_hash"],
            }
            for s in sigs
        ],
    }


def get_agreement_by_id(agreement_id: int) -> Optional[dict]:
    with store._lock:
        db = store._db()
        row = db.execute("SELECT * FROM agreements WHERE id=?", (agreement_id,)).fetchone()
        if not row:
            return None
        sigs = db.execute("SELECT * FROM agreement_signatures WHERE agreement_id=? ORDER BY signed_at",
                          (agreement_id,)).fetchall()
    return _agreement_dict(row, sigs)


def get_latest_agreement(project_id: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        db = store._db()
        row = db.execute("SELECT * FROM agreements WHERE project_id=? ORDER BY version DESC LIMIT 1",
                         (project_id,)).fetchone()
        if not row:
            return None
        sigs = db.execute("SELECT * FROM agreement_signatures WHERE agreement_id=? ORDER BY signed_at",
                          (row["id"],)).fetchall()
    return _agreement_dict(row, sigs)


def add_agreement_signature(agreement_id: int, user_id: int, role: str, typed_name: str,
                            version: int, content_hash: str) -> dict:
    now = time.time()
    with store._lock:
        db = store._db()
        db.execute(
            "INSERT INTO agreement_signatures (agreement_id, user_id, role, typed_name, consent, "
            "signed_at, agreement_version, content_hash) VALUES (?,?,?,?,?,?,?,?)",
            (agreement_id, user_id, role, typed_name, 1, now, version, content_hash),
        )
        sig_count = db.execute("SELECT COUNT(*) FROM agreement_signatures WHERE agreement_id=?",
                               (agreement_id,)).fetchone()[0]
        if sig_count >= 2:
            db.execute("UPDATE agreements SET status='signed' WHERE id=?", (agreement_id,))
        db.commit()
    return get_agreement_by_id(agreement_id)


# ------------------------------------------------------------ payments ---
def create_payment(project_id: int, agreement_id: int, client_id: int, order_id: str,
                   amount_paise: int, receipt_id: str, sandbox: bool = True) -> dict:
    now = time.time()
    with store._lock:
        db = store._db()
        cur = db.execute(
            "INSERT INTO payments (project_id, agreement_id, client_id, razorpay_order_id, "
            "amount_paise, currency, status, receipt_id, sandbox, created, updated) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (project_id, agreement_id, client_id, order_id, amount_paise, "INR", "created",
             receipt_id, 1 if sandbox else 0, now, now),
        )
        db.commit()
        pid = cur.lastrowid
    return get_payment_by_id(pid)


def _payment_dict(row) -> Optional[dict]:
    if not row:
        return None
    return {k: row[k] for k in (
        "id", "project_id", "agreement_id", "client_id", "razorpay_order_id",
        "razorpay_payment_id", "amount_paise", "currency", "status", "receipt_id",
        "created", "updated",
    )} | {"sandbox": bool(row["sandbox"])}


def get_payment_by_id(payment_row_id: int) -> Optional[dict]:
    with store._lock:
        row = store._db().execute("SELECT * FROM payments WHERE id=?", (payment_row_id,)).fetchone()
    return _payment_dict(row)


def get_payment_by_order(order_id: str) -> Optional[dict]:
    with store._lock:
        row = store._db().execute("SELECT * FROM payments WHERE razorpay_order_id=?", (order_id,)).fetchone()
    return _payment_dict(row)


def get_latest_payment_for_project(project_id: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        row = store._db().execute("SELECT * FROM payments WHERE project_id=? ORDER BY id DESC LIMIT 1",
                                  (project_id,)).fetchone()
    return _payment_dict(row)


def update_payment_status(order_id: str, status: str, payment_id: Optional[str] = None) -> Optional[dict]:
    now = time.time()
    with store._lock:
        db = store._db()
        if payment_id:
            db.execute("UPDATE payments SET status=?, razorpay_payment_id=?, updated=? WHERE razorpay_order_id=?",
                       (status, payment_id, now, order_id))
        else:
            db.execute("UPDATE payments SET status=?, updated=? WHERE razorpay_order_id=?",
                       (status, now, order_id))
        db.commit()
    return get_payment_by_order(order_id)


def record_payment_event(event_id: Optional[str], order_id: Optional[str], payment_id: Optional[str],
                         event_type: str, payload: str, verified: bool) -> bool:
    """Insert webhook/payment event; returns False if event_id already processed (idempotent)."""
    with store._lock:
        db = store._db()
        if event_id:
            exists = db.execute("SELECT 1 FROM payment_events WHERE event_id=?", (event_id,)).fetchone()
            if exists:
                return False
        db.execute(
            "INSERT INTO payment_events (event_id, order_id, payment_id, event_type, payload_json, verified, created) "
            "VALUES (?,?,?,?,?,?,?)",
            (event_id, order_id, payment_id, event_type, payload, 1 if verified else 0, time.time()),
        )
        db.commit()
    return True
