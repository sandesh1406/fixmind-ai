"""Google Gemini integration (voice-alert wording + evidence-based troubleshooting answers).
Falls back gracefully (clear labels) when no API key is configured or the call fails."""
import json
import logging
import re
from config import Config
from knowledge import FAULT_INFO

log = logging.getLogger("fixmind.gemini")

SYSTEM_DIAGNOSIS = (
    "You are FixMind AI, an industrial machine troubleshooting assistant. "
    "You MUST return valid JSON only (no markdown fences) matching the requested schema. "
    "Use ONLY facts from the provided machine profile, sensor readings, ML prediction, fault history, "
    "and numbered manual evidence excerpts. Cite evidence like [1] or [2]. "
    "NEVER invent evidence, error codes, or certainty when data is missing. "
    "Clearly separate safe operator-level checks (safety_level='operator') from work requiring qualified "
    "maintenance technicians (safety_level='technician'). "
    "NEVER recommend bypassing safety interlocks, guards, lockouts, or performing hazardous energized/pressurized work."
)

SYSTEM_VOICE = (
    "You write short spoken alerts for a factory machine-monitoring dashboard demo. "
    "Use only the facts given. Do not invent numbers. Output plain spoken English, no markdown, "
    "no bullet points, no emojis, at most 45 words in 2 or 3 sentences. "
    "Mention the machine name and machine ID, the abnormal condition, and the recommended action."
)
SYSTEM_ASSISTANT = (
    "You are FixMind AI, a factory troubleshooting assistant for a final-year engineering project that uses "
    "SIMULATED machines. Answer using ONLY the numbered evidence excerpts from the uploaded manuals and the "
    "machine context provided. Cite evidence like [1] or [2]. If the evidence does not cover the question, say so "
    "clearly and give only general, safety-first guidance labelled as general guidance. Be concise and practical. "
    "Never claim the data comes from real physical machines."
)


def is_configured():
    return bool(Config.GEMINI_API_KEY)


def _client():
    from google import genai
    from google.genai import types
    return genai.Client(api_key=Config.GEMINI_API_KEY,
                        http_options=types.HttpOptions(timeout=int(Config.GEMINI_TIMEOUT_S * 1000))), types


def generate(prompt, system, max_tokens=600, temperature=0.3):
    """Returns text. Raises RuntimeError with a readable message on failure."""
    if not is_configured():
        raise RuntimeError("GEMINI_API_KEY is not set")
    client, types = _client()
    last = None
    for model in [Config.GEMINI_MODEL] + Config.GEMINI_FALLBACK_MODELS:
        try:
            resp = client.models.generate_content(
                model=model, contents=prompt,
                config=types.GenerateContentConfig(system_instruction=system, temperature=temperature,
                                                   max_output_tokens=max_tokens))
            text = (resp.text or "").strip()
            if text:
                return text
            last = RuntimeError(f"{model} returned an empty response")
        except Exception as e:  # network, quota, bad model name, safety block ...
            log.warning("Gemini model %s failed: %s", model, e)
            last = e
    raise RuntimeError(f"Gemini request failed: {last}")


def clean_spoken(text):
    text = re.sub(r"[*_`#>\[\]]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:420]


SEV_PREFIX = {"critical": "Attention! A critical fault has been detected in", "high": "High risk condition detected in",
              "warning": "Warning. An abnormal condition was detected in"}


def template_voice(ctx):
    """Deterministic fallback voice text built from the same prediction data (short, speakable)."""
    info = FAULT_INFO.get(ctx["fault_code"], FAULT_INFO["SENSOR"])
    prefix = SEV_PREFIX[ctx["severity"]]
    first_action = ctx["recommended_action"].split(". ")[0].rstrip(".") + "."
    return (f"{prefix} {ctx['machine_name']}, Machine {ctx['machine_id']}. "
            f"Predicted issue: {info['label'].lower()}. Check the {info['sensor']}. {first_action}")


def generate_voice_message(ctx):
    """ctx: machine_id, machine_name, severity, fault_code, fault_type, failure_prob, readings(dict), recommended_action, evidence(list)."""
    r = ctx["readings"]
    prompt = (
        f"Severity: {ctx['severity']} (critical = machine learning model predicts a failure; high = failure risk is high; warning = abnormal trend)\n"
        f"Machine: {ctx['machine_name']} (ID {ctx['machine_id']})\n"
        f"Predicted fault type: {ctx['fault_type']} ({ctx['fault_code']})\n"
        f"Model failure probability: {ctx['failure_prob']*100:.0f}%\n"
        f"Sensors: air temperature {r['air_temp_k']:.1f} K, process temperature {r['process_temp_k']:.1f} K, "
        f"speed {r['rpm']:.0f} rpm, torque {r['torque_nm']:.1f} Nm, tool wear {r['tool_wear_min']:.0f} min\n"
        f"Recommended action: {ctx['recommended_action']}\n"
        + (f"Manual evidence: {ctx['evidence'][0]}\n" if ctx.get("evidence") else "")
        + "Start critical alerts with 'Attention!', high with 'High risk.', warnings with 'Warning.'. Write the spoken alert now."
    )
    try:
        text = clean_spoken(generate(prompt, SYSTEM_VOICE, max_tokens=200, temperature=0.4))
        if ctx["machine_name"].lower() not in text.lower() or len(text) < 25:
            raise RuntimeError("Gemini text failed validation")
        return text, "gemini"
    except Exception as e:
        log.info("Using template voice message (%s)", e)
        return template_voice(ctx), "template"


def answer_question(question, machine_ctx, evidence):
    """evidence: list of dicts {source, page, text}. Returns (answer_text, answered_by)."""
    ev_txt = "\n\n".join(f"[{i+1}] ({e['source']}, page {e['page']}): {e['text']}" for i, e in enumerate(evidence)) or "(no matching manual excerpts found)"
    prompt = f"MACHINE CONTEXT (simulated data):\n{machine_ctx}\n\nEVIDENCE FROM UPLOADED MANUALS:\n{ev_txt}\n\nQUESTION: {question}"
    try:
        return generate(prompt, SYSTEM_ASSISTANT, max_tokens=900, temperature=0.2), "gemini"
    except RuntimeError as e:
        reason = "GEMINI_API_KEY is not configured" if not is_configured() else str(e)
        if evidence:
            body = "\n\n".join(f"[{i+1}] {x['source']} (page {x['page']}): {x['text'][:500]}" for i, x in enumerate(evidence))
            return (f"Gemini is unavailable ({reason}). Showing the most relevant manual excerpts found by BM25 search instead:\n\n{body}"), "evidence_only"
        return (f"Gemini is unavailable ({reason}) and no matching manual excerpts were found. "
                "Upload a manual on the Manuals page, or configure the Gemini API key."), "evidence_only"


def diagnose_fault(prompt_text):
    """Ask Gemini for a structured JSON troubleshooting diagnosis.
    Returns (parsed_dict, 'gemini') on success, or (None, reason_str) on failure/unconfigured."""
    if not is_configured():
        return None, "GEMINI_API_KEY is not configured"
    try:
        raw = generate(prompt_text, SYSTEM_DIAGNOSIS, max_tokens=1400, temperature=0.2)
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.DOTALL)
        data = json.loads(cleaned)
        if not isinstance(data, dict) or not data.get("most_likely_fault") or not isinstance(data.get("steps"), list):
            raise ValueError("Gemini JSON missing required diagnosis fields")
        return data, "gemini"
    except Exception as e:
        log.info("Structured Gemini diagnosis fallback (%s)", e)
        return None, str(e)
