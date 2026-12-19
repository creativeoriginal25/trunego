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
  proposed_by_id INTEGER,
  proposed_by_role TEXT NOT NULL DEFAULT '',
  proposed_by_name TEXT NOT NULL DEFAULT '',
  previous_version INTEGER,
  client_approved INTEGER NOT NULL DEFAULT 1,
  freelancer_approved INTEGER NOT NULL DEFAULT 1,
  client_approved_at REAL,
  freelancer_approved_at REAL,
  rejection_reason TEXT NOT NULL DEFAULT '',
  diff_json TEXT NOT NULL DEFAULT '[]',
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

CREATE TABLE IF NOT EXISTS direct_conversations (
  id INTEGER PRIMARY KEY,
  client_id INTEGER NOT NULL REFERENCES users(id),
  freelancer_id INTEGER NOT NULL REFERENCES users(id),
  service_id INTEGER,
  project_id INTEGER,
  neg_id TEXT,
  title TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_direct_conv_client ON direct_conversations(client_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_direct_conv_freelancer ON direct_conversations(freelancer_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS direct_messages (
  id INTEGER PRIMARY KEY,
  conversation_id INTEGER NOT NULL REFERENCES direct_conversations(id) ON DELETE CASCADE,
  sender_id INTEGER NOT NULL REFERENCES users(id),
  message TEXT NOT NULL,
  created_at REAL NOT NULL,
  read_at REAL,
  client_message_id TEXT,
  UNIQUE (conversation_id, sender_id, client_message_id)
);
CREATE INDEX IF NOT EXISTS idx_direct_msg_conv ON direct_messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS user_notifications (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL,
  target_type TEXT NOT NULL DEFAULT '',
  target_id TEXT NOT NULL DEFAULT '',
  read_at REAL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_notifs_user ON user_notifications(user_id, read_at, id DESC);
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
        agr_cols = {r[1] for r in db.execute("PRAGMA table_info(agreements)").fetchall()}
        for col_def in (
            ("proposed_by_id", "INTEGER"),
            ("proposed_by_role", "TEXT NOT NULL DEFAULT ''"),
            ("proposed_by_name", "TEXT NOT NULL DEFAULT ''"),
            ("previous_version", "INTEGER"),
            ("client_approved", "INTEGER NOT NULL DEFAULT 1"),
            ("freelancer_approved", "INTEGER NOT NULL DEFAULT 1"),
            ("client_approved_at", "REAL"),
            ("freelancer_approved_at", "REAL"),
            ("rejection_reason", "TEXT NOT NULL DEFAULT ''"),
            ("diff_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if col_def[0] not in agr_cols:
                db.execute(f"ALTER TABLE agreements ADD COLUMN {col_def[0]} {col_def[1]}")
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
def create_agreement(
    project_id: int,
    agreement_uid: str,
    version: int,
    content: dict,
    content_hash: str,
    *,
    status: str = "pending_signatures",
    proposed_by_id: Optional[int] = None,
    proposed_by_role: str = "",
    proposed_by_name: str = "",
    previous_version: Optional[int] = None,
    client_approved: int = 1,
    freelancer_approved: int = 1,
    diff_fields: Optional[list] = None,
    expected_latest_version: Optional[int] = None,
) -> dict:
    now = time.time()
    c_app_at = now if client_approved else None
    f_app_at = now if freelancer_approved else None
    with store._lock:
        db = store._db()
        if expected_latest_version is not None:
            latest = db.execute(
                "SELECT version FROM agreements WHERE project_id=? ORDER BY version DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            if latest and int(latest["version"]) != int(expected_latest_version):
                raise ValueError("STALE_VERSION")
        if version > 1:
            db.execute(
                "UPDATE agreements SET status='superseded' WHERE project_id=? AND status IN ('pending_signatures', 'pending_approval')",
                (project_id,),
            )
        cur = db.execute(
            "INSERT INTO agreements (agreement_uid, project_id, version, content_json, content_hash, status, "
            "proposed_by_id, proposed_by_role, proposed_by_name, previous_version, "
            "client_approved, freelancer_approved, client_approved_at, freelancer_approved_at, diff_json, created) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                agreement_uid, project_id, version, json.dumps(content, ensure_ascii=False), content_hash,
                status, proposed_by_id, proposed_by_role, proposed_by_name, previous_version,
                client_approved, freelancer_approved, c_app_at, f_app_at,
                json.dumps(diff_fields or [], ensure_ascii=False), now,
            ),
        )
        db.commit()
        aid = cur.lastrowid
    return get_agreement_by_id(aid)


def _agreement_dict(row, sigs: list) -> dict:
    keys = row.keys()
    return {
        "id": row["id"],
        "agreement_uid": row["agreement_uid"],
        "project_id": row["project_id"],
        "version": row["version"],
        "content": json.loads(row["content_json"]),
        "content_hash": row["content_hash"],
        "status": row["status"],
        "proposed_by_id": row["proposed_by_id"] if "proposed_by_id" in keys else None,
        "proposed_by_role": row["proposed_by_role"] if "proposed_by_role" in keys else "",
        "proposed_by_name": row["proposed_by_name"] if "proposed_by_name" in keys else "",
        "previous_version": row["previous_version"] if "previous_version" in keys else None,
        "client_approved": bool(row["client_approved"]) if "client_approved" in keys else True,
        "freelancer_approved": bool(row["freelancer_approved"]) if "freelancer_approved" in keys else True,
        "client_approved_at": row["client_approved_at"] if "client_approved_at" in keys else None,
        "freelancer_approved_at": row["freelancer_approved_at"] if "freelancer_approved_at" in keys else None,
        "rejection_reason": row["rejection_reason"] if "rejection_reason" in keys else "",
        "diff": json.loads(row["diff_json"]) if "diff_json" in keys and row["diff_json"] else [],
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


def list_agreement_versions(project_id: int) -> list[dict]:
    init_schema()
    with store._lock:
        db = store._db()
        rows = db.execute("SELECT * FROM agreements WHERE project_id=? ORDER BY version DESC", (project_id,)).fetchall()
        out = []
        for row in rows:
            sigs = db.execute("SELECT * FROM agreement_signatures WHERE agreement_id=? ORDER BY signed_at", (row["id"],)).fetchall()
            out.append(_agreement_dict(row, sigs))
        return out


def get_agreement_by_version(project_id: int, version: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        db = store._db()
        row = db.execute("SELECT * FROM agreements WHERE project_id=? AND version=?", (project_id, version)).fetchone()
        if not row:
            return None
        sigs = db.execute("SELECT * FROM agreement_signatures WHERE agreement_id=? ORDER BY signed_at", (row["id"],)).fetchall()
        return _agreement_dict(row, sigs)


def get_last_accepted_agreement(project_id: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        db = store._db()
        row = db.execute(
            "SELECT * FROM agreements WHERE project_id=? AND client_approved=1 AND freelancer_approved=1 "
            "AND status != 'rejected' ORDER BY version DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if not row:
            return None
        sigs = db.execute("SELECT * FROM agreement_signatures WHERE agreement_id=? ORDER BY signed_at", (row["id"],)).fetchall()
        return _agreement_dict(row, sigs)


def approve_agreement_version(agreement_id: int, role: str) -> dict:
    now = time.time()
    with store._lock:
        db = store._db()
        if role == "client":
            db.execute("UPDATE agreements SET client_approved=1, client_approved_at=COALESCE(client_approved_at, ?) WHERE id=?", (now, agreement_id))
        else:
            db.execute("UPDATE agreements SET freelancer_approved=1, freelancer_approved_at=COALESCE(freelancer_approved_at, ?) WHERE id=?", (now, agreement_id))
        row = db.execute("SELECT client_approved, freelancer_approved, status FROM agreements WHERE id=?", (agreement_id,)).fetchone()
        if row and row["client_approved"] and row["freelancer_approved"] and row["status"] == "pending_approval":
            db.execute("UPDATE agreements SET status='pending_signatures' WHERE id=?", (agreement_id,))
        db.commit()
    return get_agreement_by_id(agreement_id)


def reject_agreement_version(agreement_id: int, reason: str = "") -> dict:
    with store._lock:
        db = store._db()
        db.execute("UPDATE agreements SET status='rejected', rejection_reason=? WHERE id=?", (reason[:300], agreement_id))
        db.commit()
    return get_agreement_by_id(agreement_id)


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


def list_payments_for_project(project_id: int) -> list[dict]:
    init_schema()
    with store._lock:
        rows = store._db().execute("SELECT * FROM payments WHERE project_id=? ORDER BY id DESC",
                                   (project_id,)).fetchall()
    return [_payment_dict(r) for r in rows]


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


# ---------------------------------------------- direct messaging & notifs ---
def get_or_create_conversation(
    client_id: int,
    freelancer_id: int,
    service_id: Optional[int] = None,
    project_id: Optional[int] = None,
    neg_id: Optional[str] = None,
    title: str = "",
) -> dict:
    init_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        row = db.execute(
            "SELECT * FROM direct_conversations WHERE client_id=? AND freelancer_id=? AND COALESCE(service_id, 0)=COALESCE(?, 0) LIMIT 1",
            (client_id, freelancer_id, service_id),
        ).fetchone()
        if row:
            # Attach project_id / neg_id if newly linked
            if (project_id and not row["project_id"]) or (neg_id and not row["neg_id"]):
                db.execute(
                    "UPDATE direct_conversations SET project_id=COALESCE(project_id, ?), neg_id=COALESCE(neg_id, ?), updated_at=? WHERE id=?",
                    (project_id, neg_id, now, row["id"]),
                )
                db.commit()
                row = db.execute("SELECT * FROM direct_conversations WHERE id=?", (row["id"],)).fetchone()
            return dict(row)
        cur = db.execute(
            "INSERT INTO direct_conversations (client_id, freelancer_id, service_id, project_id, neg_id, title, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (client_id, freelancer_id, service_id, project_id, neg_id, title[:160], now, now),
        )
        db.commit()
        row = db.execute("SELECT * FROM direct_conversations WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


def get_conversation_for_user(conv_id: int, user_id: int) -> Optional[dict]:
    init_schema()
    with store._lock:
        row = store._db().execute("SELECT * FROM direct_conversations WHERE id=?", (conv_id,)).fetchone()
    if not row:
        return None
    if user_id not in (row["client_id"], row["freelancer_id"]):
        raise PermissionError("Unauthorized access to this conversation.")
    return dict(row)


def list_conversations_for_user(user_id: int) -> list[dict]:
    init_schema()
    with store._lock:
        db = store._db()
        rows = db.execute(
            "SELECT c.*, uc.name AS client_name, uf.name AS freelancer_name, "
            "COALESCE(s.title, c.title, 'Direct Inquiry') AS service_title, "
            "(SELECT COUNT(*) FROM direct_messages m WHERE m.conversation_id=c.id AND m.sender_id!=? AND m.read_at IS NULL) AS unread_count, "
            "(SELECT m.message FROM direct_messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_message, "
            "(SELECT m.created_at FROM direct_messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_message_at "
            "FROM direct_conversations c "
            "JOIN users uc ON uc.id = c.client_id "
            "JOIN users uf ON uf.id = c.freelancer_id "
            "LEFT JOIN services s ON s.id = c.service_id "
            "WHERE c.client_id=? OR c.freelancer_id=? "
            "ORDER BY COALESCE(last_message_at, c.updated_at) DESC",
            (user_id, user_id, user_id),
        ).fetchall()
    return [dict(r) for r in rows]


def list_messages(conv_id: int, after_id: int = 0) -> list[dict]:
    init_schema()
    with store._lock:
        rows = store._db().execute(
            "SELECT m.*, u.name AS sender_name FROM direct_messages m "
            "JOIN users u ON u.id = m.sender_id "
            "WHERE m.conversation_id=? AND m.id>? ORDER BY m.id ASC",
            (conv_id, int(after_id)),
        ).fetchall()
    return [dict(r) for r in rows]


def send_direct_message(conv_id: int, sender_id: int, message: str, client_message_id: Optional[str] = None) -> tuple[dict, bool]:
    """Insert a direct message idempotently; returns (msg_dict, created_new)."""
    init_schema()
    now = time.time()
    clean_cid = (client_message_id or "").strip() or None
    with store._lock:
        db = store._db()
        if clean_cid:
            existing = db.execute(
                "SELECT m.*, u.name AS sender_name FROM direct_messages m JOIN users u ON u.id = m.sender_id "
                "WHERE m.conversation_id=? AND m.sender_id=? AND m.client_message_id=?",
                (conv_id, sender_id, clean_cid),
            ).fetchone()
            if existing:
                return dict(existing), False
        cur = db.execute(
            "INSERT INTO direct_messages (conversation_id, sender_id, message, created_at, client_message_id) "
            "VALUES (?,?,?,?,?)",
            (conv_id, sender_id, message, now, clean_cid),
        )
        db.execute("UPDATE direct_conversations SET updated_at=? WHERE id=?", (now, conv_id))
        db.commit()
        row = db.execute(
            "SELECT m.*, u.name AS sender_name FROM direct_messages m JOIN users u ON u.id = m.sender_id WHERE m.id=?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row), True


def mark_conversation_read(conv_id: int, reader_id: int) -> int:
    init_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        cur = db.execute(
            "UPDATE direct_messages SET read_at=? WHERE conversation_id=? AND sender_id!=? AND read_at IS NULL",
            (now, conv_id, reader_id),
        )
        db.commit()
        return cur.rowcount


def count_unread_messages(user_id: int) -> int:
    init_schema()
    with store._lock:
        row = store._db().execute(
            "SELECT COUNT(*) FROM direct_messages m "
            "JOIN direct_conversations c ON c.id = m.conversation_id "
            "WHERE (c.client_id=? OR c.freelancer_id=?) AND m.sender_id!=? AND m.read_at IS NULL",
            (user_id, user_id, user_id),
        ).fetchone()
    return int(row[0] if row else 0)


def add_notification(
    user_id: int,
    kind: str,
    title: str,
    body: str,
    target_type: str = "",
    target_id: str = "",
) -> dict:
    init_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        cur = db.execute(
            "INSERT INTO user_notifications (user_id, kind, title, body, target_type, target_id, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (user_id, kind, title[:120], body[:400], target_type, str(target_id), now),
        )
        db.commit()
        row = db.execute("SELECT * FROM user_notifications WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


def list_notifications(user_id: int, limit: int = 40) -> list[dict]:
    init_schema()
    with store._lock:
        rows = store._db().execute(
            "SELECT * FROM user_notifications WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def mark_notifications_read(user_id: int, notification_id: Optional[int] = None) -> None:
    init_schema()
    now = time.time()
    with store._lock:
        db = store._db()
        if notification_id is not None:
            db.execute("UPDATE user_notifications SET read_at=? WHERE id=? AND user_id=?", (now, notification_id, user_id))
        else:
            db.execute("UPDATE user_notifications SET read_at=? WHERE user_id=? AND read_at IS NULL", (now, user_id))
        db.commit()
