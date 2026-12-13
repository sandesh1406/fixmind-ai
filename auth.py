"""Authentication, session management, CSRF protection, and role-based access control."""
import json
import secrets
from functools import wraps
from flask import abort, g, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
import db

ROLES = ("admin", "operator", "technician")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def user_count():
    return int(db.query_one("SELECT COUNT(*) AS n FROM users")["n"])


def get_user_by_id(uid):
    if not uid:
        return None
    row = db.query_one(
        "SELECT id, username, full_name, email, role, is_active, assigned_machines_json, created_at FROM users WHERE id=%s",
        (int(uid),),
    )
    return _hydrate_user(row) if row else None


def get_user_by_username(username):
    row = db.query_one("SELECT * FROM users WHERE username=%s", (username.strip().lower(),))
    return row


def _hydrate_user(row):
    u = dict(row)
    raw = u.pop("assigned_machines_json", None)
    try:
        u["assigned_machines"] = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        u["assigned_machines"] = None
    return u


def list_users(role=None):
    if role:
        rows = db.query(
            "SELECT id, username, full_name, email, role, is_active, assigned_machines_json, created_at "
            "FROM users WHERE role=%s ORDER BY id ASC",
            (role,),
        )
    else:
        rows = db.query(
            "SELECT id, username, full_name, email, role, is_active, assigned_machines_json, created_at "
            "FROM users ORDER BY id ASC"
        )
    return [_hydrate_user(r) for r in rows]


def create_user(username, full_name, password, role="operator", email=None, assigned_machines=None):
    uname = (username or "").strip().lower()
    fname = (full_name or "").strip()
    if len(uname) < 3 or not uname.replace("_", "").replace("-", "").replace(".", "").isalnum():
        raise ValueError("Username must be at least 3 alphanumeric/underscore/hyphen characters.")
    if len(fname) < 2:
        raise ValueError("Full name is required.")
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    if role not in ROLES:
        raise ValueError(f"Role must be one of {', '.join(ROLES)}.")
    if get_user_by_username(uname):
        raise ValueError("Username already exists.")
    machines_json = None
    if role == "operator" and assigned_machines:
        valid = [m for m in assigned_machines if m in db.MACHINE_IDS]
        if valid:
            machines_json = json.dumps(valid)
    pw_hash = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)
    uid = db.execute(
        "INSERT INTO users (username, full_name, email, role, password_hash, is_active, assigned_machines_json) "
        "VALUES (%s,%s,%s,%s,%s,1,%s)",
        (uname, fname, (email or "").strip() or None, role, pw_hash, machines_json),
    )
    return get_user_by_id(uid)


def update_user(uid, role=None, is_active=None, full_name=None, email=None, password=None, assigned_machines=None):
    existing = db.query_one("SELECT id, role FROM users WHERE id=%s", (int(uid),))
    if not existing:
        raise LookupError("User not found.")
    updates, params = [], []
    if full_name is not None:
        fn = full_name.strip()
        if len(fn) < 2:
            raise ValueError("Full name must be at least 2 characters.")
        updates.append("full_name=%s")
        params.append(fn)
    if email is not None:
        updates.append("email=%s")
        params.append(email.strip() or None)
    if role is not None:
        if role not in ROLES:
            raise ValueError(f"Role must be one of {', '.join(ROLES)}.")
        updates.append("role=%s")
        params.append(role)
    if is_active is not None:
        updates.append("is_active=%s")
        params.append(1 if is_active else 0)
    if assigned_machines is not None:
        valid = [m for m in assigned_machines if m in db.MACHINE_IDS]
        updates.append("assigned_machines_json=%s")
        params.append(json.dumps(valid) if valid else None)
    if password:
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters.")
        updates.append("password_hash=%s")
        params.append(generate_password_hash(password, method="pbkdf2:sha256", salt_length=16))
    if not updates:
        return get_user_by_id(uid)
    params.append(int(uid))
    db.execute(f"UPDATE users SET {', '.join(updates)} WHERE id=%s", params)
    return get_user_by_id(uid)


def authenticate(username, password):
    row = get_user_by_username(username or "")
    if not row or not row["is_active"]:
        return None
    if not check_password_hash(row["password_hash"], password or ""):
        return None
    return _hydrate_user({k: v for k, v in row.items() if k != "password_hash"})


def login_user(user):
    session.clear()
    session["user_id"] = user["id"]
    session["role"] = user["role"]
    session["csrf_token"] = secrets.token_urlsafe(32)
    session.permanent = True


def logout_user():
    session.clear()


def ensure_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def verify_csrf():
    if request.method in SAFE_METHODS:
        return
    if request.path in ("/login", "/setup"):
        # Login and initial setup also verify CSRF token from form or header
        pass
    expected = session.get("csrf_token")
    provided = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    if not expected or not provided or not secrets.compare_digest(str(expected), str(provided)):
        if request.path.startswith("/api/"):
            abort(403, description="Invalid or missing CSRF token.")
        abort(403, description="Invalid or expired security token. Please refresh and try again.")


def load_current_user():
    g.user = None
    uid = session.get("user_id")
    if uid:
        try:
            u = get_user_by_id(uid)
            if u and u["is_active"]:
                g.user = u
            else:
                session.clear()
        except db.DBError:
            g.user = None


def permitted_machine_ids(user=None):
    u = user or getattr(g, "user", None)
    if not u:
        return []
    if u["role"] in ("admin", "technician"):
        return list(db.MACHINE_IDS)
    assigned = u.get("assigned_machines")
    if assigned:
        return [m for m in assigned if m in db.MACHINE_IDS]
    return list(db.MACHINE_IDS)


def can_access_machine(machine_id, user=None):
    return machine_id in permitted_machine_ids(user)


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not getattr(g, "user", None):
            if request.path.startswith("/api/"):
                return jsonify(error="Authentication required"), 401
            return redirect(url_for("login_page", next=request.full_path.rstrip("?")))
        return fn(*args, **kwargs)
    return wrapper


def role_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            u = getattr(g, "user", None)
            if not u:
                if request.path.startswith("/api/"):
                    return jsonify(error="Authentication required"), 401
                return redirect(url_for("login_page", next=request.full_path.rstrip("?")))
            if u["role"] not in roles:
                if request.path.startswith("/api/"):
                    return jsonify(error="Forbidden: insufficient role permissions"), 403
                abort(403, description="You do not have permission to access this page.")
            return fn(*args, **kwargs)
        return wrapper
    return decorator
