"""Feature engineering shared by training and prediction (so they can never drift apart)."""
import numpy as np
import pandas as pd

SENSOR_COLS = ["air_temp_k", "process_temp_k", "rpm", "torque_nm", "tool_wear_min"]
FEATURES = ["type_L", "type_M", "type_H"] + SENSOR_COLS + ["temp_diff_k", "power_w", "wear_torque"]
TARGETS = ["failure", "TWF", "HDF", "PWF", "OSF", "RNF"]
MODES = ["TWF", "HDF", "PWF", "OSF", "RNF"]
MODE_LABELS = {
    "TWF": "Tool Wear Failure", "HDF": "Heat Dissipation Failure", "PWF": "Power Failure",
    "OSF": "Overstrain Failure", "RNF": "Random Failure",
}
# AI4I 2020 raw column -> internal name
RAW_RENAME = {
    "Air temperature [K]": "air_temp_k", "Process temperature [K]": "process_temp_k",
    "Rotational speed [rpm]": "rpm", "Torque [Nm]": "torque_nm", "Tool wear [min]": "tool_wear_min",
    "Machine failure": "failure", "Type": "ptype",
}


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """df needs: ptype (L/M/H) + the five sensor columns. Returns model-ready frame."""
    out = pd.DataFrame(index=df.index)
    for t in "LMH":
        out[f"type_{t}"] = (df["ptype"] == t).astype(float)
    for c in SENSOR_COLS:
        out[c] = df[c].astype(float)
    out["temp_diff_k"] = out["process_temp_k"] - out["air_temp_k"]
    out["power_w"] = out["torque_nm"] * out["rpm"] * 2 * np.pi / 60.0
    out["wear_torque"] = out["tool_wear_min"] * out["torque_nm"]
    return out[FEATURES]
