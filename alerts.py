"""Automatic fault-alert engine: turns ML predictions into de-duplicated warning / high / critical alerts."""
import json
import logging
import threading
import time
import db
import gemini_service
from config import Config
from knowledge import FAULT_INFO, recommended_action, sensor_indicators
from ml.features import MODES

log = logging.getLogger("fixmind.alerts")
RANK = {"warning": 1, "high": 2, "critical": 3}
CONFIRM_TICKS = 2   # warnings / high-risk must persist this many ticks before an alert opens (debounce); critical is immediate


class AlertEngine:
    def __init__(self, predictor, rag_index=None):
        self.predictor = predictor
        self.rag = rag_index
        self.lock = threading.RLock()
        self.state = {}      # machine_id -> dict
        self.cooldown = {}   # (machine_id, code) -> unix time until which a re-alert is suppressed
        self.voice_enabled_generation = True

    # ---------- helpers ----------
    def _st(self, mid):
        return self.state.setdefault(mid, {"alert_id": None, "severity": None, "code": None,
                                           "lower": 0, "clear": 0, "pending": 0})

    @staticmethod
    def _snap(reading):
        return json.dumps({k: round(float(reading[k]), 2) for k in
                           ("air_temp_k", "process_temp_k", "rpm", "torque_nm", "tool_wear_min")})

    def classify(self, machine, reading, pred):
        """Returns (level, code, indicators). level in normal/warning/high/critical."""
        level = self.predictor.risk_level(pred)
        inds = sensor_indicators(reading, machine["product_type"])
        if level == "normal" and inds:
            level = "warning"          # abnormal sensors -> yellow warning (never critical)
        if level == "normal":
            return level, None, inds
        probs = pred["mode_probs"]
        top = max(probs, key=probs.get)
        cands = {m for m in MODES if probs[m] >= 0.5}
        ind_codes = {c for c, _ in inds}
        if level in ("critical", "high"):
            if cands:
                code = max(cands, key=probs.get)
            elif ind_codes:
                code = sorted(ind_codes, key=lambda c: -probs.get(c, 0))[0]
            else:
                code = top
        else:  # warning
            code = sorted(ind_codes, key=lambda c: -probs.get(c, 0))[0] if ind_codes else (top if probs[top] >= 0.05 else "SENSOR")
        # stickiness: keep the current fault code while it is still plausible, so the code doesn't flip-flop
        cur = self._st(machine["id"])["code"]
        if cur and cur != code and (cur in ind_codes or probs.get(cur, 0) >= 0.5 * max(probs[top], 0.01)) and cur in FAULT_INFO:
            code = cur
        return level, code, inds

    # ---------- main entry ----------
    def evaluate(self, machine, reading, pred, reading_id, prediction_id, run_id):
        mid = machine["id"]
        with self.lock:
            s = self._st(mid)
            level, code, inds = self.classify(machine, reading, pred)
            event = None
            if level == "normal":
                s["clear"] += 1
                s["pending"] = 0
                s["lower"] = 0
                if s["alert_id"] and s["clear"] >= Config.ALERT_CLEAR_TICKS:
                    self._close(s["alert_id"], "resolved", "system")
                    event = {"type": "cleared", "alert_id": s["alert_id"]}
                    s.update(alert_id=None, severity=None, code=None)
                return level, event
            s["clear"] = 0
            ctx = (machine, reading, pred, reading_id, prediction_id, run_id, level, code)
            if not s["alert_id"]:
                if time.time() < self.cooldown.get((mid, code), 0):
                    return level, {"type": "suppressed_cooldown"}
                s["pending"] += 1
                if level == "critical" or s["pending"] >= CONFIRM_TICKS:
                    event = self._open(s, *ctx)
                return level, event
            # an alert is already open for this machine
            if code == s["code"] and level == s["severity"]:
                s["lower"] = 0
                self._touch(s["alert_id"], reading, pred)
                return level, {"type": "ongoing", "alert_id": s["alert_id"]}   # duplicate suppressed
            if RANK[level] > RANK[s["severity"]] or (RANK[level] == RANK[s["severity"]] and code != s["code"]):
                self._close(s["alert_id"], "superseded", "severity_or_fault_change")
                event = self._open(s, *ctx)
                return level, event
            # lower severity than the open alert: wait a few ticks before downgrading (avoids flapping)
            s["lower"] += 1
            if s["lower"] >= Config.ALERT_DOWNGRADE_TICKS:
                self._close(s["alert_id"], "superseded", "severity_or_fault_change")
                event = self._open(s, *ctx)
            else:
                self._touch(s["alert_id"], reading, pred)
                event = {"type": "ongoing", "alert_id": s["alert_id"]}
            return level, event

    # ---------- persistence ----------
    def _open(self, s, machine, reading, pred, reading_id, prediction_id, run_id, level, code):
        info = FAULT_INFO.get(code, FAULT_INFO["SENSOR"])
        action = recommended_action(code, machine["id"])
        aid = db.execute(
            "INSERT INTO alerts (machine_id, machine_name, fault_code, fault_type, severity, failure_prob, readings_json, "
            "last_readings_json, recommended_action, reading_id, prediction_id, run_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (machine["id"], machine["name"], code, info["label"], level, pred["failure_prob"], self._snap(reading),
             self._snap(reading), action, reading_id, prediction_id, run_id))
        s.update(alert_id=aid, severity=level, code=code, lower=0, pending=0, clear=0)
        threading.Thread(target=self._make_voice, daemon=True, args=(aid, {
            "machine_id": machine["id"], "machine_name": machine["name"], "severity": level, "fault_code": code,
            "fault_type": info["label"], "failure_prob": pred["failure_prob"], "readings": reading,
            "recommended_action": action}), name=f"voice-{aid}").start()
        return {"type": "opened", "alert_id": aid, "severity": level, "code": code}

    def _make_voice(self, aid, ctx):
        """Runs in a background thread so the simulation never waits for Gemini."""
        try:
            if self.rag:
                q = f"{ctx['machine_name']} {ctx['fault_type']} {ctx['fault_code']} troubleshooting"
                ctx["evidence"] = [e["text"][:300] for e in self.rag.search(q, 1)]
            text, src = gemini_service.generate_voice_message(ctx)
        except Exception as e:
            log.exception("voice generation failed")
            text, src = gemini_service.template_voice(ctx), "template"
        try:
            db.execute("UPDATE alerts SET voice_message=%s, message_source=%s WHERE id=%s", (text, src, aid))
        except db.DBError:
            log.exception("could not save voice message")

    def _touch(self, aid, reading, pred):
        try:
            db.execute("UPDATE alerts SET occurrences=occurrences+1, last_seen=NOW(), last_readings_json=%s, failure_prob=%s WHERE id=%s",
                       (self._snap(reading), pred["failure_prob"], aid))
        except db.DBError:
            pass

    def _close(self, aid, status, by):
        db.execute("UPDATE alerts SET status=%s, resolved_at=NOW(), resolved_by=%s WHERE id=%s AND status IN ('active','acknowledged')",
                   (status, by, aid))

    # ---------- user actions ----------
    def acknowledge(self, aid):
        row = db.query_one("SELECT status FROM alerts WHERE id=%s", (aid,))
        if not row:
            raise LookupError("Alert not found")
        if row["status"] != "active":
            raise ValueError(f"Alert is already {row['status']}")
        db.execute("UPDATE alerts SET status='acknowledged', acknowledged_at=NOW() WHERE id=%s AND status='active'", (aid,))
        return True

    def resolve(self, aid):
        row = db.query_one("SELECT machine_id, fault_code, status FROM alerts WHERE id=%s", (aid,))
        if not row:
            raise LookupError("Alert not found")
        if row["status"] not in ("active", "acknowledged"):
            raise ValueError(f"Alert is already {row['status']}")
        with self.lock:
            self._close(aid, "resolved", "user")
            s = self._st(row["machine_id"])
            if s["alert_id"] == aid:
                s.update(alert_id=None, severity=None, code=None, lower=0, pending=0)
            self.cooldown[(row["machine_id"], row["fault_code"])] = time.time() + Config.ALERT_COOLDOWN_S
        return True

    def close_all(self, reason="reset"):
        with self.lock:
            db.execute("UPDATE alerts SET status='resolved', resolved_at=NOW(), resolved_by=%s WHERE status IN ('active','acknowledged')", (reason,))
            self.state.clear()
            self.cooldown.clear()
