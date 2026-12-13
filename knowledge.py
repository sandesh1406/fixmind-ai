"""Static domain knowledge: failure-mode descriptions, sensor risk indicators and baseline recommended actions.
These are *engineering rules of thumb* (based on the AI4I 2020 failure definitions), separate from ML output."""
from ml.features import MODE_LABELS

LIMITS_STRAIN = {"L": 11000, "M": 12000, "H": 13000}   # tool wear [min] x torque [Nm] overstrain limits (AI4I description)

FAULT_INFO = {
    "TWF": {"label": MODE_LABELS["TWF"], "sensor": "tool wear",
            "why": "the cutting tool is close to the end of its life",
            "action": "Stop the machine at the next safe point, inspect the cutting tool and replace it if worn; verify tool offsets before restart."},
    "HDF": {"label": MODE_LABELS["HDF"], "sensor": "process temperature",
            "why": "heat is not being carried away, so the process temperature is too close to the air temperature at low speed",
            "action": "Inspect the cooling system: check coolant level and flow, clean filters and fans, and confirm the spindle or drive is not running too slowly."},
    "PWF": {"label": MODE_LABELS["PWF"], "sensor": "torque and speed",
            "why": "the mechanical power, torque times speed, is outside the safe operating band",
            "action": "Reduce the load, check the motor, drive and power supply, and inspect for jams or binding in the drive train."},
    "OSF": {"label": MODE_LABELS["OSF"], "sensor": "torque and tool wear",
            "why": "the combined load of tool wear and torque exceeds the strain limit for this product type",
            "action": "Reduce the cutting or pressing load immediately, replace the worn tool, and check feed rate and clamping."},
    "RNF": {"label": MODE_LABELS["RNF"], "sensor": "overall readings",
            "why": "the model sees an unusual pattern that does not match a specific known cause",
            "action": "Perform a general inspection: check sensors, wiring and connections, and compare with the last maintenance log."},
    "SENSOR": {"label": "Abnormal sensor reading", "sensor": "sensor values",
               "why": "a sensor value is outside the range seen in normal operation",
               "action": "Check the affected sensor and the machine for the cause, and keep monitoring the trend."},
}

MACHINE_NOTES = {
    "MCH-001": "Check spindle coolant and chip evacuation.",
    "MCH-002": "Check chuck clamping and the coolant nozzle position.",
    "MCH-003": "Check hydraulic oil temperature, oil level and the cooler.",
    "MCH-004": "Check belt or coupling tension and motor cooling.",
    "MCH-005": "Check wheel condition, balance and coolant supply.",
}


def sensor_indicators(reading, ptype):
    """Rule-based early-warning indicators on the raw sensors. Returns list of (code, text).
    Used only for YELLOW warnings. Critical alerts always come from the ML failure prediction."""
    out = []
    diff = reading["process_temp_k"] - reading["air_temp_k"]
    power = reading["torque_nm"] * reading["rpm"] * 2 * 3.14159265 / 60.0
    strain = reading["tool_wear_min"] * reading["torque_nm"]
    if diff < 9.5 and reading["rpm"] < 1450:
        out.append(("HDF", f"temperature difference {diff:.1f} K is low while speed is {reading['rpm']:.0f} rpm"))
    if power < 3800 or power > 8500:
        out.append(("PWF", f"mechanical power {power:.0f} W is near the limit of the safe band"))
    if strain > 0.85 * LIMITS_STRAIN.get(ptype, 11000):
        out.append(("OSF", f"tool wear x torque = {strain:.0f}, close to the strain limit"))
    if reading["tool_wear_min"] >= 195:
        out.append(("TWF", f"tool wear {reading['tool_wear_min']:.0f} min is in the end-of-life zone"))
    return out


def recommended_action(code, machine_id):
    info = FAULT_INFO.get(code, FAULT_INFO["SENSOR"])
    note = MACHINE_NOTES.get(machine_id, "")
    return f"{info['action']} {note}".strip()
