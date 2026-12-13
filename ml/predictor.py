"""Loads trained models and predicts failures for individual machines. No hard-coded/fake outputs."""
import json
import threading
import joblib
import pandas as pd
from config import Config
from ml.features import FEATURES, MODES, build_features

MODEL_FILE = Config.MODEL_DIR / "fixmind_models.joblib"
THRESHOLDS_FILE = Config.MODEL_DIR / "thresholds.json"


class ModelNotReady(Exception):
    pass


class Predictor:
    def __init__(self):
        self._lock = threading.Lock()
        self.models = None
        self.metrics = {}
        self.active = None
        self.load()

    def load(self):
        if not MODEL_FILE.exists():
            raise ModelNotReady("Trained models not found. Run:  python -m ml.train")
        try:
            bundle = joblib.load(MODEL_FILE)
        except Exception as e:
            raise ModelNotReady(f"Saved models could not be loaded ({type(e).__name__}: {e}). Re-run: python -m ml.train") from e
        if bundle["features"] != FEATURES:
            raise ModelNotReady("Saved models do not match the current feature set. Re-run: python -m ml.train")
        self.models = bundle["models"]
        self.active = bundle["best_model"]
        mp = Config.MODEL_DIR / "metrics.json"
        self.metrics = json.loads(mp.read_text()) if mp.exists() else {}
        self.thresholds = self._load_or_derive_thresholds()

    def _model_stamp(self):
        st = MODEL_FILE.stat()
        return {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "models": list(self.models)}

    def _load_or_derive_thresholds(self):
        stamp = self._model_stamp()
        if THRESHOLDS_FILE.exists():
            try:
                cached = json.loads(THRESHOLDS_FILE.read_text(encoding="utf-8"))
                if cached.get("stamp") == stamp and isinstance(cached.get("thresholds"), dict):
                    return cached["thresholds"]
            except (ValueError, OSError):
                pass
        th = self._derive_thresholds()
        try:
            THRESHOLDS_FILE.write_text(json.dumps({"stamp": stamp, "thresholds": th}, indent=2), encoding="utf-8")
        except OSError:
            pass
        return th

    def _derive_thresholds(self):
        """Warning/high-risk probability cut-offs per model, derived from the held-out AI4I test split:
        warning = 95th and high = 99th percentile of failure probability on readings that did NOT fail.
        Critical is always the model's own failure prediction (probability >= 0.5)."""
        from sklearn.model_selection import train_test_split
        from ml.train import load_dataset
        try:
            df = load_dataset()
        except Exception as e:
            raise ModelNotReady(f"Cannot derive model thresholds from dataset: {e}") from e
        _, te = train_test_split(df.index, test_size=0.2, stratify=df["failure"], random_state=42)
        test = df.loc[te]
        normal = test[test["failure"] == 0]
        X = build_features(normal)
        th = {}
        for name, m in self.models.items():
            pf = m["failure"].predict_proba(X)[:, 1]
            warn = float(min(max(pd.Series(pf).quantile(0.95), 0.08), 0.30))
            high = float(min(max(pd.Series(pf).quantile(0.99), warn + 0.10), 0.45))
            th[name] = {"warn": round(warn, 3), "high": round(high, 3)}
        return th

    def risk_level(self, pred):
        th = self.thresholds[pred["model"]]
        if pred["failure_predicted"]:
            return "critical"
        if pred["failure_prob"] >= th["high"]:
            return "high"
        if pred["failure_prob"] >= th["warn"]:
            return "warning"
        return "normal"

    @property
    def model_names(self):
        return list(self.models)

    def set_active(self, name):
        if name not in self.models:
            raise ValueError(f"Unknown model '{name}'. Choose one of {self.model_names}")
        self.active = name

    def predict_batch(self, rows, model_name=None):
        """rows: list of dicts with ptype + the five sensor keys. Returns list of result dicts."""
        name = model_name or self.active
        if name not in self.models:
            raise ValueError(f"Unknown model '{name}'")
        if not rows:
            return []
        X = build_features(pd.DataFrame(rows))
        with self._lock:
            m = self.models[name]
            fail_p = m["failure"].predict_proba(X)[:, 1]
            mode_p = {t: m[t].predict_proba(X)[:, 1] for t in MODES}
        out = []
        for i in range(len(rows)):
            pf = float(fail_p[i])
            # Keep binary failure decision consistent with the >= 50% probability threshold (important for SVM Platt scaling)
            predicted = pf >= 0.5
            probs = {t: float(mode_p[t][i]) for t in MODES}
            modes = [t for t in MODES if probs[t] >= 0.5]
            top = max(probs, key=probs.get)
            out.append({
                "model": name, "failure_predicted": predicted, "failure_prob": pf,
                "confidence": pf if predicted else 1.0 - pf,   # probability of the class the model chose
                "mode_probs": probs, "predicted_modes": modes, "top_mode": top,
            })
        return out

    def predict_one(self, row, model_name=None):
        return self.predict_batch([row], model_name)[0]

    def compare_all(self, row):
        return {n: self.predict_one(row, n) for n in self.models}
