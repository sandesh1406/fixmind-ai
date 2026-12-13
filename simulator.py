"""Five-machine sensor SIMULATOR. All readings are synthetic (random-walk around per-machine profiles).
Predictions for each machine come from the trained ML models, never from the scenario label."""
import logging
import random
import threading
import time
import uuid
from collections import deque
import numpy as np
import db
from config import Config
from knowledge import LIMITS_STRAIN

log = logging.getLogger("fixmind.sim")

PROFILES = {  # nominal operating point per machine (AI4I-like ranges)
    "MCH-001": dict(air=299.5, rpm=1550, torque=38, wear=40, rate=0.9),
    "MCH-002": dict(air=300.2, rpm=1480, torque=44, wear=110, rate=0.8),
    "MCH-003": dict(air=301.0, rpm=1420, torque=50, wear=30, rate=0.6),
    "MCH-004": dict(air=298.8, rpm=1600, torque=35, wear=70, rate=0.7),
    "MCH-005": dict(air=300.6, rpm=1700, torque=32, wear=150, rate=1.0),
}
SCENARIOS = {
    "cooling_fault": "Cooling fault (low heat dissipation)",
    "overload": "Drive overload (high torque)",
    "overstrain": "Overstrain (worn tool + high torque)",
    "tool_wear": "Accelerated tool wear",
}
RAMP, HOLD, RECOVER = 6, 20, 5   # ticks


class Simulator:
    def __init__(self, machines, predictor, engine):
        self.machines = {m["id"]: m for m in machines}
        self.predictor = predictor
        self.engine = engine
        self.lock = threading.RLock()
        self.running = False
        self.interval = Config.SIM_INTERVAL_S
        self.auto_faults = True
        self.thread = None
        self.stop_evt = threading.Event()
        self.last_error = None
        self.reset_state(clear_db_alerts=False)

    # ---------- state ----------
    def reset_state(self, clear_db_alerts=True):
        with self.lock:
            self.run_id = uuid.uuid4().hex[:12]
            self.tick = 0
            self.rng = random.Random()
            self.m = {}
            for mid, p in PROFILES.items():
                self.m[mid] = {
                    "air": p["air"], "rpm": p["rpm"], "torque": p["torque"], "wear": float(p["wear"]), "diff": 10.0,
                    "scenario": None, "sc_tick": 0, "events": deque(maxlen=5),
                    "latest": None, "pred": None, "level": "normal",
                    "history": deque(maxlen=120),
                }
        if clear_db_alerts:
            try:
                self.engine.close_all("reset")
            except db.DBError as e:
                log.error("DB error during reset: %s", e)
                self.last_error = "Database unavailable; see server log"

    # ---------- control ----------
    def start(self):
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.stop_evt.clear()
            self.thread = threading.Thread(target=self._loop, daemon=True, name="simulator")
            self.thread.start()
            return True

    def stop(self):
        with self.lock:
            self.running = False
            self.stop_evt.set()

    def reset(self):
        self.stop()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=5)
        self.reset_state(clear_db_alerts=True)

    def set_interval(self, seconds):
        seconds = float(seconds)
        if not 0.5 <= seconds <= 10:
            raise ValueError("Interval must be between 0.5 and 10 seconds")
        self.interval = seconds

    def inject(self, machine_id, scenario):
        if machine_id not in self.m:
            raise ValueError("Unknown machine")
        if scenario != "none" and scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario. Choose from {list(SCENARIOS)} or 'none'")
        with self.lock:
            st = self.m[machine_id]
            if scenario == "none":
                if st["scenario"]:
                    st["sc_tick"] = RAMP + HOLD   # jump to recovery
                return
            st["scenario"], st["sc_tick"] = scenario, 0
            st["events"].appendleft(f"Simulation control: injected '{SCENARIOS[scenario]}'")

    # ---------- generation ----------
    def _scenario_blend(self, st):
        """0..1 effect strength for the active scenario (ramp -> hold -> recover); ends scenario when done."""
        if not st["scenario"]:
            return 0.0
        t = st["sc_tick"]
        st["sc_tick"] += 1
        if t < RAMP:
            return (t + 1) / RAMP
        if t < RAMP + HOLD:
            return 1.0
        if t < RAMP + HOLD + RECOVER:
            return 1.0 - (t - RAMP - HOLD + 1) / RECOVER
        if st["scenario"] in ("overstrain", "tool_wear"):
            st["wear"] = 8.0
            st["events"].appendleft("Simulated tool change performed (wear reset)")
        st["scenario"] = None
        return 0.0

    def _gen(self, mid):
        p, st, rng = PROFILES[mid], self.m[mid], self.rng
        ptype = self.machines[mid]["product_type"]
        f = self._scenario_blend(st)
        sc = st["scenario"]
        # slow ambient drift + sensor noise
        st["air"] += 0.15 * (p["air"] - st["air"]) + rng.gauss(0, 0.12)
        base_diff = 10.0 + rng.gauss(0, 0.35)
        base_rpm = p["rpm"] + rng.gauss(0, 35)
        base_torque = p["torque"] + rng.gauss(0, 2.2)
        wear_rate = p["rate"]
        diff, rpm, torque = base_diff, base_rpm, base_torque
        air_shift = 0.0
        if sc == "cooling_fault":
            # hot ambient + poor heat removal + slow drive; end-state stays inside the range seen in the AI4I data
            air_shift = f * 2.0
            diff = base_diff + f * (8.0 - 10.0)
            rpm = base_rpm + f * (1300 - p["rpm"])
        elif sc == "overload":
            torque = base_torque + f * (72 - p["torque"])
            rpm = base_rpm + f * (1500 - p["rpm"])
        elif sc == "overstrain":
            target_t = LIMITS_STRAIN[ptype] * 1.08 / 220.0
            torque = base_torque + f * (target_t - p["torque"])
            rpm = base_rpm + f * (1450 - p["rpm"])
            if st["wear"] < 218:
                wear_rate = p["rate"] + f * 6.0
        elif sc == "tool_wear":
            if st["wear"] < 212:
                wear_rate = p["rate"] + f * 8.0
        st["wear"] += wear_rate
        if st["wear"] >= 248 and not sc:       # normal end-of-life tool change
            st["wear"] = 5.0
            st["events"].appendleft("Simulated tool change performed (wear reset)")
        air = st["air"] + air_shift
        return {"ptype": ptype, "air_temp_k": air, "process_temp_k": air + diff, "rpm": max(rpm, 200.0),
                "torque_nm": max(torque, 1.0), "tool_wear_min": st["wear"]}

    def _maybe_auto_fault(self):
        if not self.auto_faults:
            return
        for mid, st in self.m.items():
            if not st["scenario"] and self.rng.random() < 0.004:
                self.inject(mid, self.rng.choice(list(SCENARIOS)))
                st["events"][0] = st["events"][0].replace("Simulation control", "Simulated random fault episode")

    # ---------- loop ----------
    def step(self):
        """One simulation tick for all five machines. Public so tests can drive it deterministically."""
        with self.lock:
            self._maybe_auto_fault()
            rows = {mid: self._gen(mid) for mid in PROFILES}
            self.tick += 1
            tick, run_id = self.tick, self.run_id
        preds = self.predictor.predict_batch(list(rows.values()))   # each machine predicted independently
        for (mid, r), pr in zip(rows.items(), preds):
            level = self.predictor.risk_level(pr)
            rid = pid = None
            event = None
            try:
                rid = db.execute(
                    "INSERT INTO sensor_readings (machine_id, air_temp_k, process_temp_k, rpm, torque_nm, tool_wear_min, source, run_id) "
                    "VALUES (%s,%s,%s,%s,%s,%s,'simulation',%s)",
                    (mid, r["air_temp_k"], r["process_temp_k"], r["rpm"], r["torque_nm"], r["tool_wear_min"], run_id))
                pid = db.execute(
                    "INSERT INTO predictions (reading_id, machine_id, model_name, failure_predicted, failure_prob, confidence, "
                    "twf_prob, hdf_prob, pwf_prob, osf_prob, rnf_prob, predicted_modes, risk_level) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (rid, mid, pr["model"], int(pr["failure_predicted"]), pr["failure_prob"], pr["confidence"],
                     pr["mode_probs"]["TWF"], pr["mode_probs"]["HDF"], pr["mode_probs"]["PWF"], pr["mode_probs"]["OSF"],
                     pr["mode_probs"]["RNF"], ",".join(pr["predicted_modes"]), level))
                level, event = self.engine.evaluate(self.machines[mid], r, pr, rid, pid, run_id)
                self.last_error = None
            except db.DBError as e:
                self.last_error = "Database unavailable; see server log"
                log.error("DB error during tick: %s", e)
            with self.lock:
                st = self.m[mid]
                st["latest"], st["pred"], st["level"] = r, pr, level
                st["history"].append({"t": tick, "ts": time.strftime("%H:%M:%S"), "air": round(r["air_temp_k"], 2),
                                      "proc": round(r["process_temp_k"], 2), "rpm": round(r["rpm"], 1),
                                      "torque": round(r["torque_nm"], 2), "wear": round(r["tool_wear_min"], 1),
                                      "pf": round(pr["failure_prob"], 4), "level": level})

    def _loop(self):
        while not self.stop_evt.is_set():
            t0 = time.time()
            try:
                self.step()
            except Exception:
                log.exception("simulation step failed")
                self.last_error = "Simulation step failed; see server log"
            self.stop_evt.wait(max(0.05, self.interval - (time.time() - t0)))

    # ---------- views ----------
    def snapshot(self):
        with self.lock:
            out = {"running": self.running, "tick": self.tick, "interval": self.interval, "run_id": self.run_id,
                   "auto_faults": self.auto_faults, "model": self.predictor.active, "error": self.last_error, "machines": []}
            for mid, st in self.m.items():
                mc = self.machines[mid]
                out["machines"].append({
                    "id": mid, "name": mc["name"], "product_type": mc["product_type"], "level": st["level"],
                    "reading": st["latest"], "prediction": st["pred"],
                    "scenario": SCENARIOS.get(st["scenario"]) if st["scenario"] else None,
                    "events": list(st["events"]),
                    "history": list(st["history"])[-60:],
                })
            return out

    def series(self, mid):
        with self.lock:
            return list(self.m[mid]["history"])
