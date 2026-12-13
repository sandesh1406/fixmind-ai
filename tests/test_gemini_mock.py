"""Gemini integration logic tested with a fake client (no API key / network needed)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import gemini_service as g
from config import Config

CTX = dict(machine_id="MCH-003", machine_name="Hydraulic Press", severity="critical", fault_code="HDF", fault_type="Heat Dissipation Failure",
           failure_prob=0.84, readings=dict(air_temp_k=302.1, process_temp_k=310.0, rpm=1300, torque_nm=50, tool_wear_min=30),
           recommended_action="Inspect the cooling system.")

def test_voice_uses_gemini_when_valid():
    Config.GEMINI_API_KEY = "fake"
    seen = {}
    def fake(prompt, system, max_tokens=600, temperature=0.3):
        seen["prompt"] = prompt; return "**Attention!** A critical fault was detected in Hydraulic Press, Machine MCH-003. Please inspect the cooling system now."
    g.generate = fake
    text, src = g.generate_voice_message(CTX)
    assert src == "gemini" and "*" not in text and "Hydraulic Press" in text
    for needle in ("MCH-003", "Hydraulic Press", "Heat Dissipation Failure", "84%", "302.1 K", "critical", "Inspect the cooling system"):
        assert needle in seen["prompt"], needle      # prompt is built from the real prediction data

def test_voice_falls_back_on_bad_or_failed_gemini():
    Config.GEMINI_API_KEY = "fake"
    g.generate = lambda *a, **k: "Something unrelated."          # fails validation (machine name missing)
    assert g.generate_voice_message(CTX)[1] == "template"
    def boom(*a, **k): raise RuntimeError("quota")
    g.generate = boom
    t, s = g.generate_voice_message(CTX); assert s == "template" and t.startswith("Attention!") and "Hydraulic Press" in t

def test_no_key_raises_and_assistant_degrades():
    Config.GEMINI_API_KEY = ""
    import importlib; importlib.reload(g)
    ans, by = g.answer_question("fix?", "ctx", [{"source": "m.pdf", "page": 2, "text": "check the cooler " * 5, "score": 1.0}])
    assert by == "evidence_only" and "m.pdf" in ans and "GEMINI_API_KEY" in ans

def test_assistant_prompt_contains_evidence():
    Config.GEMINI_API_KEY = "fake"; got = {}
    g.generate = lambda prompt, system, **k: got.update(p=prompt, s=system) or "Answer [1]."
    ans, by = g.answer_question("How to fix?", "MACHINE X", [{"source": "guide.pdf", "page": 3, "text": "clean the filters"}])
    assert by == "gemini" and "[1] (guide.pdf, page 3): clean the filters" in got["p"] and "ONLY" in got["s"] and "MACHINE X" in got["p"]

def test_diagnose_fault_structured_and_fallback():
    Config.GEMINI_API_KEY = ""
    res, reason = g.diagnose_fault("{}")
    assert res is None and "GEMINI_API_KEY" in reason
    Config.GEMINI_API_KEY = "fake"
    g.generate = lambda *a, **k: '```json\n{"most_likely_fault":"Heat Dissipation Failure","confidence_label":"high","confidence_note":"Matched [1]","root_causes":[{"cause":"Clogged cooler","likelihood":"high","rationale":"[1]","excluded":false}],"steps":[{"step_no":1,"title":"Check coolant","instruction":"Inspect sight glass","check":"Level","expected_observation":"Within marks","verification":"Temp drops","safety_level":"operator","safety_warning":"Do not open hot cap"}]}\n```'
    parsed, src = g.diagnose_fault("{}")
    assert src == "gemini" and parsed["most_likely_fault"] == "Heat Dissipation Failure" and len(parsed["steps"]) == 1
    g.generate = lambda *a, **k: "not json"
    bad, _ = g.diagnose_fault("{}")
    assert bad is None

if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("PASS", n)
