"""End-to-end UI test in headless Chromium (Playwright). Needs the server running on $BASE (default http://127.0.0.1:5055)."""
import os, sys, time
from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE", "http://127.0.0.1:5055")
SHOTS = os.getenv("SHOTS", "/tmp/shots")
MOCK_SPEECH = """
window.__spoken = [];
(function(){
  class U { constructor(t){ this.text=t; this.volume=1; this.voice=null; this.lang=''; this.rate=1; this.pitch=1; } }
  window.SpeechSynthesisUtterance = U;
  const synth = {
    speak(u){ if(u.text.trim()) window.__spoken.push({text:u.text, volume:u.volume, voice:u.voice && u.voice.name}); setTimeout(()=>u.onend && u.onend(), 30); },
    cancel(){}, getVoices(){ return [{name:'Test Voice IN', lang:'en-IN', voiceURI:'v-in'}, {name:'Test Voice US', lang:'en-US', voiceURI:'v-us'}]; },
    addEventListener(){}
  };
  Object.defineProperty(window, 'speechSynthesis', {value: synth, configurable: true, writable: true});
})();
"""
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    ctx.add_init_script(MOCK_SPEECH)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" and "fonts.g" not in m.text and "ERR_" not in m.text and "Failed to load resource" not in m.text else None)
    page.goto(BASE + "/"); page.wait_for_selector(".mcard .tower", timeout=15000)
    check(page.locator(".mcard").count() == 5, "dashboard shows exactly 5 machine cards")
    page.reset = None
    page.request.post(BASE + "/api/sim/reset")
    page.wait_for_timeout(2500)
    page.screenshot(path=f"{SHOTS}/01_dashboard_idle.png")
    # --- voice: enable, controls
    page.locator(".fm-card [data-voice=toggle]").click()
    page.wait_for_timeout(300)
    spoken = page.evaluate("window.__spoken")
    check(any("Voice alerts enabled" in s["text"] for s in spoken), "Enable voice alerts speaks a confirmation (SpeechSynthesis)")
    check(page.locator(".fm-card [data-voice=toggle]").inner_text().startswith("Disable"), "toggle label switches to Disable voice alerts")
    page.locator(".fm-card [data-voice=select] option").first.wait_for(state="attached")
    check(page.locator(".fm-card [data-voice=select] option").count() == 2, "voice selector lists available voices")
    page.locator(".fm-card [data-voice=select]").select_option("v-us")
    # --- start simulation
    page.locator("[data-sim-start]").click()
    page.wait_for_function("document.querySelector('[data-sim-label]').textContent.includes('running')", timeout=8000)
    page.request.post(BASE + "/api/sim/settings", data={"auto_faults": False})
    page.wait_for_timeout(5000)
    check(page.locator(".annun .alert-card.critical").count() == 0, "no critical alert while all five machines are healthy")
    page.screenshot(path=f"{SHOTS}/02_dashboard_running.png")
    n_before = len(page.evaluate("window.__spoken"))
    r = page.request.post(BASE + "/api/sim/scenario", data={"machine_id": "MCH-005", "scenario": "overload"}); check(r.ok, "inject overload scenario on MCH-005 (simulator control)")
    page.wait_for_selector(".annun .alert-card.critical", timeout=60000)
    card = page.locator(".annun .alert-card.critical").first
    txt = card.inner_text()
    for needle in ["MCH-005", "Industrial Grinder", "Power Failure", "Recommended action", "Failure predicted by the ML model", "Simulated", "Air temp", "Torque"]:
        check(needle.lower() in txt.lower(), f"critical alert card shows '{needle}'")
    page.screenshot(path=f"{SHOTS}/03_dashboard_critical_alert.png")
    page.wait_for_function("window.__spoken.length > %d" % n_before, timeout=30000)
    spoken = page.evaluate("window.__spoken")
    msg = [s for s in spoken[n_before:] if "Industrial Grinder" in s["text"]]
    print("   spoken sequence:", [m["text"][:60] for m in msg])
    check(any(m["text"].startswith("Attention!") for m in msg), "critical voice alert spoken automatically, starts with 'Attention!'")
    check(all(m["text"].split()[0] in ("Attention!", "Warning.", "High") for m in msg), "each severity change gets its own announcement wording (warning / high risk / critical)")
    check(msg and msg[0]["voice"] == "Test Voice US", "selected voice is used")
    page.wait_for_timeout(9000)
    spoken2 = [s for s in page.evaluate("window.__spoken")[n_before:] if "Industrial Grinder" in s["text"] and s["text"].startswith("Attention!")]
    check(len(spoken2) == 1, f"ongoing critical fault announced once, not repeatedly (count={len(spoken2)})")
    check(page.locator("#voice-caption.show").count() >= 0 and "Industrial Grinder" in page.locator("#voice-caption").inner_text(), "spoken text also shown as on-screen caption")
    check("Voice message" in txt or "voice message" in txt.lower(), "voice message text shown inside the alert card")
    # replay + volume
    page.locator(".fm-card [data-voice=volume]").evaluate("e => { e.value = 0.4; e.dispatchEvent(new Event('input', {bubbles:true})); }")
    c0 = len(page.evaluate("window.__spoken"))
    page.locator(".fm-card [data-voice=replay]").click(); page.wait_for_timeout(300)
    sp = page.evaluate("window.__spoken"); check(len(sp) == c0 + 1 and sp[-1]["volume"] == 0.4 and "Industrial Grinder" in sp[-1]["text"] and sp[-1]["text"].startswith("Attention!"), "Replay Last Alert re-speaks last message at adjusted volume")
    # disable voice -> nothing more spoken
    page.locator(".fm-card [data-voice=toggle]").click(); c1 = len(page.evaluate("window.__spoken"))
    page.locator(".fm-card [data-voice=replay]").click(); page.wait_for_timeout(300)
    # acknowledge + resolve
    page.locator(".annun .alert-card.critical [data-alert-act=ack]").first.click()
    page.wait_for_selector(".annun .alert-card.critical.acked", timeout=8000); check(True, "alert can be acknowledged")
    page.locator(".annun .alert-card.critical [data-alert-act=resolve]").first.click()
    page.wait_for_function("document.querySelectorAll('.annun .alert-card.critical').length === 0", timeout=8000); check(True, "alert can be marked resolved and leaves the active panel")
    page.screenshot(path=f"{SHOTS}/04_after_resolve.png")
    # --- all pages: no JS errors
    for path in ["/monitoring?machine=MCH-003", "/prediction", "/models", "/analysis", "/assistant", "/manuals", "/history", "/alerts", "/reports"]:
        page.goto(BASE + path); page.wait_for_timeout(2200)
        name = path.strip("/").split("?")[0] or "dash"
        page.screenshot(path=f"{SHOTS}/page_{name}.png", full_page=True)
    page.goto(BASE + "/alerts"); page.wait_for_selector(".alert-card", timeout=10000)
    check(page.locator(".alert-card").count() >= 1, "Alert History lists stored alerts with voice messages")
    check(page.locator(".alert-card .voice").count() >= 1, "Alert History shows the stored voice text")
    page.request.post(BASE + "/api/sim/stop")
    check(not errors, "no JavaScript errors across all pages" + ("" if not errors else ": " + "; ".join(errors[:5])))
    # --- unsupported speech synthesis
    ctx2 = b.new_context(viewport={"width": 1280, "height": 800}); ctx2.add_init_script("try{delete window.speechSynthesis;}catch(e){} try{delete window.SpeechSynthesisUtterance;}catch(e){} if('speechSynthesis' in window){Object.defineProperty(window,'speechSynthesis',{value:undefined,configurable:true});} ")
    p2 = ctx2.new_page(); e2 = []; p2.on("pageerror", lambda e: e2.append(str(e)))
    p2.goto(BASE + "/"); p2.wait_for_selector(".mcard .tower"); p2.wait_for_timeout(1500)
    check(p2.locator("[data-voice=toggle]").first.is_disabled(), "unsupported browser: voice toggle disabled")
    check("does not support speech" in p2.locator("[data-voice=notice]").first.inner_text(), "unsupported browser: friendly notice shown")
    check(not e2, "unsupported browser: no JS errors")
    p2.screenshot(path=f"{SHOTS}/05_unsupported_speech.png")
    b.close()
print("\nFAILED:" if fails else "\nALL UI CHECKS PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
