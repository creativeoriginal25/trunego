"""Optional accounts and saved negotiation history, in one SQLite file (config.DB_PATH).

Rooms work without an account. A signed-in player's rooms are saved here so their dashboard
shows ongoing and past negotiations, the final reports and the signed agreements, also after
the room itself has expired from server memory.

Passwords are stored as salted PBKDF2-SHA256 hashes. Session tokens are random and only
their SHA-256 hash is stored, so a copy of the database cannot be used to sign in.
"""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from . import config

SESSION_DAYS = 30
PBKDF2_ROUNDS = 200_000
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  pw_hash TEXT NOT NULL, salt TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS negotiations (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, code TEXT NOT NULL, role TEXT NOT NULL,
  token TEXT, item TEXT, template TEXT, labels TEXT, price_label TEXT, status TEXT,
  outcome TEXT, final_price REAL, report TEXT, agreement TEXT,
  created REAL NOT NULL, updated REAL NOT NULL, UNIQUE (user_id, code, role));
"""

_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None


class AuthError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        path = config.DB_PATH
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(path, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        if path != ":memory:":
            _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _conn.executescript(_SCHEMA)
    return _conn


def _hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _public(row) -> dict:
    return {"id": row["id"], "email": row["email"], "name": row["name"]}


def _new_session(user_id: int) -> str:
    now = time.time()
    db = _db()
    db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions VALUES (?,?,?)",
               (_token_hash(token), user_id, now + SESSION_DAYS * 86400))
    return token


def _validate_password(password: str) -> None:
    if len(password) < 8 or not password.strip():
        raise AuthError(422, "Use a password of at least 8 non-space characters.")
    if len(password) > 200:
        raise AuthError(422, "Password is too long (maximum 200 characters).")


# ------------------------------------------------------------ accounts ---
def signup(email: str, name: str, password: str) -> tuple[dict, str]:
    email, name = email.strip().lower(), " ".join(name.split())
    if not EMAIL_RE.match(email):
        raise AuthError(422, "Enter a valid email address.")
    if not 1 <= len(name) <= 60:
        raise AuthError(422, "Enter your name (up to 60 characters).")
    _validate_password(password)
    salt = secrets.token_hex(16)
    with _lock:
        db = _db()
        if db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise AuthError(409, "An account with this email already exists. Sign in instead.")
        cur = db.execute("INSERT INTO users (email,name,pw_hash,salt,created) VALUES (?,?,?,?,?)",
                         (email, name, _hash_pw(password, salt), salt, time.time()))
        token = _new_session(cur.lastrowid)
        db.commit()
        return {"id": cur.lastrowid, "email": email, "name": name}, token


def login(email: str, password: str) -> tuple[dict, str]:
    with _lock:
        db = _db()
        row = db.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if not row or not hmac.compare_digest(row["pw_hash"], _hash_pw(password, row["salt"])):
            raise AuthError(401, "Wrong email or password.")
        token = _new_session(row["id"])
        db.commit()
        return _public(row), token


def logout(token: Optional[str]) -> None:
    if not token:
        return
    with _lock:
        _db().execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
        _db().commit()


def logout_all(user_id: int) -> None:
    with _lock:
        _db().execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        _db().commit()


def change_password(user_id: int, current_password: str, new_password: str,
                    keep_token: Optional[str] = None) -> None:
    _validate_password(new_password)
    if new_password == current_password:
        raise AuthError(422, "New password must be different from your current password.")
    with _lock:
        db = _db()
        row = db.execute("SELECT pw_hash, salt FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not hmac.compare_digest(row["pw_hash"], _hash_pw(current_password, row["salt"])):
            raise AuthError(401, "Current password is incorrect.")
        new_salt = secrets.token_hex(16)
        db.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?",
                   (_hash_pw(new_password, new_salt), new_salt, user_id))
        if keep_token:
            db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?",
                       (user_id, _token_hash(keep_token)))
        else:
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        db.commit()


def user_for(token: Optional[str]) -> Optional[dict]:
    """The signed-in user for a session token, or None."""
    if not token:
        return None
    with _lock:
        row = _db().execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=? AND s.expires>?",
            (_token_hash(token), time.time())).fetchone()
        return _public(row) if row else None


def delete_account(user_id: int) -> None:
    with _lock:
        db = _db()
        for table, col in (("negotiations", "user_id"), ("sessions", "user_id"), ("users", "id")):
            db.execute(f"DELETE FROM {table} WHERE {col}=?", (user_id,))
        db.commit()


# ------------------------------------------------------------- history ---
def save_negotiation(user_id: int, code: str, role: str, token: str, info: dict) -> None:
    """Insert or update one player's record of a room. info: item, template, labels, price_label,
    status, outcome, final_price, report, agreement (any subset)."""
    now = time.time()
    cols = {k: info.get(k) for k in ("item", "template", "labels", "price_label", "status",
                                     "outcome", "final_price", "report", "agreement") if k in info}
    for k in ("labels", "report", "agreement"):
        if k in cols and cols[k] is not None:
            cols[k] = json.dumps(cols[k], default=str)
    with _lock:
        db = _db()
        db.execute("INSERT OR IGNORE INTO negotiations (user_id,code,role,token,created,updated) VALUES (?,?,?,?,?,?)",
                   (user_id, code, role, token, now, now))
        if cols:
            sets = ", ".join(f"{k}=?" for k in cols)
            db.execute(f"UPDATE negotiations SET {sets}, updated=? WHERE user_id=? AND code=? AND role=?",
                       (*cols.values(), now, user_id, code, role))
        db.commit()


def _record(row, full: bool) -> dict:
    out = {k: row[k] for k in ("id", "code", "role", "item", "template", "price_label", "status",
                               "outcome", "final_price", "created", "updated")}
    out["labels"] = json.loads(row["labels"]) if row["labels"] else {}
    agreement = json.loads(row["agreement"]) if row["agreement"] else None
    out["agreement_status"] = agreement.get("status") if agreement else None
    if full:
        out["report"] = json.loads(row["report"]) if row["report"] else None
        out["agreement"] = agreement
    return out


def list_negotiations(user_id: int) -> list[dict]:
    with _lock:
        rows = _db().execute("SELECT * FROM negotiations WHERE user_id=? ORDER BY updated DESC LIMIT 200",
                             (user_id,)).fetchall()
    return [{**_record(r, False), "token": r["token"]} for r in rows]


def get_negotiation(user_id: int, record_id: int) -> Optional[dict]:
    with _lock:
        row = _db().execute("SELECT * FROM negotiations WHERE user_id=? AND id=?", (user_id, record_id)).fetchone()
    return _record(row, True) if row else None
