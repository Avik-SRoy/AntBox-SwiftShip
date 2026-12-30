"""SQLite database connection and schema management for SwiftShip Logistics."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config import DB_PATH

VALID_AUDIT_ACTIONS = ("APPROVED_DISPUTE", "MARKED_RESOLVED", "ESCALATED")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    customer_email TEXT NOT NULL,
    customer_tier TEXT NOT NULL,
    carrier TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    zone INTEGER NOT NULL,
    weight_kg REAL NOT NULL,
    order_value_usd REAL NOT NULL,
    contracted_rate_usd REAL NOT NULL,
    order_date TEXT NOT NULL,
    promised_date TEXT NOT NULL,
    erp_status TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tracking_events (
    event_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    carrier TEXT NOT NULL,
    status TEXT NOT NULL,
    event_timestamp TEXT NOT NULL,
    location TEXT NOT NULL,
    notes TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tracking_order_id ON tracking_events(order_id);

CREATE TABLE IF NOT EXISTS invoices (
    invoice_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    carrier TEXT NOT NULL,
    raw_amount TEXT NOT NULL,
    original_currency TEXT NOT NULL,
    original_amount REAL NOT NULL,
    invoiced_usd REAL NOT NULL,
    invoice_date TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_invoices_order_id ON invoices(order_id);

CREATE TABLE IF NOT EXISTS quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_system TEXT NOT NULL,
    record_fingerprint TEXT NOT NULL,
    raw_payload TEXT NOT NULL,
    error_reason TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    UNIQUE(source_system, record_fingerprint)
);

CREATE TABLE IF NOT EXISTS exceptions (
    exception_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    invoice_id TEXT,
    carrier TEXT NOT NULL,
    customer_tier TEXT NOT NULL,
    exception_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    dollar_impact REAL NOT NULL,
    contracted_amount REAL,
    invoiced_amount REAL,
    details TEXT NOT NULL,
    detected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_exceptions_type ON exceptions(exception_type);
CREATE INDEX IF NOT EXISTS idx_exceptions_carrier ON exceptions(carrier);
CREATE INDEX IF NOT EXISTS idx_exceptions_order_id ON exceptions(order_id);

CREATE TABLE IF NOT EXISTS audit_log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    exception_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('APPROVED_DISPUTE', 'MARKED_RESOLVED', 'ESCALATED')),
    actor TEXT NOT NULL DEFAULT 'Ops Manager',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_log_exception_id ON audit_log(exception_id);
"""


def get_connection(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    """Return a SQLite connection configured with Row access."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path | str = DB_PATH) -> None:
    """Initialize all SwiftShip tables and indexes idempotently."""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def reset_db(db_path: Path | str = DB_PATH, preserve_audit_log: bool = True) -> None:
    """Drop and recreate pipeline tables via SQL (Windows lock-safe), preserving audit_log by default."""
    init_db(db_path)
    tables_to_drop = ["exceptions", "quarantine", "invoices", "tracking_events", "orders"]
    if not preserve_audit_log:
        tables_to_drop.append("audit_log")
    conn = get_connection(db_path)
    try:
        for tbl in tables_to_drop:
            conn.execute(f"DROP TABLE IF EXISTS {tbl};")
        conn.commit()
    finally:
        conn.close()
    init_db(db_path)


def record_audit_action(
    exception_id: str,
    order_id: str,
    action: str,
    actor: str = "Ops Manager",
    note: str = "",
    created_at: str | None = None,
    db_path: Path | str = DB_PATH,
) -> int:
    """Append an operator workflow action to audit_log and return the new log_id."""
    if action not in VALID_AUDIT_ACTIONS:
        raise ValueError(f"Invalid audit action '{action}'. Expected one of {VALID_AUDIT_ACTIONS}.")
    ts_utc = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_actor = (actor or "").strip() or "Ops Manager"
    clean_note = (note or "").strip()

    init_db(db_path)
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO audit_log (exception_id, order_id, action, actor, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (exception_id, order_id, action, clean_actor, clean_note, ts_utc),
        )
        conn.commit()
        return int(cur.lastrowid)
