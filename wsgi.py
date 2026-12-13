"""Production WSGI entry point for FixMind AI (Waitress / Gunicorn)."""
import os
from app import app

if __name__ == "__main__":
    from waitress import serve
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "5000"))
    threads = int(os.getenv("WSGI_THREADS", "8"))
    serve(app, host=host, port=port, threads=threads)
