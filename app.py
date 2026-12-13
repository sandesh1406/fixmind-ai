"""FixMind AI - Flask application (pages + JSON API)."""
import json
import logging
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from flask import Flask, g, jsonify, redirect, render_template, request, send_from_directory, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

import auth
import db
import gemini_service
import rag
import reports_gen
import troubleshooting
from alerts import AlertEngine
from config import Config
from ml.predictor import ModelNotReady, Predictor
from simulator import SCENARIOS, Simulator

logging.basicConfig(level=getattr(logging, Config.LOG_LEVEL, logging.INFO),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("fixmind")

app = Flask(__name__)
app.config.from_object(Config)
app.secret_key = Config.SECRET_KEY or os.urandom(24).hex()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=Config.FORCE_HTTPS,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=Config.SESSION_HOURS),
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
for d in (Config.MANUAL_DIR, Config.REPORT_DIR):
    d.mkdir(parents=True, exist_ok=True)

class NotReady(Exception):
    """System not initialised (database or models unavailable)."""


STARTUP_ERRORS = []
predictor = engine = sim = None
MACHINES = [{"id": i, "name": n, "product_type": t, "description": d} for i, n, t, d in db.MACHINES]  # display fallback
try:
    predictor = Predictor()
except ModelNotReady as e:
    STARTUP_ERRORS.append(str(e))
try:
    db.init_schema(Path(__file__).parent / "sql" / "schema.sql")
    MACHINES = [dict(r) for r in db.query("SELECT id, name, product_type, description FROM machines ORDER BY id")]
    rag.index.rebuild()
except db.DBError as e:
    STARTUP_ERRORS.append(str(e))
if predictor and not STARTUP_ERRORS:
    engine = AlertEngine(predictor, rag.index)
    sim = Simulator(MACHINES, predictor, engine)
    try:  # a new app session starts with no stale open alerts
        engine.close_all("restart")
    except db.DBError:
        pass


def ser(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, dict):
        return {k: ser(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [ser(x) for x in v]
    return v


def alert_row(r):
    r = ser(dict(r))
    for k in ("readings_json", "last_readings_json"):
        try:
            r[k.replace("_json", "")] = json.loads(r.pop(k) or "{}")
        except (ValueError, TypeError):
            r[k.replace("_json", "")] = {}
    return r


def need_ready():
    if STARTUP_ERRORS or not sim:
        raise NotReady("; ".join(STARTUP_ERRORS) or "System not initialised")


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Request body must be JSON")
    return data


@app.before_request
def _before_req():
    auth.load_current_user()
    auth.ensure_csrf_token()
    if request.method not in auth.SAFE_METHODS:
        auth.verify_csrf()


@app.context_processor
def _inject_globals():
    u = getattr(g, "user", None)
    role = u["role"] if u else None
    vis = [p for p in PAGES if role in p[3]] if role else []
    return {
        "current_user": u,
        "csrf_token": auth.ensure_csrf_token(),
        "pages": vis,
        "all_pages": PAGES,
    }


def _reload_machines():
    global MACHINES
    MACHINES = [dict(r) for r in db.query("SELECT id, name, product_type, description FROM machines ORDER BY id")]
    if sim:
        with sim.lock:
            sim.machines = {m["id"]: m for m in MACHINES}


# ---------------- errors ----------------
@app.errorhandler(Exception)
def on_error(e):
    wants_json = request.path.startswith("/api/")
    if isinstance(e, HTTPException):
        code, msg = e.code, e.description
    elif isinstance(e, (ValueError, KeyError)):
        code, msg = 400, str(e).strip("'")
    elif isinstance(e, PermissionError):
        code, msg = 403, str(e)
    elif isinstance(e, LookupError):
        code, msg = 404, str(e)
    elif isinstance(e, db.DBError):
        log.error("Database error during request %s: %s", request.path, e)
        code, msg = 503, "Database service unavailable or operation failed."
    elif isinstance(e, NotReady):
        code, msg = 503, str(e)
    elif isinstance(e, ModelNotReady):
        code, msg = 503, str(e)
    else:
        log.exception("Unhandled error")
        code, msg = 500, "Internal server error"
    if code == 413:
        msg = f"File too large (max {Config.MAX_CONTENT_LENGTH // (1024*1024)} MB)"
    if wants_json:
        return jsonify(error=msg), code
    return render_template("error.html", code=code, message=msg, startup=STARTUP_ERRORS, current=""), code


# ---------------- auth & setup ----------------
def _safe_next(target, default_url):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return default_url


def _role_home(role):
    if role == "technician":
        return url_for("page_technician")
    if role == "operator":
        return url_for("page_troubleshoot")
    return url_for("page_dashboard")


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if getattr(g, "user", None):
        return redirect(_role_home(g.user["role"]))
    needs_setup = False
    error = None
    try:
        needs_setup = auth.user_count() == 0
    except db.DBError as e:
        error = "Database is not ready yet. Check .env and MySQL service."
    if request.method == "POST":
        if needs_setup:
            return redirect(url_for("login_page"))
        user = auth.authenticate(request.form.get("username"), request.form.get("password"))
        if not user:
            error = "Invalid username or password, or account disabled."
        else:
            auth.login_user(user)
            return redirect(_safe_next(request.form.get("next"), _role_home(user["role"])))
    return render_template("login.html", needs_setup=needs_setup, error=error, next_url=request.args.get("next", ""), startup=STARTUP_ERRORS)


@app.post("/setup")
def setup_admin():
    try:
        if auth.user_count() > 0:
            raise PermissionError("Initial setup has already been completed.")
        user = auth.create_user(
            username=request.form.get("username"),
            full_name=request.form.get("full_name"),
            password=request.form.get("password"),
            role="admin",
            email=request.form.get("email"),
        )
        auth.login_user(user)
        return redirect(url_for("page_dashboard"))
    except PermissionError as e:
        return render_template("error.html", code=403, message=str(e), startup=STARTUP_ERRORS, current=""), 403
    except ValueError as e:
        return render_template("login.html", needs_setup=True, error=str(e), next_url="", startup=STARTUP_ERRORS), 400


@app.post("/logout")
def logout_page():
    auth.logout_user()
    return redirect(url_for("login_page"))


@app.get("/api/auth/me")
@auth.login_required
def auth_me():
    return jsonify(user=ser(g.user), permitted_machines=auth.permitted_machine_ids(), csrf_token=auth.ensure_csrf_token())


# ---------------- pages ----------------
PAGES = [
    ("dashboard", "/", "Dashboard", ("admin", "operator", "technician")),
    ("troubleshoot", "/troubleshoot", "Fault Troubleshooting", ("admin", "operator")),
    ("technician", "/technician", "Technician Queue", ("admin", "technician")),
    ("monitoring", "/monitoring", "Machine Monitoring", ("admin", "operator", "technician")),
    ("prediction", "/prediction", "Failure Prediction", ("admin", "operator")),
    ("models", "/models", "ML Model Comparison", ("admin",)),
    ("analysis", "/analysis", "Failure Analysis", ("admin", "technician")),
    ("assistant", "/assistant", "AI Troubleshooting", ("admin", "operator", "technician")),
    ("manuals", "/manuals", "Manuals & PDFs", ("admin", "operator", "technician")),
    ("history", "/history", "Prediction History", ("admin", "operator", "technician")),
    ("alerts", "/alerts", "Alert History", ("admin", "operator", "technician")),
    ("reports", "/reports", "Reports", ("admin", "technician")),
    ("admin", "/admin", "Users & Admin", ("admin",)),
]


def page(name, template, roles):
    @auth.role_required(*roles)
    def view():
        allowed_ids = set(auth.permitted_machine_ids())
        user_machines = [m for m in MACHINES if m["id"] in allowed_ids]
        return render_template(
            template, current=name, machines=user_machines, all_machines=MACHINES, startup=STARTUP_ERRORS,
            scenarios=SCENARIOS, gemini=gemini_service.is_configured(), error_catalog=troubleshooting.ERROR_CATALOG,
        )
    view.__name__ = f"page_{name}"
    return view


for n, url, _, roles in PAGES:
    app.add_url_rule(url, view_func=page(n, f"{n}.html", roles))


# ---------------- API: health / state ----------------
@app.get("/api/health")
def health():
    errs = ["Database setup incomplete" if "MySQL" in e or "Database" in e else e for e in STARTUP_ERRORS]
    info = {"models_loaded": predictor is not None, "database": False, "gemini_configured": gemini_service.is_configured(),
            "machines": len(MACHINES), "errors": errs}
    try:
        db.query_one("SELECT 1 AS ok")
        info["database"] = True
    except db.DBError as e:
        log.error("Health check DB error: %s", e)
        info["errors"] = info["errors"] + ["Database connection unavailable"]
    return jsonify(info)


@app.get("/api/state")
@auth.login_required
def state():
    need_ready()
    allowed = set(auth.permitted_machine_ids())
    snap = sim.snapshot()
    snap["machines"] = [m for m in snap["machines"] if m["id"] in allowed]
    active = db.query("SELECT * FROM alerts WHERE status IN ('active','acknowledged') ORDER BY FIELD(severity,'critical','high','warning'), id DESC")
    active = [a for a in active if a["machine_id"] in allowed]
    counts = {
        "critical": sum(1 for a in active if a["severity"] == "critical"),
        "high": sum(1 for a in active if a["severity"] == "high"),
        "warning": sum(1 for a in active if a["severity"] == "warning"),
        "total": int(db.query_one("SELECT COUNT(*) AS n FROM alerts")["n"]),
    }
    by_machine = {}
    for a in active:
        by_machine.setdefault(a["machine_id"], a["severity"])
    for m in snap["machines"]:
        m["alert_severity"] = by_machine.get(m["id"])
    return jsonify(sim=snap, active_alerts=[alert_row(a) for a in active],
                   counts=counts, thresholds=predictor.thresholds.get(predictor.active))


# ---------------- API: simulation control ----------------
@app.post("/api/sim/start")
@auth.role_required("admin")
def sim_start():
    need_ready()
    return jsonify(started=sim.start(), running=sim.running)


@app.post("/api/sim/stop")
@auth.role_required("admin")
def sim_stop():
    need_ready()
    sim.stop()
    return jsonify(running=False)


@app.post("/api/sim/reset")
@auth.role_required("admin")
def sim_reset():
    need_ready()
    sim.reset()
    return jsonify(running=False, tick=0)


@app.post("/api/sim/settings")
@auth.role_required("admin")
def sim_settings():
    need_ready()
    d = body()
    if "interval" in d:
        sim.set_interval(d["interval"])
    if "auto_faults" in d:
        sim.auto_faults = bool(d["auto_faults"])
    return jsonify(interval=sim.interval, auto_faults=sim.auto_faults)


@app.post("/api/sim/scenario")
@auth.role_required("admin", "operator")
def sim_scenario():
    need_ready()
    d = body()
    mid = d.get("machine_id", "")
    if mid in db.MACHINE_IDS and not auth.can_access_machine(mid):
        raise PermissionError("You do not have permission for this machine.")
    sim.inject(mid, d.get("scenario", ""))
    return jsonify(ok=True)


# ---------------- API: models / prediction ----------------
@app.get("/api/models")
@auth.login_required
def models_info():
    need_ready()
    return jsonify(metrics=predictor.metrics, active=predictor.active, thresholds=predictor.thresholds, names=predictor.model_names)


@app.post("/api/models/active")
@auth.role_required("admin")
def models_active():
    need_ready()
    predictor.set_active(body().get("name", ""))
    return jsonify(active=predictor.active)


def _num(d, key, lo, hi):
    try:
        v = float(d[key])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"'{key}' is required and must be a number")
    if not lo <= v <= hi or v != v:
        raise ValueError(f"'{key}' must be between {lo} and {hi}")
    return v


READING_LIMITS = {"air_temp_k": (270, 340), "process_temp_k": (270, 360), "rpm": (50, 6000),
                  "torque_nm": (0, 200), "tool_wear_min": (0, 400)}


@app.post("/api/predict/whatif")
@auth.role_required("admin", "operator")
def whatif():
    """Manual what-if: run user-entered readings for ONE of the five machines through all four trained models."""
    need_ready()
    d = body()
    mid = d.get("machine_id")
    mach = next((m for m in MACHINES if m["id"] == mid), None)
    if not mach:
        raise ValueError("machine_id must be one of the five machines")
    if not auth.can_access_machine(mid):
        raise PermissionError("You do not have permission for this machine.")
    row = {k: _num(d, k, *lim) for k, lim in READING_LIMITS.items()}
    row["ptype"] = mach["product_type"]
    results = predictor.compare_all(row)
    act = results[predictor.active]
    level = predictor.risk_level(act)
    with db.transaction() as cur:
        cur.execute("INSERT INTO sensor_readings (machine_id, air_temp_k, process_temp_k, rpm, torque_nm, tool_wear_min, source) "
                    "VALUES (%s,%s,%s,%s,%s,%s,'manual_whatif')", (mid, row["air_temp_k"], row["process_temp_k"], row["rpm"], row["torque_nm"], row["tool_wear_min"]))
        rid = cur.lastrowid
        cur.execute("INSERT INTO predictions (reading_id, machine_id, model_name, failure_predicted, failure_prob, confidence, twf_prob, hdf_prob, pwf_prob, "
                    "osf_prob, rnf_prob, predicted_modes, risk_level) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (rid, mid, act["model"], int(act["failure_predicted"]), act["failure_prob"], act["confidence"], *[act["mode_probs"][m] for m in ("TWF", "HDF", "PWF", "OSF", "RNF")],
                     ",".join(act["predicted_modes"]), level))
    return jsonify(machine=mach, reading=row, active_model=predictor.active, risk_level=level, results=results,
                   note="What-if input entered by the user. Not simulated stream data and not real factory data.")


def _page_bounds(default_limit=100):
    limit = int(request.args.get("limit", default_limit))
    if limit < 1:
        raise ValueError("limit must be at least 1")
    offset = max(int(request.args.get("offset", 0)), 0)
    return min(limit, 500), offset


# ---------------- API: alerts ----------------
@app.get("/api/alerts")
@auth.login_required
def alerts_list():
    need_ready()
    allowed = auth.permitted_machine_ids()
    if not allowed:
        return jsonify(alerts=[], total=0)
    q, p = [f"machine_id IN ({','.join(['%s'] * len(allowed))})"], list(allowed)
    for col, key in (("status", "status"), ("severity", "severity"), ("machine_id", "machine_id"), ("fault_code", "fault_code")):
        v = request.args.get(key)
        if v:
            q.append(f"{col}=%s")
            p.append(v)
    limit, offset = _page_bounds(100)
    rows = db.query(f"SELECT * FROM alerts WHERE {' AND '.join(q)} ORDER BY id DESC LIMIT %s OFFSET %s", (*p, limit, offset))
    total = db.query_one(f"SELECT COUNT(*) n FROM alerts WHERE {' AND '.join(q)}", p)["n"]
    return jsonify(alerts=[alert_row(r) for r in rows], total=total)


@app.post("/api/alerts/<int:aid>/acknowledge")
@auth.role_required("admin", "operator", "technician")
def alert_ack(aid):
    need_ready()
    row = db.query_one("SELECT machine_id FROM alerts WHERE id=%s", (aid,))
    if row and not auth.can_access_machine(row["machine_id"]):
        raise PermissionError("You do not have permission for this machine.")
    engine.acknowledge(aid)
    return jsonify(ok=True, status="acknowledged")


@app.post("/api/alerts/<int:aid>/resolve")
@auth.role_required("admin", "operator", "technician")
def alert_resolve(aid):
    need_ready()
    row = db.query_one("SELECT machine_id FROM alerts WHERE id=%s", (aid,))
    if row and not auth.can_access_machine(row["machine_id"]):
        raise PermissionError("You do not have permission for this machine.")
    engine.resolve(aid)
    return jsonify(ok=True, status="resolved")


@app.get("/api/alerts/voice")
@auth.login_required
def alerts_voice():
    """Voice queue: new alerts (id > after) whose spoken text is ready. The cursor never skips a still-pending message."""
    need_ready()
    allowed = set(auth.permitted_machine_ids())
    after = int(request.args.get("after", 0))
    rows = db.query("SELECT id, machine_id, machine_name, severity, fault_type, voice_message, message_source, status, "
                    "TIMESTAMPDIFF(SECOND, first_seen, NOW()) AS age FROM alerts WHERE id>%s ORDER BY id LIMIT 50", (after,))
    out, cursor = [], after
    for r in rows:
        opened = r["status"] in ("active", "acknowledged")
        if r["voice_message"] is None and opened and r["age"] < 30:
            break  # still being generated; wait
        cursor = r["id"]
        if r["voice_message"] and opened and r["machine_id"] in allowed:
            out.append(ser({k: r[k] for k in ("id", "machine_id", "machine_name", "severity", "fault_type", "voice_message", "message_source")}))
    mx = db.query_one("SELECT COALESCE(MAX(id),0) AS m FROM alerts")["m"]
    return jsonify(alerts=out, cursor=cursor, max_id=int(mx))


# ---------------- API: assistant / RAG ----------------
def machine_context(mid, alert=None):
    parts = []
    if alert:
        r = alert_row(alert)
        parts.append(f"Alert #{r['id']} ({r['severity']}, {r['status']}) on {r['machine_name']} ({r['machine_id']}): {r['fault_type']}. "
                     f"ML failure probability {r['failure_prob']*100:.0f}%. Readings: {json.dumps(r['last_readings'] or r['readings'])}. "
                     f"Baseline action: {r['recommended_action']}")
    if mid and sim:
        m = next((x for x in sim.snapshot()["machines"] if x["id"] == mid), None)
        if m and m["reading"]:
            rd, pr = m["reading"], m["prediction"]
            parts.append(f"Latest simulated reading for {m['name']} ({mid}, product type {m['product_type']}): air {rd['air_temp_k']:.1f} K, "
                         f"process {rd['process_temp_k']:.1f} K, {rd['rpm']:.0f} rpm, torque {rd['torque_nm']:.1f} Nm, tool wear {rd['tool_wear_min']:.0f} min. "
                         f"ML ({pr['model']}) failure probability {pr['failure_prob']*100:.0f}%, predicted modes: {', '.join(pr['predicted_modes']) or 'none'}, "
                         f"most likely mode {pr['top_mode']}.")
    return "\n".join(parts) or "No machine selected, or the simulation has not produced readings yet."


@app.post("/api/assistant/ask")
@auth.login_required
def assistant_ask():
    need_ready()
    d = body()
    question = (d.get("question") or "").strip()
    mid, aid = d.get("machine_id") or None, d.get("alert_id")
    alert = None
    if aid:
        alert = db.query_one("SELECT * FROM alerts WHERE id=%s", (int(aid),))
        if not alert:
            raise LookupError("Alert not found")
        mid = alert["machine_id"]
        if not question:
            question = "Explain why this alert was raised and what steps I should take to troubleshoot and fix it."
    if len(question) < 3:
        raise ValueError("Please enter a question (at least 3 characters)")
    if len(question) > 1000:
        raise ValueError("Question is too long (max 1000 characters)")
    if mid and mid not in [m["id"] for m in MACHINES]:
        raise ValueError("Unknown machine")
    if mid and not auth.can_access_machine(mid):
        raise PermissionError("You do not have permission for this machine.")
    ctx = machine_context(mid, alert)
    mname = next((m["name"] for m in MACHINES if m["id"] == mid), "")
    evidence = rag.index.search(f"{question} {mname} {alert['fault_type'] if alert else ''}", 4)
    answer, by = gemini_service.answer_question(question, ctx, evidence)
    db.execute("INSERT INTO chat_history (machine_id, alert_id, question, answer, sources_json, answered_by) VALUES (%s,%s,%s,%s,%s,%s)",
               (mid, aid, question, answer, json.dumps([{k: e[k] for k in ("source", "page", "score")} for e in evidence]), by))
    return jsonify(answer=answer, answered_by=by, evidence=evidence, machine_context=ctx)


@app.get("/api/assistant/history")
@auth.login_required
def assistant_history():
    allowed = auth.permitted_machine_ids()
    if not allowed:
        return jsonify(history=[])
    placeholders = ",".join(["%s"] * len(allowed))
    rows = db.query(
        f"SELECT id, machine_id, alert_id, question, answer, answered_by, created_at FROM chat_history "
        f"WHERE machine_id IS NULL OR machine_id IN ({placeholders}) ORDER BY id DESC LIMIT 20",
        allowed,
    )
    return jsonify(history=ser(rows))


@app.get("/api/manuals")
@auth.login_required
def manuals_list():
    return jsonify(manuals=ser(db.query("SELECT * FROM manuals ORDER BY id DESC")))


@app.post("/api/manuals/upload")
@auth.role_required("admin")
def manuals_upload():
    f = request.files.get("file")
    if not f or not f.filename:
        raise ValueError("No file selected")
    ext = Path(f.filename).suffix.lower()
    if ext not in Config.ALLOWED_MANUAL_EXT:
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: PDF, TXT, MD")
    head = f.stream.read(5)
    f.stream.seek(0)
    if ext == ".pdf" and head != b"%PDF-":
        raise ValueError("This file is not a valid PDF")
    safe = f"{uuid.uuid4().hex[:8]}_{secure_filename(f.filename)}"
    path = Config.MANUAL_DIR / safe
    f.save(path)
    try:
        res = rag.ingest(path, f.filename)
    except rag.IngestError as e:
        path.unlink(missing_ok=True)
        raise ValueError(str(e))
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return jsonify(res)


@app.delete("/api/manuals/<int:mid>")
@auth.role_required("admin")
def manuals_delete(mid):
    if not rag.delete_manual(mid):
        raise LookupError("Manual not found")
    return jsonify(ok=True)


@app.post("/api/manuals/search")
@auth.login_required
def manuals_search():
    q = (body().get("query") or "").strip()
    if len(q) < 2:
        raise ValueError("Enter a search query")
    return jsonify(results=rag.index.search(q, 5))


# ---------------- API: CSV upload ----------------
CSV_ALIASES = {
    "machine_id": ["machine_id", "machine", "machine id", "id"],
    "air_temp_k": ["air_temp_k", "air temperature [k]", "air_temperature", "air temperature", "air_temp"],
    "process_temp_k": ["process_temp_k", "process temperature [k]", "process_temperature", "process temperature", "process_temp"],
    "rpm": ["rpm", "rotational speed [rpm]", "rotational_speed", "rotational speed", "speed"],
    "torque_nm": ["torque_nm", "torque [nm]", "torque"],
    "tool_wear_min": ["tool_wear_min", "tool wear [min]", "tool_wear", "tool wear"],
}


@app.post("/api/csv/upload")
@auth.role_required("admin", "operator")
def csv_upload():
    need_ready()
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".csv"):
        raise ValueError("Please choose a .csv file")
    try:
        df = pd.read_csv(f.stream)
    except Exception as e:
        raise ValueError(f"Could not read CSV: {e}")
    if df.empty:
        raise ValueError("CSV has no rows")
    if len(df) > 5000:
        raise ValueError("CSV has too many rows (max 5000)")
    cols = {c.strip().lower(): c for c in df.columns}
    mapping = {}
    for key, names in CSV_ALIASES.items():
        hit = next((cols[n] for n in names if n in cols), None)
        if hit is None:
            raise ValueError(f"CSV is missing a column for '{key}'. Accepted names: {', '.join(names)}")
        mapping[key] = hit
    name_to_id = {m["name"].lower(): m["id"] for m in MACHINES}
    valid_ids = {m["id"] for m in MACHINES}
    types = {m["id"]: m["product_type"] for m in MACHINES}
    good, errors = [], []
    for i, r in df.iterrows():
        line = i + 2
        raw = str(r[mapping["machine_id"]]).strip()
        mid = raw.upper() if raw.upper() in valid_ids else name_to_id.get(raw.lower())
        if not mid:
            errors.append(f"Row {line}: unknown machine '{raw}' (only the five machines are allowed)")
            continue
        try:
            row = {k: _num({k: r[mapping[k]]}, k, *READING_LIMITS[k]) for k in READING_LIMITS}
        except ValueError as e:
            errors.append(f"Row {line}: {e}")
            continue
        row["ptype"], row["machine_id"] = types[mid], mid
        good.append(row)
    if not good:
        raise ValueError("No valid rows. " + "; ".join(errors[:5]))
    preds = predictor.predict_batch(good)
    counts = {"normal": 0, "warning": 0, "high": 0, "critical": 0}
    sample = []
    batch_tag = f"csv_{uuid.uuid4().hex[:16]}"
    reading_rows = []
    levels = []
    for row, pr in zip(good, preds):
        level = predictor.risk_level(pr)
        counts[level] += 1
        levels.append(level)
        reading_rows.append((row["machine_id"], row["air_temp_k"], row["process_temp_k"], row["rpm"], row["torque_nm"], row["tool_wear_min"], batch_tag))
        if len(sample) < 8:
            sample.append({"machine_id": row["machine_id"], "failure_prob": round(pr["failure_prob"], 3), "risk": level, "modes": pr["predicted_modes"]})
    with db.transaction() as cur:
        cur.executemany(
            "INSERT INTO sensor_readings (machine_id, air_temp_k, process_temp_k, rpm, torque_nm, tool_wear_min, source, run_id) "
            "VALUES (%s,%s,%s,%s,%s,%s,'csv_upload',%s)", reading_rows)
        cur.execute("SELECT id FROM sensor_readings WHERE run_id=%s ORDER BY id ASC", (batch_tag,))
        rids = [r["id"] for r in cur.fetchall()]
        if len(rids) != len(good):
            raise RuntimeError("CSV batch insert count mismatch")
        pred_rows = [
            (rid, row["machine_id"], pr["model"], int(pr["failure_predicted"]), pr["failure_prob"], pr["confidence"],
             *[pr["mode_probs"][m] for m in ("TWF", "HDF", "PWF", "OSF", "RNF")], ",".join(pr["predicted_modes"]), level)
            for rid, row, pr, level in zip(rids, good, preds, levels)
        ]
        cur.executemany(
            "INSERT INTO predictions (reading_id, machine_id, model_name, failure_predicted, failure_prob, confidence, twf_prob, hdf_prob, pwf_prob, "
            "osf_prob, rnf_prob, predicted_modes, risk_level) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", pred_rows)
    return jsonify(rows_total=len(df), rows_predicted=len(good), rows_rejected=len(errors), errors=errors[:20], risk_counts=counts,
                   sample=sample, model=predictor.active, note="Uploaded CSV rows are stored with source 'csv_upload'. They do not create live alerts.")


# ---------------- API: history / analysis / reports ----------------
@app.get("/api/history")
@auth.login_required
def history():
    allowed = auth.permitted_machine_ids()
    if not allowed:
        return jsonify(rows=[], total=0)
    q, p = [f"p.machine_id IN ({','.join(['%s'] * len(allowed))})"], list(allowed)
    for col, key in (("p.machine_id", "machine_id"), ("p.risk_level", "risk"), ("r.source", "source"), ("p.model_name", "model")):
        v = request.args.get(key)
        if v:
            q.append(f"{col}=%s")
            p.append(v)
    limit, offset = _page_bounds(50)
    where = " AND ".join(q)
    rows = db.query("SELECT p.id, p.created_at, p.machine_id, m.name AS machine, r.air_temp_k, r.process_temp_k, r.rpm, r.torque_nm, r.tool_wear_min, "
                    "r.source, p.model_name, p.failure_predicted, p.failure_prob, p.confidence, p.predicted_modes, p.risk_level "
                    "FROM predictions p JOIN sensor_readings r ON r.id=p.reading_id JOIN machines m ON m.id=p.machine_id "
                    f"WHERE {where} ORDER BY p.id DESC LIMIT %s OFFSET %s", (*p, limit, offset))
    total = db.query_one(f"SELECT COUNT(*) n FROM predictions p JOIN sensor_readings r ON r.id=p.reading_id WHERE {where}", p)["n"]
    return jsonify(rows=ser(rows), total=total)


@app.get("/api/analysis")
@auth.role_required("admin", "technician")
def analysis():
    need_ready()
    ds = json.loads((Config.MODEL_DIR / "analysis.json").read_text()) if (Config.MODEL_DIR / "analysis.json").exists() else {}
    per_machine = db.query("SELECT m.id, m.name, COUNT(sim_p.id) AS preds, COALESCE(SUM(sim_p.risk_level='critical'),0) AS critical, "
                           "COALESCE(SUM(sim_p.risk_level='high'),0) AS high, COALESCE(SUM(sim_p.risk_level='warning'),0) AS warning, "
                           "COALESCE(SUM(sim_p.twf_prob>=0.5),0) AS twf, COALESCE(SUM(sim_p.hdf_prob>=0.5),0) AS hdf, COALESCE(SUM(sim_p.pwf_prob>=0.5),0) AS pwf, "
                           "COALESCE(SUM(sim_p.osf_prob>=0.5),0) AS osf, COALESCE(SUM(sim_p.rnf_prob>=0.5),0) AS rnf "
                           "FROM machines m LEFT JOIN ("
                           "SELECT p.id, p.machine_id, p.risk_level, p.twf_prob, p.hdf_prob, p.pwf_prob, p.osf_prob, p.rnf_prob "
                           "FROM predictions p JOIN sensor_readings r ON r.id=p.reading_id WHERE r.source='simulation'"
                           ") sim_p ON sim_p.machine_id=m.id GROUP BY m.id, m.name ORDER BY m.id")
    alerts_by_code = db.query("SELECT fault_code, severity, COUNT(*) n FROM alerts GROUP BY fault_code, severity ORDER BY fault_code")
    return jsonify(dataset=ds, per_machine=[{k: (int(v) if isinstance(v, (int, float)) or hasattr(v, "__int__") and k not in ("id", "name") else v) for k, v in r.items()} for r in per_machine],
                   alerts_by_code=alerts_by_code, feature_importance=predictor.metrics.get("models", {}).get(predictor.active, {}).get("failure", {}).get("feature_importance", {}))


@app.get("/api/reports")
@auth.role_required("admin", "technician")
def reports_list():
    return jsonify(reports=ser(db.query("SELECT * FROM reports ORDER BY id DESC LIMIT 50")))


@app.post("/api/reports/generate")
@auth.role_required("admin", "technician")
def reports_generate():
    need_ready()
    d = body()
    kind = d.get("type")
    if kind == "pdf":
        name, title, _ = reports_gen.make_pdf(predictor)
        scope = "full"
    elif kind == "csv":
        scope = d.get("scope", "predictions")
        name, title, _ = reports_gen.make_csv(scope)
    else:
        raise ValueError("type must be 'pdf' or 'csv'")
    rid = db.execute("INSERT INTO reports (title, report_type, scope, file_name) VALUES (%s,%s,%s,%s)", (title, kind, scope, name))
    return jsonify(id=rid, title=title, file_name=name)


@app.get("/api/reports/<int:rid>/download")
@auth.role_required("admin", "technician")
def reports_download(rid):
    row = db.query_one("SELECT file_name FROM reports WHERE id=%s", (rid,))
    if not row:
        raise LookupError("Report not found")
    return send_from_directory(Config.REPORT_DIR, row["file_name"], as_attachment=True)


# ---------------- API: structured troubleshooting, feedback & escalation ----------------
@app.get("/api/troubleshoot/catalog")
@auth.login_required
def ts_catalog():
    allowed = set(auth.permitted_machine_ids())
    return jsonify(
        machines=[m for m in MACHINES if m["id"] in allowed],
        error_codes=[{"code": k, "title": v["title"]} for k, v in troubleshooting.ERROR_CATALOG.items()],
        gemini_configured=gemini_service.is_configured(),
    )


@app.get("/api/troubleshoot/cases")
@auth.login_required
def ts_cases_list():
    limit, offset = _page_bounds(50)
    allowed = auth.permitted_machine_ids()
    cases, total = troubleshooting.list_cases(
        machine_ids=allowed,
        status=request.args.get("status") or None,
        machine_id=request.args.get("machine_id") or None,
        search=request.args.get("q") or None,
        limit=limit,
        offset=offset,
    )
    return jsonify(cases=cases, total=total)


@app.post("/api/troubleshoot/cases")
@auth.role_required("admin", "operator")
def ts_cases_create():
    d = body()
    mid = (d.get("machine_id") or "").strip().upper()
    if mid in db.MACHINE_IDS and not auth.can_access_machine(mid):
        raise PermissionError("You do not have permission for this machine.")
    case = troubleshooting.create_case(g.user, d, sim=sim)
    return jsonify(case=case), 201


@app.get("/api/troubleshoot/cases/<int:cid>")
@auth.login_required
def ts_cases_get(cid):
    case = troubleshooting.get_case(cid)
    if not auth.can_access_machine(case["machine_id"]):
        raise PermissionError("You do not have permission for this machine.")
    return jsonify(case=case)


@app.post("/api/troubleshoot/cases/<int:cid>/feedback")
@auth.role_required("admin", "operator")
def ts_cases_feedback(cid):
    d = body()
    case = troubleshooting.get_case(cid)
    if not auth.can_access_machine(case["machine_id"]):
        raise PermissionError("You do not have permission for this machine.")
    updated = troubleshooting.submit_feedback(
        cid, g.user, outcome=d.get("outcome", ""), steps_tried=d.get("steps_tried") or [],
        feedback_text=d.get("feedback", ""), sim=sim,
    )
    return jsonify(case=updated)


@app.post("/api/troubleshoot/cases/<int:cid>/escalate")
@auth.role_required("admin", "operator")
def ts_cases_escalate(cid):
    d = body()
    case = troubleshooting.get_case(cid)
    if not auth.can_access_machine(case["machine_id"]):
        raise PermissionError("You do not have permission for this machine.")
    esc = troubleshooting.escalate_case(
        cid, g.user, priority=d.get("priority", "high"), reason=d.get("reason", ""),
        assigned_to=d.get("assigned_to") or None,
    )
    return jsonify(escalation=esc), 201


@app.get("/api/technicians")
@auth.login_required
def technicians_list():
    rows = db.query("SELECT id, username, full_name FROM users WHERE role='technician' AND is_active=1 ORDER BY full_name ASC")
    return jsonify(technicians=rows)


@app.get("/api/escalations")
@auth.login_required
def escalations_list():
    limit, offset = _page_bounds(50)
    rows, total = troubleshooting.list_escalations(
        user=g.user,
        status=request.args.get("status") or None,
        priority=request.args.get("priority") or None,
        machine_id=request.args.get("machine_id") or None,
        limit=limit,
        offset=offset,
    )
    return jsonify(escalations=rows, total=total)


@app.get("/api/escalations/<int:eid>")
@auth.login_required
def escalations_get(eid):
    esc = troubleshooting.get_escalation(eid)
    if g.user["role"] == "operator" and esc["requested_by"] != g.user["id"]:
        raise PermissionError("You can only view escalations you requested.")
    if g.user["role"] == "technician" and esc["assigned_to"] not in (None, g.user["id"]):
        raise PermissionError("This escalation is assigned to another technician.")
    return jsonify(escalation=esc)


@app.patch("/api/escalations/<int:eid>")
@auth.role_required("admin", "technician")
def escalations_update(eid):
    d = body()
    esc = troubleshooting.update_escalation(
        eid, g.user,
        new_status=d.get("status"),
        assigned_to=d.get("assigned_to") if "assigned_to" in d else None,
        technician_notes=d.get("technician_notes"),
        resolution_outcome=d.get("resolution_outcome"),
    )
    return jsonify(escalation=esc)


# ---------------- API: admin management ----------------
@app.get("/api/admin/users")
@auth.role_required("admin")
def admin_users_list():
    return jsonify(users=ser(auth.list_users(role=request.args.get("role") or None)))


@app.post("/api/admin/users")
@auth.role_required("admin")
def admin_users_create():
    d = body()
    user = auth.create_user(
        username=d.get("username"),
        full_name=d.get("full_name"),
        password=d.get("password"),
        role=d.get("role", "operator"),
        email=d.get("email"),
        assigned_machines=d.get("assigned_machines"),
    )
    return jsonify(user=ser(user)), 201


@app.patch("/api/admin/users/<int:uid>")
@auth.role_required("admin")
def admin_users_update(uid):
    d = body()
    if uid == g.user["id"] and d.get("is_active") is False:
        raise ValueError("You cannot deactivate your own account.")
    if uid == g.user["id"] and d.get("role") and d.get("role") != "admin":
        raise ValueError("You cannot remove your own admin role.")
    user = auth.update_user(
        uid,
        role=d.get("role"),
        is_active=d.get("is_active") if "is_active" in d else None,
        full_name=d.get("full_name"),
        email=d.get("email"),
        password=d.get("password"),
        assigned_machines=d.get("assigned_machines") if "assigned_machines" in d else None,
    )
    return jsonify(user=ser(user))


@app.get("/api/admin/machines")
@auth.role_required("admin")
def admin_machines_list():
    _reload_machines()
    return jsonify(machines=MACHINES)


@app.patch("/api/admin/machines/<mid>")
@auth.role_required("admin")
def admin_machines_update(mid):
    d = body()
    row = db.query_one("SELECT id FROM machines WHERE id=%s", (mid,))
    if not row:
        raise LookupError("Machine not found.")
    name = (d.get("name") or "").strip()
    ptype = (d.get("product_type") or "").strip().upper()
    desc = (d.get("description") or "").strip()
    if len(name) < 2 or len(name) > 60:
        raise ValueError("Machine name must be 2–60 characters.")
    if ptype not in ("L", "M", "H"):
        raise ValueError("Product type must be L, M, or H.")
    db.execute("UPDATE machines SET name=%s, product_type=%s, description=%s WHERE id=%s", (name, ptype, desc or None, mid))
    _reload_machines()
    return jsonify(machine=next(m for m in MACHINES if m["id"] == mid))


if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", 5000)), debug=False, threaded=True)
