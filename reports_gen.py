"""PDF and CSV report generation (ReportLab / csv)."""
import csv
import time
import db
from config import Config
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

NOTE = "All sensor data in this report is SIMULATED. FixMind AI is not connected to any physical factory machine."
CSV_SCOPES = {
    "predictions": ("SELECT p.created_at, p.machine_id, m.name AS machine, r.air_temp_k, r.process_temp_k, r.rpm, r.torque_nm, "
                    "r.tool_wear_min, r.source, p.model_name, p.failure_predicted, p.failure_prob, p.confidence, p.twf_prob, p.hdf_prob, "
                    "p.pwf_prob, p.osf_prob, p.rnf_prob, p.risk_level FROM predictions p JOIN sensor_readings r ON r.id=p.reading_id "
                    "JOIN machines m ON m.id=p.machine_id ORDER BY p.id DESC LIMIT 20000"),
    "alerts": ("SELECT id, first_seen, last_seen, machine_id, machine_name, fault_code, fault_type, severity, status, failure_prob, occurrences, "
               "recommended_action, voice_message, message_source, acknowledged_at, resolved_at, resolved_by FROM alerts ORDER BY id DESC LIMIT 20000"),
    "readings": ("SELECT recorded_at, machine_id, air_temp_k, process_temp_k, rpm, torque_nm, tool_wear_min, source FROM sensor_readings "
                 "ORDER BY id DESC LIMIT 20000"),
}


def _stamp():
    return time.strftime("%Y%m%d_%H%M%S")


def make_csv(scope):
    if scope not in CSV_SCOPES:
        raise ValueError(f"CSV scope must be one of {list(CSV_SCOPES)}")
    rows = db.query(CSV_SCOPES[scope])
    Config.REPORT_DIR.mkdir(exist_ok=True)
    name = f"fixmind_{scope}_{_stamp()}.csv"
    with open(Config.REPORT_DIR / name, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([f"# {NOTE}"])
        if rows:
            w.writerow(rows[0].keys())
            for r in rows:
                w.writerow([str(v) if v is not None else "" for v in r.values()])
        else:
            w.writerow(["no data"])
    return name, f"{scope.title()} export (CSV)", len(rows)


def _table(data, widths=None):
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#27343F")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                           ("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#B8BFC4")),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F4F3")]), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return t


def make_pdf(predictor):
    ss = getSampleStyleSheet()
    name = f"fixmind_report_{_stamp()}.pdf"
    Config.REPORT_DIR.mkdir(exist_ok=True)
    doc = SimpleDocTemplate(str(Config.REPORT_DIR / name), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=15 * mm, title="FixMind AI System Report")
    el = [Paragraph("FixMind AI - Machine Health Report", ss["Title"]),
          Paragraph(f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')}  |  Active model: {predictor.active}", ss["Normal"]),
          Paragraph(f"<b>{NOTE}</b>", ss["Normal"]), Spacer(1, 6 * mm)]
    # per-machine summary
    el.append(Paragraph("1. Machine summary (five simulated machines)", ss["Heading2"]))
    rows = db.query("SELECT m.id, m.name, COUNT(DISTINCT p.id) AS preds, COALESCE(SUM(p.risk_level='critical'),0) AS crit, "
                    "COALESCE(SUM(p.risk_level='high'),0) AS high, COALESCE(SUM(p.risk_level='warning'),0) AS warn, "
                    "COALESCE(ROUND(AVG(p.failure_prob),3),0) AS avgp FROM machines m LEFT JOIN predictions p ON p.machine_id=m.id GROUP BY m.id, m.name ORDER BY m.id")
    data = [["ID", "Machine", "Predictions", "Critical", "High", "Warning", "Avg failure prob"]]
    data += [[r["id"], r["name"], r["preds"], int(r["crit"]), int(r["high"]), int(r["warn"]), r["avgp"]] for r in rows]
    el += [_table(data), Spacer(1, 5 * mm)]
    # alerts
    el.append(Paragraph("2. Alert summary", ss["Heading2"]))
    a = db.query("SELECT severity, status, COUNT(*) n FROM alerts GROUP BY severity, status ORDER BY severity, status")
    el.append(_table([["Severity", "Status", "Count"]] + [[x["severity"], x["status"], x["n"]] for x in a] if a else [["Severity", "Status", "Count"], ["-", "no alerts yet", 0]]))
    el.append(Spacer(1, 4 * mm))
    el.append(Paragraph("Most recent alerts", ss["Heading3"]))
    recent = db.query("SELECT first_seen, machine_id, machine_name, fault_type, severity, status, ROUND(failure_prob,2) AS p FROM alerts ORDER BY id DESC LIMIT 15")
    data = [["Time", "Machine", "Fault", "Severity", "Status", "Prob."]]
    data += [[str(r["first_seen"]), f"{r['machine_id']} {r['machine_name']}", r["fault_type"], r["severity"], r["status"], r["p"]] for r in recent]
    el += [_table(data), Spacer(1, 5 * mm)]
    # models
    el.append(Paragraph("3. ML model comparison (AI4I 2020 hold-out test set)", ss["Heading2"]))
    mm_ = predictor.metrics.get("models", {})
    data = [["Model", "Accuracy", "Precision", "Recall", "F1", "ROC-AUC"]]
    for n, m in mm_.items():
        f = m["failure"]
        data.append([n, f["accuracy"], f["precision"], f["recall"], f["f1"], f["roc_auc"]])
    el.append(_table(data))
    el.append(Spacer(1, 3 * mm))
    el.append(Paragraph(f"Trained on {predictor.metrics.get('train_rows', '?')} rows, tested on {predictor.metrics.get('test_rows', '?')} rows. "
                        "Failure types: TWF, HDF, PWF, OSF, RNF. RNF (random failure) is random by construction in the dataset and is not reliably predictable.", ss["Normal"]))
    doc.build(el)
    return name, "System health report (PDF)", None
