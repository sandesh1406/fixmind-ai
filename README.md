# FixMind AI – AI-Assisted Factory Machine Troubleshooting

Full-stack final-year project: a Flask + MySQL web dashboard that monitors **exactly five simulated factory machines**, predicts failures with ML models trained on the **AI4I 2020 Predictive Maintenance dataset**, raises automatic warning / critical alerts, speaks them aloud (browser SpeechSynthesis, text written by Gemini), and answers troubleshooting questions from uploaded manuals (BM25 retrieval + Gemini).

> **All sensor readings are simulated.** FixMind AI is not connected to any physical factory machine. This is stated in the UI, in alerts and in every report.

| ID | Machine | AI4I product type used as model input |
|---|---|---|
| MCH-001 | CNC Milling Machine | M |
| MCH-002 | Industrial Lathe | M |
| MCH-003 | Hydraulic Press | H |
| MCH-004 | Conveyor Drive Motor | L |
| MCH-005 | Industrial Grinder | L |

## 1. How it works

```
Simulator (5 machines, random walk + fault scenarios)  ->  sensor_readings (MySQL)
        |                                                        
        v                                                        
ML predictor (RF / DT / SVM / LR trained on 10,000 AI4I rows)  ->  predictions (MySQL)
        |   failure probability, confidence, TWF/HDF/PWF/OSF/RNF probabilities
        v
Alert engine  ->  alerts (MySQL): warning / high / critical, de-duplicated
        |
        +-> background thread: Gemini writes the spoken message (template fallback)
        +-> dashboard polls /api/state + /api/alerts/voice -> SpeechSynthesis speaks new alerts
        +-> "Ask AI to explain" -> BM25 over uploaded manuals (PyMuPDF) -> Gemini answer with citations
```

**Predictions are never faked.** The simulator produces sensor numbers only. It never tells the model which fault is happening. Scenario names are shown in the UI as *simulation controls*, separately from the *ML prediction*.

### Features used by the models
The five sensors (air temperature, process temperature, rotational speed, torque, tool wear), the machine's product type (L/M/H), and three values derived from those sensors: temperature difference, mechanical power (torque x speed) and tool wear x torque. Each of the four algorithms has six binary classifiers: overall machine failure plus TWF, HDF, PWF, OSF and RNF.

### Alert levels (warnings and failures are worded and coloured differently)
| Level | Colour | Trigger |
|---|---|---|
| **Warning** | yellow | A sensor is near a failure limit (rule-based indicator) **or** ML failure probability is above the *warning* threshold. **Not** a predicted failure. |
| **High risk** | orange | ML failure probability above the *high-risk* threshold, but the model does not predict failure yet. |
| **Critical** | red | The trained model **predicts a failure** (probability >= 50%). |

Warning / high-risk thresholds are derived from the model's own hold-out test data (95th / 99th percentile of failure probability on normal rows, clipped to sensible limits), so they differ per model and are shown on the Prediction and Model Comparison pages.

**No duplicate alerts:** one open alert per machine. The same fault + same severity only increments an "occurrences" counter. A *new* alert (and a new voice announcement) is created only when the fault type or the severity changes. Warnings must persist for 2 ticks (debounce), severity drops need 3 ticks, and an alert auto-resolves after 3 normal ticks. After you mark an alert resolved, the same fault is suppressed for 60 s (`ALERT_COOLDOWN_S`).

## 2. Setup

Requirements: Python 3.10+, MySQL 8 (or MariaDB 10.5+), internet only for Google Fonts and the Gemini API (Bootstrap and Chart.js are bundled in `static/vendor`).

```bash
# 1. Python environment
python -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate
pip install -r requirements.txt

# 2. MySQL: create a user (run in the MySQL shell as root; choose your own password)
CREATE USER 'fixmind'@'localhost' IDENTIFIED BY 'choose-a-strong-password';
GRANT ALL PRIVILEGES ON fixmind_ai.* TO 'fixmind'@'localhost';
CREATE DATABASE IF NOT EXISTS fixmind_ai CHARACTER SET utf8mb4;

# 3. Configuration: nothing secret is hard-coded
cp .env.example .env                # Windows: copy .env.example .env
#    edit .env: MYSQL_USER, MYSQL_PASSWORD, GEMINI_API_KEY, SECRET_KEY

# 4. Create tables + seed the five machines (schema: sql/schema.sql)
python init_db.py

# 5. Train the four models on data/ai4i2020.csv (about 20 seconds)
python -m ml.train

# 6. Run
python app.py                       # open http://127.0.0.1:5000
```

Get a Gemini key from Google AI Studio and put it in `.env`. The model name is configurable (`GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS`) because Google retires model names regularly. Check the current names in the Gemini API docs if requests fail. Without a key the app still works: voice messages use a built-in template (labelled "Template") and the assistant shows the retrieved manual evidence (labelled "Evidence only").

### Demo script (5 minutes)
1. **Dashboard** → *Start Simulation*. Five machines show live readings and ML failure probability.
2. Click **Enable voice alerts** (needed once per page for browser audio permission), pick a voice, set the volume.
3. **Machine Monitoring** → choose *Hydraulic Press* → *Inject: Cooling fault*. Watch the probability climb, a yellow/orange alert, then a red **critical** alert, spoken once, with the text shown on screen.
4. Click **Ask AI to explain**. First upload `data/sample_manuals/FixMind_Sample_Troubleshooting_Guide.pdf` on the *Manuals & PDFs* page so answers cite evidence.
5. Acknowledge and resolve the alert. Open **Alert History**, **Prediction History**, **ML Model Comparison**, **Failure Analysis**, then generate a PDF on **Reports**.

Random fault episodes also occur on their own (switch off in *Sim settings*).

## 3. Pages
Dashboard · Machine Monitoring · Failure Prediction (incl. what-if form) · ML Model Comparison · Failure Analysis · AI Troubleshooting · Manuals & PDFs (PDF upload, BM25 search, CSV upload) · Prediction History · Alert History (voice announcements) · Reports (PDF / CSV).

## 4. Project structure
```
app.py                Flask app, pages and JSON API
config.py             settings from environment / .env
db.py, init_db.py     MySQL helper, schema loader (+ sql/schema.sql)
simulator.py          five-machine sensor simulator
alerts.py             alert engine (severity, dedupe, ack/resolve, Gemini voice text)
gemini_service.py     Gemini calls + safe fallbacks
rag.py                PyMuPDF extraction, chunking, BM25 index
knowledge.py          fault descriptions, recommended actions, sensor risk indicators
reports_gen.py        PDF / CSV reports
ml/                   features.py, train.py, predictor.py
models/               trained models + metrics.json (created by ml.train)
data/ai4i2020.csv     AI4I 2020 dataset (10,000 rows)
templates/, static/   Bootstrap UI, Chart.js charts, voice engine (static/js/core.js)
tests/                backend, API, Gemini-logic and browser tests
```

## 5. Tests
```bash
python tests/test_stage_backend.py   # ML, simulation, alerts, dedupe, BM25 (needs MySQL + trained models)
python tests/test_api.py             # all API endpoints and validation
python tests/test_gemini_mock.py     # Gemini prompt/fallback logic with a fake client
pip install playwright && python tests/e2e_ui.py   # optional: headless-browser test of the UI + voice (server must run on :5055)
```
These tests delete rows from the alert/prediction/reading tables, so run them against a development database.

## 6. Honest notes and limitations
- **Simulated data.** The simulator's normal operation follows AI4I-like ranges. Fault scenarios move the sensors into regions the dataset labels as failures, then the *models* decide.
- **Model quality (hold-out test, 2,000 rows):** Random Forest is best (failure F1 ≈ 0.88, ROC-AUC ≈ 0.97). Decision Tree, SVM and Logistic Regression have high recall but many false alarms, so they have much lower precision. This is the real result, shown on the comparison page.
- **TWF and RNF are weak by design of the dataset.** In AI4I, tool-wear failure happens at a random wear value between 200 and 240 minutes, and random failure is pure noise (~0.1%). Expect these as warnings or high-risk alerts, rarely as confident critical predictions.
- **Browsers:** voice uses the Web Speech API (best in Chrome and Edge). Browsers block audio until you click on the page; after navigating to another page you may need to click once again (a hint appears). Available voices depend on your operating system. If speech synthesis is missing, alerts still appear as text.
- **Gemini was tested with a fake client**, not a live key (none available while building). The request code follows the `google-genai` SDK; verify with your own key and adjust `GEMINI_MODEL` if needed.
- **Database:** tested against MariaDB 10.11 (MySQL-compatible), not MySQL 8 itself. The SQL used is standard.
- **Scanned PDFs** (images without text) are rejected because OCR is not included.
- The Flask development server is for demonstration, not production.

## 7. Dataset
AI4I 2020 Predictive Maintenance Dataset: S. Matzka, "Explainable Artificial Intelligence for Predictive Maintenance Applications", 2020 (UCI Machine Learning Repository, CC BY 4.0). It is a synthetic benchmark dataset, not data from a real factory.
