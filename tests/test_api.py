"""API tests using Flask's test client (needs MySQL + trained models)."""
import io, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import app as A
import db
c = A.app.test_client()

def j(r): return r.get_json()

def test_health():
    h = j(c.get("/api/health")); assert h["database"] and h["models_loaded"] and h["machines"] == 5, h

def test_whatif_validation_and_prediction():
    ok = c.post("/api/predict/whatif", json=dict(machine_id="MCH-003", air_temp_k=302, process_temp_k=310, rpm=1300, torque_nm=50, tool_wear_min=30))
    r = j(ok); assert ok.status_code == 200 and set(r["results"]) == {"Random Forest", "Decision Tree", "SVM", "Logistic Regression"}
    print("whatif risk:", r["risk_level"], round(r["results"]["Random Forest"]["failure_prob"], 2))
    assert c.post("/api/predict/whatif", json=dict(machine_id="MCH-009", air_temp_k=300, process_temp_k=310, rpm=1500, torque_nm=40, tool_wear_min=10)).status_code == 400
    assert c.post("/api/predict/whatif", json=dict(machine_id="MCH-001", air_temp_k="abc", process_temp_k=310, rpm=1500, torque_nm=40, tool_wear_min=10)).status_code == 400
    assert c.post("/api/predict/whatif", json=dict(machine_id="MCH-001", air_temp_k=300, process_temp_k=310, rpm=-5, torque_nm=40, tool_wear_min=10)).status_code == 400
    assert c.post("/api/predict/whatif", data="notjson").status_code == 400

def test_sim_alert_flow_and_voice_queue():
    for t in ("alerts", "predictions", "sensor_readings"): db.execute(f"DELETE FROM {t}")
    assert c.post("/api/sim/reset").status_code == 200
    A.sim.auto_faults = False
    for _ in range(3): A.sim.step()
    st = j(c.get("/api/state")); assert len(st["sim"]["machines"]) == 5 and st["counts"]["critical"] == 0
    assert st["sim"]["machines"][0]["reading"] and st["sim"]["machines"][0]["prediction"]["model"]
    cur0 = j(c.get("/api/alerts/voice?after=0"))["cursor"]
    assert c.post("/api/sim/scenario", json=dict(machine_id="MCH-005", scenario="overload")).status_code == 200
    assert c.post("/api/sim/scenario", json=dict(machine_id="MCH-099", scenario="overload")).status_code == 400
    assert c.post("/api/sim/scenario", json=dict(machine_id="MCH-005", scenario="nonsense")).status_code == 400
    for _ in range(14): A.sim.step()
    time.sleep(1.5)
    st = j(c.get("/api/state")); act = st["active_alerts"]
    print("active:", [(a["machine_id"], a["severity"], a["fault_code"], a["occurrences"]) for a in act])
    assert any(a["machine_id"] == "MCH-005" and a["severity"] == "critical" and a["fault_code"] == "PWF" for a in act)
    assert len([a for a in act if a["machine_id"] == "MCH-005"]) == 1, "no duplicate alerts"
    assert st["counts"]["critical"] >= 1
    v = j(c.get(f"/api/alerts/voice?after={cur0}")); assert v["alerts"] and v["alerts"][-1]["voice_message"]
    again = j(c.get(f"/api/alerts/voice?after={v['cursor']}")); assert again["alerts"] == [], "must not re-announce"
    aid = [a for a in act if a["machine_id"] == "MCH-005"][0]["id"]
    assert c.post(f"/api/alerts/{aid}/acknowledge").status_code == 200
    assert c.post(f"/api/alerts/{aid}/acknowledge").status_code == 400
    assert c.post(f"/api/alerts/{aid}/resolve").status_code == 200
    assert c.post(f"/api/alerts/{aid}/resolve").status_code == 400
    assert c.post("/api/alerts/999999/resolve").status_code == 404
    hist = j(c.get("/api/alerts?machine_id=MCH-005")); assert hist["total"] >= 1 and "readings" in hist["alerts"][0]

def test_threaded_simulation_start_stop():
    A.sim.reset(); A.sim.set_interval(0.5)
    assert c.post("/api/sim/start").status_code == 200
    time.sleep(2.2); t = A.sim.tick
    assert c.post("/api/sim/stop").status_code == 200
    time.sleep(1.0); assert A.sim.tick - t <= 1 and t >= 3, (t, A.sim.tick)
    assert c.post("/api/sim/settings", json=dict(interval=0.1)).status_code == 400
    A.sim.reset(); assert A.sim.tick == 0

def test_csv_upload():
    csv = "machine_id,air_temp_k,process_temp_k,rpm,torque_nm,tool_wear_min\nMCH-001,300,310,1500,40,50\nMCH-002,302,310,1300,45,60\nMCH-777,300,310,1500,40,50\nHydraulic Press,300,310,1500,200.5,50\nMCH-004,300,310,abc,40,50\n"
    r = c.post("/api/csv/upload", data={"file": (io.BytesIO(csv.encode()), "t.csv")}, content_type="multipart/form-data"); d = j(r)
    print({k: d[k] for k in ("rows_predicted", "rows_rejected", "risk_counts")}); assert r.status_code == 200 and d["rows_predicted"] == 2 and d["rows_rejected"] == 3
    bad = c.post("/api/csv/upload", data={"file": (io.BytesIO(b"a,b\n1,2\n"), "t.csv")}, content_type="multipart/form-data"); assert bad.status_code == 400 and "missing" in j(bad)["error"]
    assert c.post("/api/csv/upload", data={"file": (io.BytesIO(b"x"), "t.txt")}, content_type="multipart/form-data").status_code == 400

def test_manuals_assistant_reports_history_analysis():
    import pymupdf
    doc = pymupdf.open(); pg = doc.new_page()
    pg.insert_text((50, 72), "Industrial grinder troubleshooting: if power failure occurs check the drive motor current, inspect the grinding wheel for glazing and reduce feed rate before restart. " * 2)
    buf = doc.tobytes()
    r = c.post("/api/manuals/upload", data={"file": (io.BytesIO(buf), "grinder_manual.pdf")}, content_type="multipart/form-data"); assert r.status_code == 200, j(r)
    assert c.post("/api/manuals/upload", data={"file": (io.BytesIO(b"hello"), "fake.pdf")}, content_type="multipart/form-data").status_code == 400
    assert c.post("/api/manuals/upload", data={"file": (io.BytesIO(b"x"), "x.exe")}, content_type="multipart/form-data").status_code == 400
    s = j(c.post("/api/manuals/search", json=dict(query="grinding wheel glazing"))); assert s["results"]
    a = c.post("/api/assistant/ask", json=dict(question="How do I fix power failure on the grinder?", machine_id="MCH-005")); d = j(a)
    assert a.status_code == 200 and d["answered_by"] == "evidence_only" and d["evidence"] and "Gemini is unavailable" in d["answer"]
    assert c.post("/api/assistant/ask", json=dict(question="x")).status_code == 400
    assert c.post("/api/assistant/ask", json=dict(alert_id=424242)).status_code == 404
    h = j(c.get("/api/history?limit=5")); assert h["total"] > 0 and len(h["rows"]) <= 5
    an = j(c.get("/api/analysis")); assert an["dataset"]["rows"] == 10000 and len(an["per_machine"]) == 5
    m = j(c.get("/api/models")); assert m["active"] in m["names"]
    for body in ({"type": "pdf"}, {"type": "csv", "scope": "alerts"}, {"type": "csv", "scope": "predictions"}):
        r = c.post("/api/reports/generate", json=body); assert r.status_code == 200, j(r)
        dl = c.get(f"/api/reports/{j(r)['id']}/download"); assert dl.status_code == 200 and len(dl.data) > 100
    assert c.post("/api/reports/generate", json={"type": "docx"}).status_code == 400
    ml = c.get("/api/manuals"); assert j(ml)["manuals"]

if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("PASS", n)
