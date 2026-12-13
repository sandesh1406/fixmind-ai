"""Train Random Forest, Decision Tree, SVM and Logistic Regression on the AI4I 2020 dataset.

For every algorithm six binary classifiers are fitted: overall machine failure + TWF/HDF/PWF/OSF/RNF.
Run:  python -m ml.train
"""
import json
import time
import warnings
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, confusion_matrix, f1_score, precision_score,
                             recall_score, roc_auc_score, roc_curve)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC
from sklearn.tree import DecisionTreeClassifier

from config import Config
from ml.features import FEATURES, MODES, RAW_RENAME, SENSOR_COLS, TARGETS, build_features

warnings.filterwarnings("ignore")
RANDOM_STATE = 42
MIN_ROWS = 5000  # refuse to train on tiny data


def make_model(name):
    if name == "Random Forest":
        clf = RandomForestClassifier(n_estimators=150, min_samples_leaf=3, max_depth=14,
                                     class_weight="balanced_subsample", n_jobs=-1, random_state=RANDOM_STATE)
    elif name == "Decision Tree":
        clf = DecisionTreeClassifier(max_depth=8, min_samples_leaf=5, class_weight="balanced", random_state=RANDOM_STATE)
    elif name == "SVM":
        clf = SVC(kernel="rbf", C=3.0, gamma="scale", probability=True, class_weight="balanced", random_state=RANDOM_STATE)
    elif name == "Logistic Regression":
        clf = LogisticRegression(max_iter=3000, class_weight="balanced", random_state=RANDOM_STATE)
    else:
        raise ValueError(name)
    return make_pipeline(StandardScaler(), clf)


MODEL_NAMES = ["Random Forest", "Decision Tree", "SVM", "Logistic Regression"]


def load_dataset(path=Config.DATASET_PATH):
    df = pd.read_csv(path)
    missing = [c for c in RAW_RENAME if c not in df.columns]
    if missing:
        raise ValueError(f"Dataset is missing columns: {missing}")
    df = df.rename(columns=RAW_RENAME)
    if len(df) < MIN_ROWS:
        raise ValueError(f"Dataset has only {len(df)} rows; need the full AI4I 2020 data (10,000 rows).")
    return df


def native_importance(name, pipe, X_te, y_te):
    clf = pipe[-1]
    if hasattr(clf, "feature_importances_"):
        imp = clf.feature_importances_
        method = "impurity (native)"
    elif hasattr(clf, "coef_"):
        imp = np.abs(clf.coef_[0])
        method = "|standardised coefficient|"
    else:
        r = permutation_importance(pipe, X_te, y_te, scoring="f1", n_repeats=3, random_state=RANDOM_STATE, n_jobs=-1)
        imp = np.clip(r.importances_mean, 0, None)
        method = "permutation (F1 drop)"
    total = float(np.sum(imp)) or 1.0
    return {f: round(float(v) / total, 4) for f, v in zip(FEATURES, imp)}, method


def dataset_analysis(df):
    fail = df[df["failure"] == 1]
    ok = df[df["failure"] == 0]
    return {
        "rows": int(len(df)), "failures": int(len(fail)), "failure_rate": round(len(fail) / len(df), 4),
        "mode_counts": {m: int(df[m].sum()) for m in MODES},
        "by_type": {t: {"rows": int((df.ptype == t).sum()), "failure_rate": round(float(df[df.ptype == t]["failure"].mean()), 4)} for t in "LMH"},
        "mean_failure": {c: round(float(fail[c].mean()), 2) for c in SENSOR_COLS},
        "mean_normal": {c: round(float(ok[c].mean()), 2) for c in SENSOR_COLS},
        "ranges": {c: {"min": float(df[c].min()), "max": float(df[c].max()), "p01": float(df[c].quantile(.01)),
                       "p99": float(df[c].quantile(.99)), "mean": float(df[c].mean()), "std": float(df[c].std())} for c in SENSOR_COLS},
    }


def main():
    t0 = time.time()
    df = load_dataset()
    X = build_features(df)
    Y = df[TARGETS]
    idx_tr, idx_te = train_test_split(df.index, test_size=0.2, stratify=df["failure"], random_state=RANDOM_STATE)
    X_tr, X_te = X.loc[idx_tr], X.loc[idx_te]
    print(f"Dataset rows={len(df)} train={len(idx_tr)} test={len(idx_te)} failures={int(df.failure.sum())}")

    models, metrics = {}, {"models": {}, "features": FEATURES, "train_rows": int(len(idx_tr)), "test_rows": int(len(idx_te))}
    for name in MODEL_NAMES:
        ts = time.time()
        models[name] = {}
        m = {"failure": {}, "modes": {}}
        for tgt in TARGETS:
            pipe = make_model(name)
            pipe.fit(X_tr, Y.loc[idx_tr, tgt])
            models[name][tgt] = pipe
            y_te = Y.loc[idx_te, tgt].values
            pred = pipe.predict(X_te)
            proba = pipe.predict_proba(X_te)[:, 1]
            entry = {
                "precision": round(float(precision_score(y_te, pred, zero_division=0)), 4),
                "recall": round(float(recall_score(y_te, pred, zero_division=0)), 4),
                "f1": round(float(f1_score(y_te, pred, zero_division=0)), 4),
                "support": int(y_te.sum()),
            }
            if tgt == "failure":
                entry["accuracy"] = round(float(accuracy_score(y_te, pred)), 4)
                entry["roc_auc"] = round(float(roc_auc_score(y_te, proba)), 4)
                tn, fp, fn, tp = confusion_matrix(y_te, pred).ravel()
                entry["confusion"] = {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)}
                fpr, tpr, _ = roc_curve(y_te, proba)
                sel = np.linspace(0, len(fpr) - 1, min(60, len(fpr))).astype(int)
                entry["roc"] = {"fpr": [round(float(x), 4) for x in fpr[sel]], "tpr": [round(float(x), 4) for x in tpr[sel]]}
                imp, method = native_importance(name, pipe, X_te, y_te)
                entry["feature_importance"], entry["importance_method"] = imp, method
                m["failure"] = entry
            else:
                m["modes"][tgt] = entry
        metrics["models"][name] = m
        print(f"{name:20s} F1={m['failure']['f1']:.3f} recall={m['failure']['recall']:.3f} "
              f"AUC={m['failure']['roc_auc']:.3f} ({time.time()-ts:.0f}s)")

    metrics["best_model"] = max(MODEL_NAMES, key=lambda n: metrics["models"][n]["failure"]["f1"])
    metrics["trained_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    Config.MODEL_DIR.mkdir(exist_ok=True)
    joblib.dump({"models": models, "features": FEATURES, "best_model": metrics["best_model"]}, Config.MODEL_DIR / "fixmind_models.joblib", compress=3)
    (Config.MODEL_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2))
    (Config.MODEL_DIR / "analysis.json").write_text(json.dumps(dataset_analysis(df), indent=2))
    print(f"Best model by failure F1: {metrics['best_model']}. Saved to {Config.MODEL_DIR}. Total {time.time()-t0:.0f}s")
    return metrics


if __name__ == "__main__":
    main()
