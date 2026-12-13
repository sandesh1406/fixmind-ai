"""Thin MySQL helper (PyMySQL) with thread-safe connection pooling. Credentials come from Config/env only."""
import contextlib
import logging
import queue
import re
import pymysql
from pymysql.cursors import DictCursor
from config import Config

log = logging.getLogger("fixmind.db")

MACHINES = [
    # id, name, AI4I product quality variant, description
    ("MCH-001", "CNC Milling Machine", "M", "3-axis CNC milling centre (simulated)"),
    ("MCH-002", "Industrial Lathe", "M", "Heavy-duty turning lathe (simulated)"),
    ("MCH-003", "Hydraulic Press", "H", "200-tonne hydraulic forming press (simulated)"),
    ("MCH-004", "Conveyor Drive Motor", "L", "Assembly-line conveyor drive (simulated)"),
    ("MCH-005", "Industrial Grinder", "L", "Surface/cylindrical grinder (simulated)"),
]
MACHINE_IDS = [m[0] for m in MACHINES]
MACHINE_NAMES = {m[0]: m[1] for m in MACHINES}
MACHINE_TYPES = {m[0]: m[2] for m in MACHINES}

_POOL = queue.LifoQueue(maxsize=8)


class DBError(Exception):
    pass


def _connect(with_db=True):
    if not Config.MYSQL_USER:
        raise DBError("MYSQL_USER is not set. Copy .env.example to .env and fill in your MySQL credentials.")
    kwargs = dict(
        host=Config.MYSQL_HOST, port=Config.MYSQL_PORT, user=Config.MYSQL_USER,
        password=Config.MYSQL_PASSWORD, database=Config.MYSQL_DATABASE if with_db else None,
        charset="utf8mb4", cursorclass=DictCursor, autocommit=True, connect_timeout=5,
    )
    if Config.MYSQL_SSL:
        kwargs["ssl"] = {"ca": Config.MYSQL_SSL_CA} if Config.MYSQL_SSL_CA else {"check_hostname": False}
    try:
        return pymysql.connect(**kwargs)
    except pymysql.MySQLError as e:
        log.error("MySQL connection failed: %s", e)
        raise DBError("Cannot connect to MySQL database. Verify MySQL is running and .env credentials are valid.") from e


def _acquire():
    while True:
        try:
            conn = _POOL.get_nowait()
        except queue.Empty:
            return _connect(with_db=True)
        try:
            conn.ping(reconnect=True)
            return conn
        except pymysql.MySQLError:
            try:
                conn.close()
            except Exception:
                pass


def _release(conn):
    try:
        if not conn.get_autocommit():
            conn.autocommit(True)
        _POOL.put_nowait(conn)
    except (queue.Full, pymysql.MySQLError):
        try:
            conn.close()
        except Exception:
            pass


@contextlib.contextmanager
def cursor():
    conn = _acquire()
    broken = False
    try:
        with conn.cursor() as cur:
            yield cur
    except pymysql.MySQLError as e:
        broken = True
        log.error("Database query error: %s", e)
        raise DBError("Database operation failed.") from e
    finally:
        if broken:
            try:
                conn.close()
            except Exception:
                pass
        else:
            _release(conn)


@contextlib.contextmanager
def transaction():
    """Execute multiple SQL statements atomically on a single pooled connection."""
    conn = _acquire()
    broken = False
    try:
        conn.autocommit(False)
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except pymysql.MySQLError as e:
        broken = True
        try:
            conn.rollback()
        except Exception:
            pass
        log.error("Database transaction error: %s", e)
        raise DBError("Database transaction failed.") from e
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if broken:
            try:
                conn.close()
            except Exception:
                pass
        else:
            _release(conn)


def query(sql, params=None):
    with cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def query_one(sql, params=None):
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql, params=None):
    with cursor() as cur:
        cur.execute(sql, params or ())
        return cur.lastrowid


def executemany(sql, rows):
    with cursor() as cur:
        cur.executemany(sql, rows)
        return cur.rowcount


def _ensure_index(cur, db_name, table, index_name, columns_sql):
    cur.execute(
        "SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND INDEX_NAME=%s LIMIT 1",
        (db_name, table, index_name),
    )
    if not cur.fetchone():
        cur.execute(f"CREATE INDEX `{index_name}` ON `{table}` ({columns_sql})")


def _ensure_fk(cur, db_name, table, fk_name, col, ref_table, ref_col, on_delete=None):
    cur.execute(
        "SELECT 1 FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND CONSTRAINT_NAME=%s AND CONSTRAINT_TYPE='FOREIGN KEY' LIMIT 1",
        (db_name, table, fk_name),
    )
    if cur.fetchone():
        return
    # Verify no orphaned rows exist before adding constraint
    cur.execute(
        f"SELECT 1 FROM `{table}` t LEFT JOIN `{ref_table}` r ON r.`{ref_col}` = t.`{col}` "
        f"WHERE t.`{col}` IS NOT NULL AND r.`{ref_col}` IS NULL LIMIT 1"
    )
    if cur.fetchone():
        log.warning("Skipping FK %s on %s.%s due to existing orphaned rows", fk_name, table, col)
        return
    clause = f" ON DELETE {on_delete}" if on_delete else ""
    cur.execute(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{fk_name}` FOREIGN KEY (`{col}`) REFERENCES `{ref_table}`(`{ref_col}`){clause}"
    )


def _harden_schema(cur, db_name):
    """Idempotently add missing indexes and foreign keys to existing tables without modifying data."""
    indexes = [
        ("sensor_readings", "idx_read_source", "source"),
        ("predictions", "idx_pred_model", "model_name"),
        ("predictions", "idx_pred_created", "created_at"),
        ("predictions", "idx_pred_machine_risk", "machine_id, risk_level"),
        ("alerts", "idx_alert_severity", "severity"),
        ("alerts", "idx_alert_fault", "fault_code"),
        ("chat_history", "idx_chat_machine", "machine_id"),
        ("chat_history", "idx_chat_alert", "alert_id"),
    ]
    for tbl, idx, cols in indexes:
        _ensure_index(cur, db_name, tbl, idx, cols)

    fks = [
        ("predictions", "fk_pred_machine", "machine_id", "machines", "id", None),
        ("alerts", "fk_alert_reading", "reading_id", "sensor_readings", "id", "SET NULL"),
        ("alerts", "fk_alert_prediction", "prediction_id", "predictions", "id", "SET NULL"),
        ("chat_history", "fk_chat_machine", "machine_id", "machines", "id", "SET NULL"),
        ("chat_history", "fk_chat_alert", "alert_id", "alerts", "id", "SET NULL"),
    ]
    for tbl, fk, col, rt, rc, od in fks:
        _ensure_fk(cur, db_name, tbl, fk, col, rt, rc, od)


def init_schema(schema_path):
    """Create tables, harden indexes/FKs safely, and seed exactly the five machines."""
    sql = open(schema_path, encoding="utf-8").read()
    if not re.fullmatch(r"[A-Za-z0-9_]+", Config.MYSQL_DATABASE or ""):
        raise DBError("Invalid MYSQL_DATABASE name.")
    conn = _connect(with_db=False)
    try:
        with conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{Config.MYSQL_DATABASE}` CHARACTER SET utf8mb4")
            cur.execute(f"USE `{Config.MYSQL_DATABASE}`")
            # Strip full-line SQL comments before splitting statements
            cleaned = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
            statements = [s.strip() for s in cleaned.split(";") if s.strip()]
            for s in statements:
                if s.upper().startswith(("CREATE DATABASE", "USE ")):
                    continue
                cur.execute(s)
            _harden_schema(cur, Config.MYSQL_DATABASE)
            for mid, name, ptype, desc in MACHINES:
                cur.execute("INSERT INTO machines (id,name,product_type,description) VALUES (%s,%s,%s,%s) "
                            "ON DUPLICATE KEY UPDATE name=VALUES(name), product_type=VALUES(product_type), description=VALUES(description)",
                            (mid, name, ptype, desc))
    except pymysql.MySQLError as e:
        log.error("Schema initialization error: %s", e)
        raise DBError("Database schema initialization failed.") from e
    finally:
        conn.close()
