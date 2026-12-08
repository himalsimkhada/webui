"""Portal users and the audit log, stored in one SQLite file (stdlib only).

Users have a role:
  viewer    read status, sites, zones, logs
  operator  viewer + change nginx / BIND and read config files
  admin     operator + services, users, backups/restore and the audit log

The first admin is created from WEBUI_PASSWORD (user "admin") when the user
table is empty. Passwords are stored as werkzeug scrypt hashes. Each user has
a session_version: bumping it (password, role or disabled change) ends every
session of that user, because sessions carry the version they started with.

The audit log records who changed what, from where, and the HTTP status. It
never stores request bodies: they can hold tokens, keys and passwords.
"""
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager

from werkzeug.security import check_password_hash, generate_password_hash


def _default_db_path():
    registry = os.environ.get("SERVICE_REGISTRY_FILE", "services.json")
    return os.path.join(os.path.dirname(registry) or ".", "webui.db")


DB_PATH = os.environ.get("WEBUI_DB") or _default_db_path()
AUDIT_RETENTION_DAYS = int(os.environ.get("AUDIT_RETENTION_DAYS", "365") or 365)

ROLES = ("viewer", "operator", "admin")
_RANK = {r: i for i, r in enumerate(ROLES)}
MIN_PASSWORD_LENGTH = 10
_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
# Checked against when a username doesn't exist, so a login takes as long
# for unknown users as for known ones (no username probing by timing).
_DUMMY_HASH = generate_password_hash("not-a-real-password")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    disabled INTEGER NOT NULL DEFAULT 0,
    session_version INTEGER NOT NULL DEFAULT 1,
    created INTEGER NOT NULL,
    last_login INTEGER
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    username TEXT NOT NULL,
    ip TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    status INTEGER NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit (ts);
"""

_init_lock = threading.Lock()
_initialized = set()


@contextmanager
def _db():
    """A connection for one operation; the schema is created on first use."""
    path = DB_PATH
    if path not in _initialized:
        with _init_lock:
            if path not in _initialized:
                folder = os.path.dirname(path)
                if folder:
                    os.makedirs(folder, exist_ok=True)
                # Password hashes live here: owner-only from the start.
                fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
                os.close(fd)
                os.chmod(path, 0o600)
                with sqlite3.connect(path) as conn:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
                _initialized.add(path)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:  # commit on success, roll back on error
            yield conn
    finally:
        conn.close()


def reset_cache():
    """Forget which databases were initialized (tests switch DB_PATH)."""
    _initialized.clear()


def role_at_least(role, needed):
    return _RANK.get(role, -1) >= _RANK[needed]


# ── Users ────────────────────────────────────────────────────────────────

def _public(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "disabled": bool(row["disabled"]),
        "created": row["created"],
        "last_login": row["last_login"],
    }


def _check_username(username):
    username = (username or "").strip().lower()
    if not _USERNAME_RE.match(username):
        raise ValueError("Username: 1-32 characters, lowercase letters, digits, '.', '_' or '-'")
    return username


def _check_role(role):
    if role not in ROLES:
        raise ValueError(f"Role must be one of: {', '.join(ROLES)}")
    return role


def _check_password(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    return password


def user_count():
    with _db() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def list_users():
    with _db() as c:
        return [_public(r) for r in c.execute("SELECT * FROM users ORDER BY username")]


def get_user(user_id):
    """The user as stored, with session_version (for the session check)."""
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        return None
    user = _public(row)
    user["session_version"] = row["session_version"]
    return user


def create_user(username, password, role, check_password=True):
    username = _check_username(username)
    _check_role(role)
    if check_password:
        _check_password(password)
    with _db() as c:
        try:
            cur = c.execute(
                "INSERT INTO users (username, password_hash, role, created) VALUES (?, ?, ?, ?)",
                (username, generate_password_hash(password), role, int(time.time())))
        except sqlite3.IntegrityError:
            raise ValueError(f"User '{username}' already exists") from None
        user_id = cur.lastrowid
    return get_user(user_id)


def _active_admins(c, excluding=None):
    q = "SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0"
    args = ()
    if excluding is not None:
        q += " AND id != ?"
        args = (excluding,)
    return c.execute(q, args).fetchone()[0]


def update_user(user_id, role=None, disabled=None, password=None):
    """Change a user. A change to the password, role or disabled state ends
    the user's sessions. The last active admin can't be demoted or disabled."""
    if role is not None:
        _check_role(role)
    if password is not None:
        _check_password(password)
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown user")
        loses_admin = row["role"] == "admin" and not row["disabled"] and (
            (role is not None and role != "admin") or bool(disabled))
        if loses_admin and _active_admins(c, excluding=user_id) == 0:
            raise ValueError("This is the last active admin; make another admin first")
        sets, args = [], []
        if role is not None and role != row["role"]:
            sets.append("role = ?")
            args.append(role)
        if disabled is not None and bool(disabled) != bool(row["disabled"]):
            sets.append("disabled = ?")
            args.append(1 if disabled else 0)
        if password is not None:
            sets.append("password_hash = ?")
            args.append(generate_password_hash(password))
        if sets:
            sets.append("session_version = session_version + 1")
            c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*args, user_id))
    return get_user(user_id)


def delete_user(user_id):
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown user")
        if row["role"] == "admin" and not row["disabled"] and _active_admins(c, excluding=user_id) == 0:
            raise ValueError("This is the last active admin; make another admin first")
        c.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return _public(row)


def authenticate(username, password):
    """The user for a correct username/password of an enabled account, else None."""
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    username = username.strip().lower()
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            check_password_hash(_DUMMY_HASH, password)
            return None
        if not check_password_hash(row["password_hash"], password) or row["disabled"]:
            return None
        c.execute("UPDATE users SET last_login = ? WHERE id = ?", (int(time.time()), row["id"]))
    return get_user(row["id"])


def ensure_first_admin(password):
    """Create user "admin" from WEBUI_PASSWORD when there are no users yet.

    The length rule is not applied here: existing installs keep working with
    the password they already have. Returns the new user, or None.
    """
    if not password or user_count() > 0:
        return None
    try:
        return create_user("admin", password, "admin", check_password=False)
    except ValueError:
        return None  # another thread created it first


# ── Audit log ───────────────────────────────────────────────────────────────

def _clip(value, n):
    value = "" if value is None else str(value)
    value = "".join(ch for ch in value if ch.isprintable())
    return value[:n]


def record(username, ip, action, target="", status=0, detail=""):
    with _db() as c:
        c.execute(
            "INSERT INTO audit (ts, username, ip, action, target, status, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (time.time(), _clip(username, 64), _clip(ip, 64), _clip(action, 200),
             _clip(target, 200), int(status or 0), _clip(detail, 500)))
        # Prune now and then rather than on every write.
        if c.execute("SELECT last_insert_rowid() % 500").fetchone()[0] == 0:
            c.execute("DELETE FROM audit WHERE ts < ?", (time.time() - AUDIT_RETENTION_DAYS * 86400,))


def query(limit=100, before=None, user=None, text=None):
    """Newest first. `before` is an audit id for paging; `text` matches
    action, target or detail."""
    limit = max(1, min(int(limit or 100), 500))
    where, args = [], []
    if before:
        where.append("id < ?")
        args.append(int(before))
    if user:
        where.append("username = ?")
        args.append(str(user).strip().lower())
    if text:
        where.append("(action LIKE ? OR target LIKE ? OR detail LIKE ?)")
        like = f"%{text}%"
        args += [like, like, like]
    sql = "SELECT * FROM audit"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    with _db() as c:
        rows = c.execute(sql, (*args, limit)).fetchall()
    return [dict(r) for r in rows]
