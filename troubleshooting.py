"""Structured AI-assisted troubleshooting, Solved/Not-Solved feedback, alternative diagnosis & technician escalation."""
import json
import logging
import uuid
from datetime import datetime
import db
import gemini_service
import rag
from knowledge import FAULT_INFO, MACHINE_NOTES, sensor_indicators

log = logging.getLogger("fixmind.troubleshooting")

ERROR_CATALOG = {
    "TWF": {
        "title": "Tool Wear Failure (TWF)",
        "causes": [
            ("Worn or chipped cutting/grinding tool edge exceeding service life", "high"),
            ("Excessive feed rate or improper tool offset accelerating flank wear", "medium"),
            ("Inadequate lubrication/coolant delivery at tool-workpiece interface", "medium"),
        ],
        "operator_steps": [
            ("Inspect tool wear counter & visual edge", "Check tool wear readout and inspect the cutting/grinding edge safely after full spindle stop.", "Verify machine is at full stop and safety door interlocked.", "Tool edge free of chipping/glazing; wear < 195 min.", "Confirm tool offset log matches installed tool.", "Never touch spindle or tool while powered or coasting."),
            ("Verify coolant nozzle alignment", "Confirm coolant flow reaches the cutting zone without blockage.", "Check pressure gauge and sight glass with guard closed.", "Steady coolant stream across tool tip.", "Observe chip colour and temperature stability.", "Keep splash guards closed during coolant pump test."),
        ],
        "tech_steps": [
            ("Replace worn tooling and recalibrate offsets", "Perform Lockout/Tagout (LOTO), replace tool insert/wheel, and run probe calibration.", "Measure tool runout and reset wear counter.", "Runout within tolerance and wear counter reset to 0.", "Perform dry-run cycle before production release.", "Technician only: apply LOTO before opening spindle guard."),
        ],
    },
    "HDF": {
        "title": "Heat Dissipation Failure (HDF)",
        "causes": [
            ("Insufficient process-to-ambient heat removal (< 8.6 K delta at low speed)", "high"),
            ("Clogged coolant filter, low coolant/hydraulic oil level, or fouled heat exchanger", "high"),
            ("Cooling fan failure or blocked enclosure ventilation", "medium"),
        ],
        "operator_steps": [
            ("Check coolant/oil level and external gauges", "Inspect coolant tank or hydraulic reservoir sight glass and verify temperature differential.", "Read air vs. process temperature sensors.", "Reservoir between MIN/MAX marks; delta >= 9.5 K.", "Monitor process temperature over 5 minutes.", "Do not open pressurized hot coolant or hydraulic caps."),
            ("Inspect intake filters and vents", "Visually check external fan grilles and air intake screens for dust/chip buildup.", "Clear external debris with brush/vacuum (never compressed air into seals).", "Unobstructed airflow through cooling fins.", "Confirm air temperature difference widens.", "Wear eye protection; keep hands away from fan guards."),
        ],
        "tech_steps": [
            ("Service cooling pump, internal filters, and heat exchanger", "Isolate power (LOTO), clean internal strainer/heat exchanger, and test coolant pump flow rate.", "Verify coolant pump current draw and thermostat switching.", "Flow rate and delta-T return to nominal profile.", "Log cooling loop pressure before returning to service.", "Technician only: requires LOTO and fluid containment."),
        ],
    },
    "PWF": {
        "title": "Power Failure (PWF)",
        "causes": [
            ("Mechanical power outside safe 3,500–9,000 W band (high torque overload or under-speed stall)", "high"),
            ("Mechanical binding, chip jam, or seized bearing increasing drive torque", "high"),
            ("Drive VFD / motor supply sag or phase imbalance", "medium"),
        ],
        "operator_steps": [
            ("Reduce feed/load and inspect work zone safely", "Stop feed cycle via normal cycle-stop and visually inspect for material jam or overloaded cut.", "Observe torque and RPM readings at idle.", "Torque returns toward nominal 30–50 Nm.", "Check workpiece clamping and cut depth settings.", "Never clear jams by hand with drive energized."),
            ("Verify spindle/drive speed profile", "Confirm programmed RPM matches job sheet and machine is not bogging down.", "Compare actual RPM vs. setpoint on HMI.", "RPM tracks setpoint within ±5%.", "Run light/no-load check if safe.", "Do not bypass drive overload trip settings."),
        ],
        "tech_steps": [
            ("Inspect drive motor, coupling, and VFD diagnostics", "Under LOTO, check motor insulation, drive fault buffer, belt/coupling tension, and bearing drag.", "Measure phase currents and mechanical free-spin resistance.", "Balanced phase current and power within 3,800–8,500 W.", "Verify E-stop and overload trip calibration.", "Technician only: high-voltage drive cabinet requires qualified electrical tech."),
        ],
    },
    "OSF": {
        "title": "Overstrain Failure (OSF)",
        "causes": [
            ("Combined tool wear × torque exceeds product-type strain limit (L:11k, M:12k, H:13k)", "high"),
            ("Dull tool generating excessive cutting resistance under heavy torque", "high"),
            ("Workpiece misalignment or loose fixture causing shock loading", "medium"),
        ],
        "operator_steps": [
            ("Stop feed and inspect fixture clamping", "Halt cycle safely and verify workpiece is seated flush and clamped securely.", "Check clamping pressure indicator and wear readout.", "No workpiece slip; wear × torque below 85% limit.", "Reduce depth-of-cut / feed override if restarting light test.", "Never adjust clamps while spindle or ram is active."),
        ],
        "tech_steps": [
            ("Replace worn tool and inspect drive/spindle alignment", "Perform LOTO, replace worn tool, inspect chuck/ram gibs, and verify torque limiter calibration.", "Test torque under controlled load step.", "Strain index remains well below product-type limit.", "Complete test part dimensional check.", "Technician only: requires LOTO and torque-check tooling."),
        ],
    },
    "RNF": {
        "title": "Random / Intermittent Anomaly (RNF)",
        "causes": [
            ("Intermittent sensor noise, loose transducer connector, or transient disturbance", "medium"),
            ("Unclassified mechanical or electrical anomaly not matching standard AI4I modes", "medium"),
        ],
        "operator_steps": [
            ("Perform visual and sensory walk-around", "Check for unusual vibration, noise, loose external sensor cables, or leaks without opening guarded panels.", "Compare HMI readings with secondary gauges.", "Readings steady and consistent with operation.", "Monitor for recurrence during controlled idle run.", "Stop machine immediately via E-stop if smoke, sparks, or severe knock occurs."),
        ],
        "tech_steps": [
            ("Diagnostic sensor & wiring sweep", "Under LOTO, inspect transducer shielding, terminal tightness, and log raw PLC waveforms.", "Run sensor continuity and ground-loop check.", "Zero intermittent spikes over 10-minute verification.", "Document findings in maintenance log.", "Technician only: electrical panel inspection requires LOTO."),
        ],
    },
}

SYMPTOM_KEYWORDS = {
    "HDF": ("heat", "hot", "temp", "coolant", "cooling", "overheat", "fan", "thermal", "radiator", "chiller"),
    "PWF": ("power", "overload", "torque", "stall", "trip", "breaker", "vfd", "motor", "current", "jam", "voltage"),
    "OSF": ("strain", "overstrain", "clamp", "heavy", "load", "vibration", "chatter", "binding", "pressure"),
    "TWF": ("wear", "tool", "dull", "chipped", "surface", "finish", "burr", "wheel", "glazing", "spindle"),
    "RNF": ("intermittent", "noise", "flicker", "erratic", "random", "sensor", "spike"),
}

SAFETY_FOOTER = (
    "Safety rule: Never bypass interlocks, light curtains, guards, or overload relays. "
    "Perform Lockout/Tagout (LOTO) before any mechanical/electrical disassembly."
)


def _ser(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, dict):
        return {k: _ser(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_ser(x) for x in v]
    return v


def _infer_fault_codes(error_code, symptoms, observed, ml_snap):
    scores = {k: 0.0 for k in ERROR_CATALOG}
    ec = (error_code or "").upper().strip()
    for code in ERROR_CATALOG:
        if code in ec:
            scores[code] += 4.0
    text = f"{ec} {symptoms} {observed}".lower()
    for code, kws in SYMPTOM_KEYWORDS.items():
        for kw in kws:
            if kw in text:
                scores[code] += 1.2
    if ml_snap and ml_snap.get("prediction"):
        pr = ml_snap["prediction"]
        for mode, p in (pr.get("mode_probs") or {}).items():
            if mode in scores:
                scores[mode] += float(p) * 3.0
    if ml_snap and ml_snap.get("reading"):
        for code, _ in sensor_indicators(ml_snap["reading"], ml_snap.get("product_type", "M")):
            if code in scores:
                scores[code] += 1.5
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    return ranked


def _collect_context(machine_id, sim=None, alert_id=None):
    machine = db.query_one("SELECT id, name, product_type, description FROM machines WHERE id=%s", (machine_id,))
    if not machine:
        raise LookupError(f"Unknown machine '{machine_id}'")

    ml_snap = None
    if sim:
        snap_m = next((x for x in sim.snapshot().get("machines", []) if x["id"] == machine_id), None)
        if snap_m and snap_m.get("reading"):
            ml_snap = {
                "product_type": snap_m["product_type"],
                "reading": snap_m["reading"],
                "prediction": snap_m["prediction"],
                "level": snap_m["level"],
                "source": "live_simulator",
            }
    if not ml_snap:
        latest = db.query_one(
            "SELECT p.id AS prediction_id, p.model_name, p.failure_predicted, p.failure_prob, p.confidence, "
            "p.twf_prob, p.hdf_prob, p.pwf_prob, p.osf_prob, p.rnf_prob, p.predicted_modes, p.risk_level, "
            "r.air_temp_k, r.process_temp_k, r.rpm, r.torque_nm, r.tool_wear_min, r.source "
            "FROM predictions p JOIN sensor_readings r ON r.id=p.reading_id "
            "WHERE p.machine_id=%s ORDER BY p.id DESC LIMIT 1",
            (machine_id,),
        )
        if latest:
            ml_snap = {
                "product_type": machine["product_type"],
                "reading": {
                    "air_temp_k": latest["air_temp_k"],
                    "process_temp_k": latest["process_temp_k"],
                    "rpm": latest["rpm"],
                    "torque_nm": latest["torque_nm"],
                    "tool_wear_min": latest["tool_wear_min"],
                },
                "prediction": {
                    "prediction_id": latest["prediction_id"],
                    "model": latest["model_name"],
                    "failure_predicted": bool(latest["failure_predicted"]),
                    "failure_prob": float(latest["failure_prob"]),
                    "confidence": float(latest["confidence"]),
                    "mode_probs": {
                        "TWF": float(latest["twf_prob"]),
                        "HDF": float(latest["hdf_prob"]),
                        "PWF": float(latest["pwf_prob"]),
                        "OSF": float(latest["osf_prob"]),
                        "RNF": float(latest["rnf_prob"]),
                    },
                    "predicted_modes": [m for m in (latest["predicted_modes"] or "").split(",") if m],
                },
                "level": latest["risk_level"],
                "source": latest["source"],
            }

    alert = None
    if alert_id:
        alert = db.query_one("SELECT * FROM alerts WHERE id=%s", (int(alert_id),))
        if not alert:
            raise LookupError("Referenced alert not found")

    recent_alerts = db.query(
        "SELECT id, fault_code, fault_type, severity, status, failure_prob, first_seen "
        "FROM alerts WHERE machine_id=%s ORDER BY id DESC LIMIT 5",
        (machine_id,),
    )
    prior_cases = db.query(
        "SELECT case_code, error_code, most_likely_fault, status, final_resolution, created_at "
        "FROM troubleshooting_cases WHERE machine_id=%s ORDER BY id DESC LIMIT 5",
        (machine_id,),
    )
    return machine, ml_snap, alert, recent_alerts, prior_cases


def _rule_diagnose(machine, error_code, symptoms, observed, ml_snap, evidence, excluded_causes=None, excluded_steps=None, attempt_no=1):
    excluded_causes = {c.lower() for c in (excluded_causes or [])}
    excluded_steps = {s.lower() for s in (excluded_steps or [])}

    ranked_codes = _infer_fault_codes(error_code, symptoms, observed, ml_snap)
    # On alternative attempts, prioritize secondary fault modes whose primary causes aren't already exhausted
    chosen_code = ranked_codes[0][0]
    if attempt_no > 1:
        for code, sc in ranked_codes:
            entry = ERROR_CATALOG[code]
            remaining = [c for c, _ in entry["causes"] if c.lower() not in excluded_causes]
            if remaining:
                chosen_code = code
                break

    cat = ERROR_CATALOG[chosen_code]
    top_score = ranked_codes[0][1]
    confidence_label = "high" if top_score >= 4.0 and attempt_no == 1 else ("medium" if top_score >= 2.0 else "low")
    confidence_note = (
        f"Rule-engine + {'ML/sensor + ' if ml_snap else ''}{'manual evidence' if evidence else 'domain catalog'} "
        f"(confidence: {confidence_label}; Gemini offline fallback)"
    )

    root_causes = []
    for code, sc in ranked_codes[:3]:
        for cause_txt, lik in ERROR_CATALOG[code]["causes"]:
            is_excl = cause_txt.lower() in excluded_causes
            root_causes.append({
                "cause": f"[{code}] {cause_txt}",
                "likelihood": "excluded" if is_excl else ("high" if code == chosen_code and lik == "high" else "medium" if sc >= 1.5 else "low"),
                "rationale": (
                    "Previously marked unsuccessful by operator." if is_excl else
                    f"Aligned with error '{error_code}' / symptoms" + (" and ML mode score" if ml_snap else "") + "."
                ),
                "excluded": is_excl,
            })
            if len(root_causes) >= 5:
                break
        if len(root_causes) >= 5:
            break

    steps = []
    step_no = 1
    machine_note = MACHINE_NOTES.get(machine["id"], "")
    # Add operator-level checks first, skipping previously tried steps when generating alternatives
    for code, _ in ranked_codes:
        if len(steps) >= 5:
            break
        if code != chosen_code and attempt_no == 1:
            continue
        for title, instr, chk, obs, ver, warn in ERROR_CATALOG[code]["operator_steps"]:
            if title.lower() in excluded_steps:
                continue
            steps.append({
                "step_no": step_no,
                "title": title,
                "instruction": f"{instr} {machine_note}".strip() if step_no == 1 and machine_note else instr,
                "check": chk,
                "expected_observation": obs,
                "verification": ver,
                "safety_level": "operator",
                "safety_warning": warn,
            })
            step_no += 1
        for title, instr, chk, obs, ver, warn in ERROR_CATALOG[code]["tech_steps"]:
            if title.lower() in excluded_steps:
                continue
            steps.append({
                "step_no": step_no,
                "title": title,
                "instruction": instr,
                "check": chk,
                "expected_observation": obs,
                "verification": ver,
                "safety_level": "technician",
                "safety_warning": warn,
            })
            step_no += 1

    if not steps:
        # Fallback if all catalog steps were already attempted
        steps.append({
            "step_no": 1,
            "title": "Escalate for deep technician inspection",
            "instruction": "All standard operator checks have been attempted without resolving the issue. Halt machine operation safely and escalate to a qualified maintenance technician.",
            "check": "Confirm machine is stopped in a safe parked state.",
            "expected_observation": "Machine isolated and awaiting maintenance.",
            "verification": "Create escalation ticket with full attempted step history.",
            "safety_level": "technician",
            "safety_warning": SAFETY_FOOTER,
        })

    if evidence:
        steps.append({
            "step_no": len(steps) + 1,
            "title": f"Cross-check manual procedure ({evidence[0]['source']}, p.{evidence[0]['page']})",
            "instruction": f"Review retrieved manual guidance: {evidence[0]['text'][:280]}",
            "check": "Match manual tolerances against observed machine behaviour.",
            "expected_observation": "Parameters fall within OEM manual specification.",
            "verification": "Confirm reading stability over 3 minutes.",
            "safety_level": "operator",
            "safety_warning": SAFETY_FOOTER,
        })

    return {
        "most_likely_fault": cat["title"] if attempt_no == 1 else f"Alternative focus: {cat['title']}",
        "confidence_label": confidence_label,
        "confidence_note": confidence_note,
        "root_causes": root_causes,
        "steps": steps,
    }, "rule_engine"


def _run_diagnosis(machine, error_code, symptoms, observed, operator_notes, ml_snap, recent_alerts, prior_cases, excluded_causes=None, excluded_steps=None, attempt_no=1, feedback_history=None):
    query = f"{machine['name']} {error_code} {symptoms} {observed}"
    if attempt_no > 1 and feedback_history:
        query += " alternative repair inspection " + " ".join(feedback_history)
    evidence = rag.index.search(query, 5 if attempt_no > 1 else 4)

    prompt_payload = {
        "machine": machine,
        "error_code": error_code,
        "symptoms": symptoms,
        "observed_behaviour": observed,
        "operator_notes": operator_notes,
        "latest_ml_and_sensors": ml_snap,
        "recent_alerts": _ser(recent_alerts),
        "prior_cases": _ser(prior_cases),
        "attempt_no": attempt_no,
        "excluded_hypotheses": excluded_causes or [],
        "already_tried_steps": excluded_steps or [],
        "prior_operator_feedback": feedback_history or [],
        "manual_evidence": [{"ref": f"[{i+1}]", "source": e["source"], "page": e["page"], "text": e["text"]} for i, e in enumerate(evidence)],
        "required_json_schema": {
            "most_likely_fault": "string",
            "confidence_label": "low|medium|high",
            "confidence_note": "string explaining supporting evidence and uncertainty",
            "root_causes": [{"cause": "string", "likelihood": "high|medium|low", "rationale": "string with [ref] citations", "excluded": False}],
            "steps": [{"step_no": 1, "title": "string", "instruction": "string", "check": "string", "expected_observation": "string", "verification": "string", "safety_level": "operator|technician", "safety_warning": "string"}],
        },
    }

    ai_diag, answered_by = gemini_service.diagnose_fault(json.dumps(prompt_payload, default=str))
    if ai_diag:
        conf = ai_diag.get("confidence_label", "medium").lower()
        if conf not in ("low", "medium", "high"):
            conf = "medium"
        ai_diag["confidence_label"] = conf
        ai_diag.setdefault("confidence_note", "Generated by Gemini AI using machine telemetry and manual evidence.")
        ai_diag.setdefault("root_causes", [])
        return ai_diag, evidence, "gemini"

    rule_diag, _ = _rule_diagnose(
        machine, error_code, symptoms, observed, ml_snap, evidence,
        excluded_causes=excluded_causes, excluded_steps=excluded_steps, attempt_no=attempt_no,
    )
    return rule_diag, evidence, "rule_engine"


def create_case(user, data, sim=None):
    machine_id = (data.get("machine_id") or "").strip().upper()
    machine_type = (data.get("machine_type") or "").strip().upper()
    error_code = (data.get("error_code") or "").strip()
    symptoms = (data.get("symptoms") or "").strip()
    observed = (data.get("observed_behaviour") or "").strip()
    notes = (data.get("operator_notes") or "").strip()
    alert_id = data.get("alert_id") or None

    if machine_id not in db.MACHINE_IDS:
        raise ValueError("Please select a valid Machine ID (MCH-001 to MCH-005).")
    if len(error_code) < 2 or len(error_code) > 40:
        raise ValueError("Error code is required (2–40 characters).")
    if len(symptoms) < 5 or len(symptoms) > 1500:
        raise ValueError("Please describe observed symptoms (at least 5 characters).")
    if len(observed) < 5 or len(observed) > 1500:
        raise ValueError("Please describe observed machine behaviour (at least 5 characters).")

    machine, ml_snap, alert, recent_alerts, prior_cases = _collect_context(machine_id, sim=sim, alert_id=alert_id)
    if machine_type and machine_type not in ("L", "M", "H"):
        raise ValueError("Machine type must be L, M, or H.")
    mtype = machine_type or machine["product_type"]

    diag, evidence, answered_by = _run_diagnosis(
        machine, error_code, symptoms, observed, notes, ml_snap, recent_alerts, prior_cases, attempt_no=1
    )
    case_code = f"FM-{datetime.utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
    pred_id = (ml_snap or {}).get("prediction", {}).get("prediction_id")

    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO troubleshooting_cases "
            "(case_code, machine_id, machine_type, reported_by, alert_id, prediction_id, error_code, symptoms, "
            "observed_behaviour, operator_notes, status, current_attempt_no, most_likely_fault, confidence_label) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'in_progress',1,%s,%s)",
            (case_code, machine_id, mtype, user["id"], int(alert_id) if alert_id else None, pred_id,
             error_code, symptoms, observed, notes or None, diag["most_likely_fault"][:120], diag["confidence_label"]),
        )
        case_id = cur.lastrowid
        cur.execute(
            "INSERT INTO troubleshooting_attempts "
            "(case_id, attempt_no, diagnosis_type, most_likely_fault, confidence_note, root_causes_json, steps_json, "
            "evidence_json, ml_snapshot_json, answered_by) VALUES (%s,1,'initial',%s,%s,%s,%s,%s,%s,%s)",
            (case_id, diag["most_likely_fault"][:120], diag["confidence_note"][:255],
             json.dumps(diag["root_causes"]), json.dumps(diag["steps"]),
             json.dumps(evidence), json.dumps(ml_snap), answered_by),
        )
    return get_case(case_id)


def _hydrate_attempt(row):
    a = _ser(dict(row))
    for src, dst in (("root_causes_json", "root_causes"), ("steps_json", "steps"), ("evidence_json", "evidence"),
                     ("ml_snapshot_json", "ml_snapshot"), ("steps_tried_json", "steps_tried")):
        raw = a.pop(src, None)
        try:
            a[dst] = json.loads(raw) if raw else ([] if dst != "ml_snapshot" else None)
        except (TypeError, ValueError):
            a[dst] = [] if dst != "ml_snapshot" else None
    return a


def get_case(case_id):
    row = db.query_one(
        "SELECT c.*, m.name AS machine_name, u.full_name AS reporter_name, u.username AS reporter_username "
        "FROM troubleshooting_cases c JOIN machines m ON m.id=c.machine_id "
        "LEFT JOIN users u ON u.id=c.reported_by WHERE c.id=%s",
        (int(case_id),),
    )
    if not row:
        raise LookupError("Troubleshooting case not found.")
    attempts = db.query("SELECT * FROM troubleshooting_attempts WHERE case_id=%s ORDER BY attempt_no ASC", (int(case_id),))
    escs = db.query(
        "SELECT e.*, req.full_name AS requester_name, tech.full_name AS technician_name "
        "FROM escalations e LEFT JOIN users req ON req.id=e.requested_by "
        "LEFT JOIN users tech ON tech.id=e.assigned_to WHERE e.case_id=%s ORDER BY e.id DESC",
        (int(case_id),),
    )
    out = _ser(dict(row))
    out["attempts"] = [_hydrate_attempt(a) for a in attempts]
    out["escalations"] = [_hydrate_escalation(e) for e in escs]
    return out


def list_cases(machine_ids=None, status=None, machine_id=None, search=None, limit=50, offset=0):
    q, p = ["1=1"], []
    if machine_ids is not None:
        if not machine_ids:
            return [], 0
        placeholders = ",".join(["%s"] * len(machine_ids))
        q.append(f"c.machine_id IN ({placeholders})")
        p.extend(machine_ids)
    if status:
        q.append("c.status=%s")
        p.append(status)
    if machine_id:
        q.append("c.machine_id=%s")
        p.append(machine_id)
    if search:
        like = f"%{search.strip()}%"
        q.append("(c.case_code LIKE %s OR c.error_code LIKE %s OR c.symptoms LIKE %s OR c.most_likely_fault LIKE %s)")
        p.extend([like, like, like, like])
    where = " AND ".join(q)
    rows = db.query(
        f"SELECT c.*, m.name AS machine_name, u.full_name AS reporter_name "
        f"FROM troubleshooting_cases c JOIN machines m ON m.id=c.machine_id "
        f"LEFT JOIN users u ON u.id=c.reported_by WHERE {where} ORDER BY c.id DESC LIMIT %s OFFSET %s",
        (*p, limit, offset),
    )
    total = db.query_one(f"SELECT COUNT(*) AS n FROM troubleshooting_cases c WHERE {where}", p)["n"]
    return _ser([dict(r) for r in rows]), int(total)


def submit_feedback(case_id, user, outcome, steps_tried=None, feedback_text="", sim=None):
    if outcome not in ("solved", "not_solved"):
        raise ValueError("Outcome must be 'solved' or 'not_solved'.")
    case = get_case(case_id)
    if case["status"] in ("solved", "closed"):
        raise ValueError(f"Case is already {case['status']}.")
    attempts = case["attempts"]
    if not attempts:
        raise ValueError("No diagnosis attempt found for this case.")
    latest = attempts[-1]
    tried = [str(s).strip() for s in (steps_tried or []) if str(s).strip()]
    fb = (feedback_text or "").strip()

    if outcome == "solved":
        res_summary = fb or f"Solved on attempt #{latest['attempt_no']}: {latest['most_likely_fault']}"
        with db.transaction() as cur:
            cur.execute(
                "UPDATE troubleshooting_attempts SET outcome='solved', steps_tried_json=%s, operator_feedback=%s, feedback_at=NOW() WHERE id=%s",
                (json.dumps(tried), fb or None, latest["id"]),
            )
            cur.execute(
                "UPDATE troubleshooting_cases SET status='solved', final_resolution=%s, resolved_by=%s, resolved_at=NOW() WHERE id=%s",
                (res_summary, user["id"], int(case_id)),
            )
        return get_case(case_id)

    # Not Solved -> record failed attempt and automatically generate alternative diagnosis
    excluded_causes = []
    excluded_steps = []
    feedback_hist = []
    for a in attempts:
        for rc in a["root_causes"]:
            if rc.get("likelihood") == "high" or a["id"] == latest["id"]:
                c_txt = rc.get("cause", "")
                if "]" in c_txt:
                    c_txt = c_txt.split("]", 1)[1].strip()
                if c_txt:
                    excluded_causes.append(c_txt)
        for st in a["steps"]:
            if st.get("title"):
                excluded_steps.append(st["title"])
        if a.get("operator_feedback"):
            feedback_hist.append(a["operator_feedback"])
    for t in tried:
        excluded_steps.append(t)
    if fb:
        feedback_hist.append(fb)

    machine, ml_snap, _, recent_alerts, prior_cases = _collect_context(case["machine_id"], sim=sim, alert_id=case["alert_id"])
    next_no = latest["attempt_no"] + 1
    alt_diag, evidence, answered_by = _run_diagnosis(
        machine, case["error_code"], case["symptoms"], case["observed_behaviour"], case["operator_notes"] or "",
        ml_snap, recent_alerts, prior_cases,
        excluded_causes=excluded_causes, excluded_steps=excluded_steps, attempt_no=next_no, feedback_history=feedback_hist,
    )

    with db.transaction() as cur:
        cur.execute(
            "UPDATE troubleshooting_attempts SET outcome='not_solved', steps_tried_json=%s, operator_feedback=%s, feedback_at=NOW() WHERE id=%s",
            (json.dumps(tried), fb or None, latest["id"]),
        )
        cur.execute(
            "INSERT INTO troubleshooting_attempts "
            "(case_id, attempt_no, diagnosis_type, most_likely_fault, confidence_note, root_causes_json, steps_json, "
            "evidence_json, ml_snapshot_json, answered_by) VALUES (%s,%s,'alternative',%s,%s,%s,%s,%s,%s,%s)",
            (int(case_id), next_no, alt_diag["most_likely_fault"][:120], alt_diag["confidence_note"][:255],
             json.dumps(alt_diag["root_causes"]), json.dumps(alt_diag["steps"]),
             json.dumps(evidence), json.dumps(ml_snap), answered_by),
        )
        cur.execute(
            "UPDATE troubleshooting_cases SET status='not_solved', current_attempt_no=%s, most_likely_fault=%s, confidence_label=%s WHERE id=%s",
            (next_no, alt_diag["most_likely_fault"][:120], alt_diag["confidence_label"], int(case_id)),
        )
    return get_case(case_id)


def _hydrate_escalation(row):
    e = _ser(dict(row))
    raw = e.pop("handoff_summary_json", None)
    try:
        e["handoff_summary"] = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        e["handoff_summary"] = {}
    return e


def escalate_case(case_id, user, priority="high", reason="", assigned_to=None):
    if priority not in ("low", "medium", "high", "critical"):
        raise ValueError("Priority must be low, medium, high, or critical.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValueError("Please provide an escalation reason (at least 5 characters).")
    case = get_case(case_id)
    if case["status"] in ("solved", "closed"):
        raise ValueError(f"Cannot escalate a {case['status']} case.")

    existing_open = db.query_one(
        "SELECT id FROM escalations WHERE case_id=%s AND status IN ('open','in_progress') LIMIT 1", (int(case_id),)
    )
    if existing_open:
        raise ValueError("An open escalation ticket already exists for this troubleshooting case.")

    if assigned_to:
        tech = db.query_one("SELECT id, role, is_active FROM users WHERE id=%s", (int(assigned_to),))
        if not tech or tech["role"] != "technician" or not tech["is_active"]:
            raise ValueError("Assigned technician must be an active technician account.")

    latest_att = case["attempts"][-1] if case["attempts"] else None
    handoff = {
        "case_code": case["case_code"],
        "machine_id": case["machine_id"],
        "machine_name": case["machine_name"],
        "machine_type": case["machine_type"],
        "error_code": case["error_code"],
        "symptoms": case["symptoms"],
        "observed_behaviour": case["observed_behaviour"],
        "latest_diagnosis": latest_att["most_likely_fault"] if latest_att else case["most_likely_fault"],
        "ml_prediction": latest_att["ml_snapshot"] if latest_att else None,
        "previous_attempts": [
            {
                "attempt_no": a["attempt_no"],
                "diagnosis_type": a["diagnosis_type"],
                "diagnosis": a["most_likely_fault"],
                "steps_tried": a["steps_tried"],
                "outcome": a["outcome"],
                "operator_feedback": a["operator_feedback"],
            }
            for a in case["attempts"]
        ],
    }
    ticket_code = f"ESC-{datetime.utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"

    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO escalations (ticket_code, case_id, machine_id, requested_by, assigned_to, priority, status, reason, handoff_summary_json) "
            "VALUES (%s,%s,%s,%s,%s,%s,'open',%s,%s)",
            (ticket_code, int(case_id), case["machine_id"], user["id"], int(assigned_to) if assigned_to else None,
             priority, reason, json.dumps(handoff)),
        )
        eid = cur.lastrowid
        cur.execute("UPDATE troubleshooting_cases SET status='escalated' WHERE id=%s", (int(case_id),))
    return get_escalation(eid)


def get_escalation(esc_id):
    row = db.query_one(
        "SELECT e.*, c.case_code, c.error_code, c.symptoms, m.name AS machine_name, "
        "req.full_name AS requester_name, tech.full_name AS technician_name "
        "FROM escalations e JOIN troubleshooting_cases c ON c.id=e.case_id "
        "JOIN machines m ON m.id=e.machine_id "
        "LEFT JOIN users req ON req.id=e.requested_by "
        "LEFT JOIN users tech ON tech.id=e.assigned_to WHERE e.id=%s",
        (int(esc_id),),
    )
    if not row:
        raise LookupError("Escalation ticket not found.")
    return _hydrate_escalation(row)


def list_escalations(user=None, status=None, priority=None, machine_id=None, limit=50, offset=0):
    q, p = ["1=1"], []
    if user and user["role"] == "technician":
        # Technicians see tickets assigned to them or unassigned open tickets in queue
        q.append("(e.assigned_to=%s OR e.assigned_to IS NULL)")
        p.append(user["id"])
    elif user and user["role"] == "operator":
        q.append("e.requested_by=%s")
        p.append(user["id"])
    if status:
        q.append("e.status=%s")
        p.append(status)
    if priority:
        q.append("e.priority=%s")
        p.append(priority)
    if machine_id:
        q.append("e.machine_id=%s")
        p.append(machine_id)
    where = " AND ".join(q)
    rows = db.query(
        f"SELECT e.*, c.case_code, c.error_code, m.name AS machine_name, "
        f"req.full_name AS requester_name, tech.full_name AS technician_name "
        f"FROM escalations e JOIN troubleshooting_cases c ON c.id=e.case_id "
        f"JOIN machines m ON m.id=e.machine_id "
        f"LEFT JOIN users req ON req.id=e.requested_by "
        f"LEFT JOIN users tech ON tech.id=e.assigned_to "
        f"WHERE {where} ORDER BY FIELD(e.status,'open','in_progress','resolved'), FIELD(e.priority,'critical','high','medium','low'), e.id DESC "
        f"LIMIT %s OFFSET %s",
        (*p, limit, offset),
    )
    total = db.query_one(f"SELECT COUNT(*) AS n FROM escalations e WHERE {where}", p)["n"]
    return [_hydrate_escalation(r) for r in rows], int(total)


def update_escalation(esc_id, actor, new_status=None, assigned_to=None, technician_notes=None, resolution_outcome=None):
    esc = get_escalation(esc_id)
    updates, params = [], []

    if assigned_to is not None:
        if actor["role"] not in ("admin", "technician"):
            raise PermissionError("Only admins or technicians can assign tickets.")
        if assigned_to == "" or assigned_to is None:
            updates.append("assigned_to=NULL")
        else:
            tech = db.query_one("SELECT id, role, is_active FROM users WHERE id=%s", (int(assigned_to),))
            if not tech or tech["role"] != "technician" or not tech["is_active"]:
                raise ValueError("Assignee must be an active technician.")
            updates.append("assigned_to=%s")
            params.append(int(assigned_to))

    if technician_notes is not None:
        updates.append("technician_notes=%s")
        params.append(technician_notes.strip() or None)

    target_status = new_status or esc["status"]
    if new_status is not None:
        if new_status not in ("open", "in_progress", "resolved"):
            raise ValueError("Escalation status must be open, in_progress, or resolved.")
        allowed = {"open": {"open", "in_progress", "resolved"}, "in_progress": {"in_progress", "resolved"}, "resolved": {"resolved"}}
        if new_status not in allowed[esc["status"]]:
            raise ValueError(f"Cannot transition escalation from '{esc['status']}' to '{new_status}'.")
        if new_status == "resolved":
            out = (resolution_outcome or esc.get("resolution_outcome") or "").strip()
            if len(out) < 5:
                raise ValueError("Please provide repair/resolution outcome notes (at least 5 characters).")
            updates.extend(["status='resolved'", "resolution_outcome=%s", "resolved_at=NOW()"])
            params.append(out)
        else:
            updates.append("status=%s")
            params.append(new_status)
            if new_status == "in_progress" and not esc.get("assigned_to") and actor["role"] == "technician" and assigned_to is None:
                updates.append("assigned_to=%s")
                params.append(actor["id"])
    elif resolution_outcome is not None:
        updates.append("resolution_outcome=%s")
        params.append(resolution_outcome.strip() or None)

    if not updates:
        return esc

    with db.transaction() as cur:
        cur.execute(f"UPDATE escalations SET {', '.join(updates)} WHERE id=%s", (*params, int(esc_id)))
        if target_status == "resolved":
            final_res = (resolution_outcome or esc.get("resolution_outcome") or "Resolved by maintenance technician.").strip()
            cur.execute(
                "UPDATE troubleshooting_cases SET status='closed', final_resolution=%s, resolved_by=%s, resolved_at=NOW() WHERE id=%s",
                (final_res, actor["id"], esc["case_id"]),
            )
    return get_escalation(esc_id)
