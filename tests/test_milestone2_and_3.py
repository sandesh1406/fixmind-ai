"""Comprehensive non-destructive test suite using a dedicated test database (fixmind_ai_test).
Never touches the development database (fixmind_ai).
Run: venv\\Scripts\\python.exe tests\\test_milestone2_and_3.py
"""
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Force dedicated test database BEFORE importing config/db/app
os.environ["MYSQL_DATABASE"] = "fixmind_ai_test"
os.environ.setdefault("MYSQL_HOST", "127.0.0.1")
os.environ.setdefault("MYSQL_PORT", "3306")
os.environ.setdefault("MYSQL_USER", "root")
os.environ.setdefault("MYSQL_PASSWORD", "")
os.environ["GEMINI_API_KEY"] = ""  # verify deterministic fallback without live API calls

import db
import app as A
import auth
import rag
import gemini_service


def reset_test_db():
    db.init_schema(ROOT / "sql" / "schema.sql")
    # Clean ONLY the dedicated test database tables in safe FK order
    for tbl in (
        "escalations", "troubleshooting_attempts", "troubleshooting_cases",
        "alerts", "predictions", "sensor_readings", "manual_chunks", "manuals",
        "chat_history", "reports", "users"
    ):
        db.execute(f"DELETE FROM {tbl}")


def csrf_from_html(html_bytes):
    import re
    m = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
    assert m, "CSRF token not found in HTML"
    return m.group(1).decode()


def csrf_from_meta(html_bytes):
    import re
    m = re.search(rb'name="csrf-token"\s+content="([^"]+)"', html_bytes)
    assert m, "CSRF meta tag not found in HTML"
    return m.group(1).decode()


def login_client(username, password):
    c = A.app.test_client()
    r = c.get("/login")
    tok = csrf_from_html(r.data)
    res = c.post("/login", data={"username": username, "password": password, "csrf_token": tok}, follow_redirects=False)
    assert res.status_code in (302, 200), res.status_code
    me = c.get("/api/auth/me").get_json()
    return c, me["csrf_token"]


def run_all():
    reset_test_db()
    A.sim.reset()
    A.sim.auto_faults = False

    # 1. Health endpoint (public)
    anon = A.app.test_client()
    h = anon.get("/api/health").get_json()
    assert h["database"] is True and h["models_loaded"] is True and h["machines"] == 5, h
    print("PASS health_check")

    # 2. Auth guards (401 when unauthenticated)
    assert anon.get("/api/state").status_code == 401
    assert anon.get("/api/troubleshoot/cases").status_code == 401
    assert anon.get("/").status_code == 302
    print("PASS unauthenticated_guards")

    # 3. Initial Admin Setup flow (/setup)
    r_login = anon.get("/login")
    assert b"Initial Setup" in r_login.data or b"Create Administrator" in r_login.data
    tok = csrf_from_html(r_login.data)
    r_setup = anon.post("/setup", data={
        "csrf_token": tok, "username": "admin1", "full_name": "Admin One",
        "email": "admin@local", "password": "AdminPass123!"
    }, follow_redirects=False)
    assert r_setup.status_code == 302
    # Second /setup must be blocked
    assert anon.post("/setup", data={
        "csrf_token": csrf_from_meta(anon.get("/").data), "username": "evil", "full_name": "Evil", "password": "Password123!"
    }).status_code == 403
    print("PASS initial_admin_setup")

    # 4. Admin creates Operator (scoped to MCH-001, MCH-003) and Technician
    admin_c, admin_csrf = login_client("admin1", "AdminPass123!")
    # CSRF required on POST
    assert admin_c.post("/api/admin/users", json={"username": "x"}).status_code == 403

    op_res = admin_c.post("/api/admin/users", headers={"X-CSRF-Token": admin_csrf}, json={
        "username": "op1", "full_name": "Operator One", "password": "OpPass123!",
        "role": "operator", "assigned_machines": ["MCH-001", "MCH-003"]
    })
    assert op_res.status_code == 201, op_res.get_json()

    tech_res = admin_c.post("/api/admin/users", headers={"X-CSRF-Token": admin_csrf}, json={
        "username": "tech1", "full_name": "Tech One", "password": "TechPass123!", "role": "technician"
    })
    assert tech_res.status_code == 201, tech_res.get_json()
    tech_id = tech_res.get_json()["user"]["id"]
    print("PASS admin_user_creation_and_csrf")

    # 5. Role-based access control & machine scoping
    op_c, op_csrf = login_client("op1", "OpPass123!")
    tech_c, tech_csrf = login_client("tech1", "TechPass123!")

    # Operator blocked from admin/sim-start/manuals-upload
    assert op_c.get("/admin").status_code == 403
    assert op_c.post("/api/sim/start", headers={"X-CSRF-Token": op_csrf}).status_code == 403
    # Operator scoped out of MCH-002
    assert op_c.post("/api/predict/whatif", headers={"X-CSRF-Token": op_csrf}, json={
        "machine_id": "MCH-002", "air_temp_k": 300, "process_temp_k": 310, "rpm": 1500, "torque_nm": 40, "tool_wear_min": 50
    }).status_code == 403
    # Technician blocked from submitting faults
    assert tech_c.post("/api/troubleshoot/cases", headers={"X-CSRF-Token": tech_csrf}, json={
        "machine_id": "MCH-003", "error_code": "HDF", "symptoms": "Hot oil", "observed_behaviour": "Overheating"
    }).status_code == 403
    print("PASS rbac_and_machine_scoping")

    # 6. ML model consistency (SVM probability >= 0.5 == failure_predicted) + cached thresholds
    assert (ROOT / "models" / "thresholds.json").exists()
    wf = op_c.post("/api/predict/whatif", headers={"X-CSRF-Token": op_csrf}, json={
        "machine_id": "MCH-003", "air_temp_k": 302, "process_temp_k": 308, "rpm": 1300, "torque_nm": 55, "tool_wear_min": 180
    })
    assert wf.status_code == 200, wf.get_json()
    wf_data = wf.get_json()["results"]
    assert set(wf_data) == {"Random Forest", "Decision Tree", "SVM", "Logistic Regression"}
    for mname, res in wf_data.items():
        assert res["failure_predicted"] == (res["failure_prob"] >= 0.5), (mname, res)
    print("PASS ml_models_and_svm_consistency")

    # 7. Milestone 1 backend fixes: /api/analysis includes all 5 machines even with only manual_whatif rows; limit <= 0 returns 400
    an = admin_c.get("/api/analysis")
    assert an.status_code == 200 and len(an.get_json()["per_machine"]) == 5, an.get_json()
    assert admin_c.get("/api/history?limit=0").status_code == 400
    assert admin_c.get("/api/alerts?limit=-5").status_code == 400
    print("PASS analysis_query_and_pagination_validation")

    # 8. Manual PDF upload + BM25 search + assistant history
    import pymupdf
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((50, 72), "Hydraulic Press MCH-003 cooling troubleshooting: inspect the hydraulic oil cooler, clean heat exchanger fins, check coolant flow and oil level. " * 2)
    up = admin_c.post("/api/manuals/upload", headers={"X-CSRF-Token": admin_csrf},
                      data={"file": (io.BytesIO(doc.tobytes()), "press_guide.pdf")}, content_type="multipart/form-data")
    assert up.status_code == 200, up.get_json()
    srch = op_c.post("/api/manuals/search", headers={"X-CSRF-Token": op_csrf}, json={"query": "hydraulic oil cooler"})
    assert srch.status_code == 200 and srch.get_json()["results"]
    ask = op_c.post("/api/assistant/ask", headers={"X-CSRF-Token": op_csrf}, json={"machine_id": "MCH-003", "question": "How to check oil cooler?"})
    assert ask.status_code == 200 and ask.get_json()["answered_by"] == "evidence_only"
    hist = op_c.get("/api/assistant/history").get_json()["history"]
    assert len(hist) >= 1
    print("PASS manual_rag_and_assistant_history")

    # 9. Batched CSV upload & Simulator + Alert Engine
    csv_txt = "machine_id,air_temp_k,process_temp_k,rpm,torque_nm,tool_wear_min\nMCH-001,300,310,1500,40,50\nMCH-003,302,308,1300,50,60\n"
    cu = admin_c.post("/api/csv/upload", headers={"X-CSRF-Token": admin_csrf},
                      data={"file": (io.BytesIO(csv_txt.encode()), "batch.csv")}, content_type="multipart/form-data")
    assert cu.status_code == 200 and cu.get_json()["rows_predicted"] == 2
    A.sim.inject("MCH-003", "cooling_fault")
    for _ in range(12):
        A.sim.step()
    st = admin_c.get("/api/state").get_json()
    assert len(st["active_alerts"]) >= 1
    print("PASS csv_batch_and_simulator_alerts")

    # 10. END-TO-END TROUBLESHOOTING WORKFLOW:
    # Operator submits fault -> AI diagnoses -> Not Solved -> Alternative Diagnosis -> Escalate -> Technician Open -> In Progress -> Resolved
    c_res = op_c.post("/api/troubleshoot/cases", headers={"X-CSRF-Token": op_csrf}, json={
        "machine_id": "MCH-003",
        "machine_type": "H",
        "error_code": "HDF",
        "symptoms": "Process temperature rising, oil cooler fan weak",
        "observed_behaviour": "Temperature delta dropped below 8.5 K at 1300 rpm",
        "operator_notes": "Started after lunch shift"
    })
    assert c_res.status_code == 201, c_res.get_json()
    case = c_res.get_json()["case"]
    cid = case["id"]
    assert case["status"] == "in_progress" and len(case["attempts"]) == 1
    att1 = case["attempts"][0]
    assert att1["answered_by"] == "rule_engine"
    assert len(att1["root_causes"]) >= 1 and len(att1["steps"]) >= 2
    assert any(s["safety_level"] == "operator" for s in att1["steps"])
    assert any(s["safety_level"] == "technician" for s in att1["steps"])
    assert att1["evidence"]  # cited press_guide.pdf
    print("PASS troubleshoot_intake_and_diagnosis")

    # Operator marks Not Solved -> triggers Alternative Diagnosis
    tried = [att1["steps"][0]["title"]]
    fb_res = op_c.post(f"/api/troubleshoot/cases/{cid}/feedback", headers={"X-CSRF-Token": op_csrf}, json={
        "outcome": "not_solved",
        "steps_tried": tried,
        "feedback": "Reservoir level is normal and external vents are clean, still overheating"
    })
    assert fb_res.status_code == 200, fb_res.get_json()
    case2 = fb_res.get_json()["case"]
    assert case2["status"] == "not_solved" and case2["current_attempt_no"] == 2 and len(case2["attempts"]) == 2
    att2 = case2["attempts"][1]
    assert att2["diagnosis_type"] == "alternative"
    assert all(s["title"] != tried[0] for s in att2["steps"]), "Must not repeat failed step"
    print("PASS not_solved_and_alternative_diagnosis")

    # Operator escalates to Technician
    esc_res = op_c.post(f"/api/troubleshoot/cases/{cid}/escalate", headers={"X-CSRF-Token": op_csrf}, json={
        "priority": "critical",
        "assigned_to": tech_id,
        "reason": "Internal coolant pump or heat exchanger suspected; LOTO required."
    })
    assert esc_res.status_code == 201, esc_res.get_json()
    esc = esc_res.get_json()["escalation"]
    eid = esc["id"]
    assert esc["status"] == "open" and esc["handoff_summary"]["error_code"] == "HDF"
    assert len(esc["handoff_summary"]["previous_attempts"]) == 2
    print("PASS technician_escalation_handoff")

    # Technician moves Open -> In Progress -> Resolved
    q_res = tech_c.get("/api/escalations?status=open").get_json()
    assert any(x["id"] == eid for x in q_res["escalations"])
    upd1 = tech_c.patch(f"/api/escalations/{eid}", headers={"X-CSRF-Token": tech_csrf}, json={
        "status": "in_progress", "technician_notes": "Applied LOTO and flushing heat exchanger."
    })
    assert upd1.status_code == 200 and upd1.get_json()["escalation"]["status"] == "in_progress"
    upd2 = tech_c.patch(f"/api/escalations/{eid}", headers={"X-CSRF-Token": tech_csrf}, json={
        "status": "resolved", "resolution_outcome": "Cleared clogged heat exchanger strainer; delta-T restored to 10.2 K."
    })
    assert upd2.status_code == 200 and upd2.get_json()["escalation"]["status"] == "resolved"
    final_case = op_c.get(f"/api/troubleshoot/cases/{cid}").get_json()["case"]
    assert final_case["status"] == "closed" and "strainer" in final_case["final_resolution"]
    print("PASS technician_resolution_end_to_end")

    # Second case: Solved by operator directly + history search
    c2 = op_c.post("/api/troubleshoot/cases", headers={"X-CSRF-Token": op_csrf}, json={
        "machine_id": "MCH-001", "error_code": "TWF", "symptoms": "Surface finish burr", "observed_behaviour": "High tool wear reading"
    }).get_json()["case"]
    s2 = op_c.post(f"/api/troubleshoot/cases/{c2['id']}/feedback", headers={"X-CSRF-Token": op_csrf}, json={
        "outcome": "solved", "steps_tried": ["Inspect tool wear counter & visual edge"], "feedback": "Aligned coolant nozzle and cleared chip buildup."
    }).get_json()["case"]
    assert s2["status"] == "solved" and s2["resolved_at"]
    search_cases = op_c.get("/api/troubleshoot/cases?q=burr&status=solved").get_json()["cases"]
    assert len(search_cases) == 1
    print("PASS operator_solved_and_history_search")

    # 11. Reports (PDF & CSV) + all pages return 200 for Admin
    for body in ({"type": "pdf"}, {"type": "csv", "scope": "alerts"}):
        rp = admin_c.post("/api/reports/generate", headers={"X-CSRF-Token": admin_csrf}, json=body)
        assert rp.status_code == 200, rp.get_json()
        dl = admin_c.get(f"/api/reports/{rp.get_json()['id']}/download")
        assert dl.status_code == 200 and len(dl.data) > 100
    for url in ("/", "/troubleshoot", "/technician", "/monitoring", "/prediction", "/models", "/analysis", "/assistant", "/manuals", "/history", "/alerts", "/reports", "/admin"):
        assert admin_c.get(url).status_code == 200, url
    print("PASS reports_and_all_pages")
    print("\nALL MILESTONE 2 & 3 INTEGRATION TESTS PASSED!")


if __name__ == "__main__":
    run_all()
