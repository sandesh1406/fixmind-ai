# FixMind AI — Production Deployment & Operations Guide

## 1. Production Architecture Checklist

| Component | Configuration | Notes |
|---|---|---|
| **WSGI Server** | `waitress` (`wsgi.py`) on Windows/Linux or `gunicorn` (`gunicorn -w 1 --threads 8 wsgi:app`) on Linux | **Important:** Keep `-w 1` (single worker process with multiple threads) because `Simulator`, `AlertEngine`, and the in-memory `ManualIndex` hold process-local state. |
| **Database** | MySQL 8.0+ or MariaDB 10.5+ (InnoDB, `utf8mb4`) | Run `python init_db.py` before first boot; safe and idempotent across restarts. |
| **Static Assets** | Served from `static/` (Bootstrap 5 & Chart.js are bundled locally in `static/vendor/`) | Behind Nginx/Caddy, optionally serve `/static/` directly with cache headers. |
| **HTTPS & Cookies** | `FORCE_HTTPS=1` in `.env` + `ProxyFix` enabled in `app.py` | Sets `SESSION_COOKIE_SECURE=True`, `HttpOnly=True`, `SameSite=Lax`. |
| **Health Endpoint** | `GET /api/health` | Returns `models_loaded`, `database`, `gemini_configured`, and `machines` without exposing secrets. |
| **Logging** | Controlled via `LOG_LEVEL` (`INFO` / `WARNING`) | Detailed PyMySQL errors stay in server logs; API clients receive sanitized 503 messages. |

---

## 2. Environment Variables (`.env`)

Copy `.env.example` to `.env` (never commit `.env`):

```env
SECRET_KEY=<64-char-random-hex>
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=fixmind
MYSQL_PASSWORD=<strong-password>
MYSQL_DATABASE=fixmind_ai
GEMINI_API_KEY=<optional-google-ai-studio-key>
GEMINI_MODEL=gemini-3.5-flash
GEMINI_FALLBACK_MODELS=gemini-3.5-flash-lite
SIM_INTERVAL_S=2
FORCE_HTTPS=1
SESSION_HOURS=8
LOG_LEVEL=INFO
```

Generate a strong `SECRET_KEY`:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

---

## 3. Running in Production

### Windows (Waitress)
```powershell
cd fixmind-ai
.\venv\Scripts\activate
python init_db.py
python wsgi.py
```

### Linux (Gunicorn or Waitress)
```bash
cd fixmind-ai
source venv/bin/activate
python init_db.py
gunicorn -w 1 --threads 8 --bind 0.0.0.0:8000 wsgi:app
```

### Example Nginx HTTPS Reverse Proxy
```nginx
server {
    listen 443 ssl http2;
    server_name fixmind.example.com;

    ssl_certificate     /etc/letsencrypt/live/fixmind.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/fixmind.example.com/privkey.pem;

    client_max_body_size 25M;

    location /static/ {
        alias /srv/fixmind-ai/static/;
        expires 7d;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

## 4. Database Migrations & Backups

### Schema Upgrades
`init_db.py` executes `sql/schema.sql` (`CREATE TABLE IF NOT EXISTS`) and safely adds missing indexes/foreign keys via `INFORMATION_SCHEMA` checks without dropping tables or deleting rows.

### Backups (`mysqldump`)
```bash
# Daily backup
mysqldump -u fixmind -p --single-transaction --routines --triggers fixmind_ai > backup_fixmind_$(date +%F).sql

# Restore
mysql -u fixmind -p fixmind_ai < backup_fixmind_2026-12-12.sql
```
Also back up `uploads/manuals/` and `reports/` alongside the SQL dump.

---

## 5. Free / Low-Cost Hosting Options (Flask + MySQL)

| Option | Flask Support | MySQL Support | Approx. Cost | Fit for FixMind AI |
|---|---|---|---|---|
| **PythonAnywhere** | Native WSGI | Included MySQL | Free tier / ~$5/mo | Good for small demos; note free tier limits background threads (`simulator.py`). |
| **Railway / Render + Managed MySQL (Aiven / TiDB Serverless / Railway MySQL)** | Native Python / Docker (`wsgi.py`) | Managed MySQL | ~$0–$10/mo | Strong fit: supports persistent process + background simulator thread + TLS. |
| **Oracle Cloud Always Free VM / AWS EC2 t4g.micro + MariaDB** | `gunicorn` + Nginx + Certbot | Local MariaDB 10.6+ | Free tier / ~$4/mo | Best full-control option: local MariaDB + persistent disk for `uploads/` and `models/`. |
