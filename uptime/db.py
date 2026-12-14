"""Database layer (SQLite). All SQL that *writes* data lives here; the
analysis SQL lives in queries.sql."""

import json
import logging
import sqlite3
from datetime import datetime, timezone

from . import config

log = logging.getLogger("db")

TS_FORMAT = "%Y-%m-%d %H:%M:%S"


def utc_now_str() -> str:
    """Current time in UTC, in the format stored in the DB."""
    return datetime.now(timezone.utc).strftime(TS_FORMAT)


def connect(path=None, shared: bool = False) -> sqlite3.Connection:
    """Open the DB. shared=True allows use from several threads (the caller
    must then make sure only one thread uses it at a time, with a lock)."""
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=not shared)
    conn.row_factory = sqlite3.Row               # rows behave like dicts
    conn.execute("PRAGMA foreign_keys = ON")      # SQLite enforces FKs only when asked
    conn.execute("PRAGMA journal_mode = WAL")     # readers don't block the writer
    conn.execute("PRAGMA busy_timeout = 30000")   # wait instead of 'database is locked'
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(config.SCHEMA_FILE.read_text(encoding="utf-8"))
    conn.commit()


def load_sites_file(path=None) -> list[dict]:
    data = json.loads((path or config.SITES_FILE).read_text(encoding="utf-8"))
    return data["sites"]


def sync_sites(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Make the `sites` table match sites.json. New sites are inserted,
    existing ones updated (matched by name), and sites missing from the
    file are marked inactive so their history is kept. Returns the active sites."""
    sites = load_sites_file()
    names = [s["name"] for s in sites]
    with conn:  # one transaction
        for s in sites:
            conn.execute(
                """INSERT INTO sites (name, url, category, region, active)
                   VALUES (:name, :url, :category, :region, 1)
                   ON CONFLICT(name) DO UPDATE SET
                       url = excluded.url, category = excluded.category,
                       region = excluded.region, active = 1""",
                {"category": "other", "region": "Global", **s},
            )
        placeholders = ",".join("?" * len(names))
        conn.execute(f"UPDATE sites SET active = 0 WHERE name NOT IN ({placeholders})", names)
    return active_sites(conn)


def active_sites(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM sites WHERE active = 1 ORDER BY id").fetchall()


INSERT_CHECK_SQL = """
INSERT INTO checks (site_id, checked_at, status_code, is_up, dns_ms, tcp_ms, tls_ms,
                    ttfb_ms, total_ms, size_bytes, error_type, error_detail, attempts, is_synthetic)
VALUES (:site_id, :checked_at, :status_code, :is_up, :dns_ms, :tcp_ms, :tls_ms,
        :ttfb_ms, :total_ms, :size_bytes, :error_type, :error_detail, :attempts, :is_synthetic)
"""


def insert_checks(conn: sqlite3.Connection, rows: list[dict]) -> None:
    """Bulk insert inside a single transaction (much faster than one commit per row)."""
    with conn:
        conn.executemany(INSERT_CHECK_SQL, rows)


def last_checks(conn: sqlite3.Connection, site_id: int, n: int) -> list[sqlite3.Row]:
    """Most recent n LIVE checks of one site (uses idx_checks_site_time)."""
    return conn.execute(
        """SELECT is_up, error_type, checked_at FROM checks
           WHERE site_id = ? AND is_synthetic = 0
           ORDER BY checked_at DESC LIMIT ?""",
        (site_id, n),
    ).fetchall()


def prune(conn: sqlite3.Connection, days: int) -> int:
    """Data retention: delete checks older than `days` days. Returns rows deleted."""
    with conn:
        n = conn.execute("DELETE FROM checks WHERE checked_at < datetime('now', ?)",
                         (f"-{int(days)} days",)).rowcount
    if n:
        conn.execute("PRAGMA optimize")
    return n


def last_live_check_age_s(conn: sqlite3.Connection) -> float | None:
    """Seconds since the newest LIVE check, or None if there are none (used by `health`)."""
    row = conn.execute(
        """SELECT (julianday('now') - julianday(MAX(checked_at))) * 86400 AS age
           FROM checks WHERE is_synthetic = 0""").fetchone()
    return None if row["age"] is None else float(row["age"])
