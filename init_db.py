"""Create/upgrade the MySQL tables safely and seed the five machines:  python init_db.py"""
import os
from config import BASE_DIR
import auth
import db

if __name__ == "__main__":
    try:
        db.init_schema(BASE_DIR / "sql" / "schema.sql")
        n = db.query_one("SELECT COUNT(*) AS n FROM machines")["n"]
        u = auth.user_count()
        adm_user = os.getenv("ADMIN_USERNAME", "").strip()
        adm_pass = os.getenv("ADMIN_PASSWORD", "")
        if u == 0 and adm_user and adm_pass:
            auth.create_user(adm_user, os.getenv("ADMIN_FULL_NAME", "System Administrator"), adm_pass, role="admin")
            u = auth.user_count()
        print(f"Database ready. Machines seeded: {n} (must be 5). Users: {u}")
    except (db.DBError, ValueError) as e:
        raise SystemExit(f"[ERROR] {e}")
