"""Backend tests: ML predictor, simulator->prediction->DB, alert dedupe/severity logic, RAG."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import db
from ml.predictor import Predictor
from alerts import AlertEngine
from simulator import Simulator, PROFILES
import rag

def setup():
    db.init_schema(os.path.join(os.path.dirname(__file__), "..", "sql", "schema.sql"))
    for t in ("alerts", "predictions", "sensor_readings"):
        db.execute(f"DELETE FROM {t}")
    machines = [{"id": r["id"], "name": r["name"], "product_type": r["product_type"]} for r in db.query("SELECT * FROM machines ORDER BY id")]
    pred = Predictor()
    eng = AlertEngine(pred, rag.index)
    return machines, pred, eng

def test_exactly_five_machines():
    assert db.query_one("SELECT COUNT(*) n FROM machines")["n"] == 5
    assert len(PROFILES) == 5

def test_predictor_real_models():
    _, pred, _ = setup()
    normal = dict(ptype="M", air_temp_k=300.0, process_temp_k=310.0, rpm=1500, torque_nm=40, tool_wear_min=50)
    hdf    = dict(ptype="M", air_temp_k=302.0, process_temp_k=308.0, rpm=1300, torque_nm=45, tool_wear_min=50)
    pwf    = dict(ptype="L", air_temp_k=300.0, process_temp_k=310.0, rpm=1500, torque_nm=75, tool_wear_min=50)
    a, b, c = pred.predict_batch([normal, hdf, pwf])
    print("normal", round(a["failure_prob"], 3), "hdf", round(b["failure_prob"], 3), b["predicted_modes"], "pwf", round(c["failure_prob"], 3), c["predicted_modes"])
    assert not a["failure_predicted"] and a["failure_prob"] < 0.2
    assert b["failure_predicted"] and "HDF" in b["predicted_modes"]
    assert c["failure_predicted"] and "PWF" in c["predicted_modes"]
    for n in pred.model_names:
        assert 0 <= pred.predict_one(hdf, n)["failure_prob"] <= 1

def test_simulation_alerts_dedupe_and_db():
    machines, pred, eng = setup()
    sim = Simulator(machines, pred, eng)
    sim.auto_faults = False
    for _ in range(8):
        sim.step()
    assert db.query_one("SELECT COUNT(*) n FROM alerts WHERE severity='critical'")["n"] == 0, "healthy machines must not raise critical alerts"
    n_readings = db.query_one("SELECT COUNT(*) n FROM sensor_readings")["n"]
    assert n_readings == 40, n_readings   # 8 ticks x 5 machines
    sim.inject("MCH-003", "cooling_fault")
    seen = []
    for _ in range(26):
        sim.step()
    rows = db.query("SELECT id,machine_id,fault_code,severity,status,occurrences FROM alerts WHERE machine_id='MCH-003' ORDER BY id")
    print(json.dumps(rows, default=str))
    assert rows, "cooling fault must raise an alert"
    assert any(r["severity"] == "critical" and r["fault_code"] == "HDF" for r in rows)
    # no duplicate: at most one non-closed alert for the machine, and critical HDF alert accumulates occurrences
    open_rows = [r for r in rows if r["status"] in ("active", "acknowledged")]
    assert len(open_rows) <= 1
    crit = [r for r in rows if r["severity"] == "critical"]
    assert len(crit) <= 2 and max(r["occurrences"] for r in crit) > 3
    # other machines unaffected
    assert db.query_one("SELECT COUNT(*) n FROM alerts WHERE machine_id='MCH-001' AND severity='critical'")["n"] == 0
    # voice message generated (template fallback without API key)
    time.sleep(1.5)
    v = db.query("SELECT voice_message, message_source FROM alerts WHERE machine_id='MCH-003' AND voice_message IS NOT NULL")
    assert v and all(r["message_source"] == "template" for r in v) and "Hydraulic Press" in v[0]["voice_message"]
    print(v[0]["voice_message"])
    # acknowledge + resolve
    aid = open_rows[0]["id"] if open_rows else rows[-1]["id"]
    if open_rows:
        eng.acknowledge(aid); assert db.query_one("SELECT status FROM alerts WHERE id=%s", (aid,))["status"] == "acknowledged"
        eng.resolve(aid);     assert db.query_one("SELECT status FROM alerts WHERE id=%s", (aid,))["status"] == "resolved"
        try: eng.resolve(aid); assert False
        except ValueError: pass
    # recovery -> remaining alerts auto-close
    for _ in range(30):
        sim.step()
    assert db.query_one("SELECT COUNT(*) n FROM alerts WHERE machine_id='MCH-003' AND status IN ('active','acknowledged')")["n"] == 0

def test_rag_bm25(tmp=None):
    import pymupdf
    setup()
    p = os.path.join("/tmp", "sample_manual_test.pdf")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), "Hydraulic press troubleshooting. If oil temperature is high, inspect the cooler, check oil level and clean the heat exchanger. " * 3)
    page2 = doc.new_page()
    page2.insert_text((50, 72), "Lathe chuck maintenance: lubricate jaws weekly and verify clamping pressure before turning operations begin today. " * 3)
    doc.save(p)
    from pathlib import Path
    for t in ("manual_chunks", "manuals"):
        db.execute(f"DELETE FROM {t}")
    res = rag.ingest(Path(p), "sample_manual_test.pdf")
    assert res["pages"] == 2 and res["chunks"] >= 2
    hits = rag.index.search("hydraulic oil temperature cooler", 2)
    assert hits and hits[0]["page"] == 1 and "cooler" in hits[0]["text"]
    assert rag.index.search("zzzzqqq", 2) == []
    # bad file
    bad = Path("/tmp/bad.pdf"); bad.write_bytes(b"not a pdf")
    try: rag.ingest(bad, "bad.pdf"); assert False
    except rag.IngestError: pass

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
