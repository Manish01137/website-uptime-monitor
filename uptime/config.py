"""Central configuration. Every value can be overridden with an environment
variable, which is how Docker / GitHub Actions / Azure configure the app."""

import os
from datetime import timedelta, timezone
from pathlib import Path

# Project root = folder that contains monitor.py
ROOT = Path(__file__).resolve().parent.parent


def _env(name, default):
    return os.environ.get(name, default)


DB_PATH = Path(_env("MONITOR_DB", ROOT / "data" / "monitor.db"))
SITES_FILE = Path(_env("MONITOR_SITES", ROOT / "sites.json"))
SCHEMA_FILE = ROOT / "schema.sql"
QUERIES_FILE = ROOT / "queries.sql"
LOG_FILE = Path(_env("MONITOR_LOG", ROOT / "logs" / "monitor.log"))
REPORT_DIR = Path(_env("MONITOR_REPORT_DIR", ROOT / "reports"))
TEMPLATE_FILE = ROOT / "uptime" / "templates" / "report.html"

# --- check behaviour ------------------------------------------------------
TIMEOUT_S = float(_env("MONITOR_TIMEOUT", 10))          # per network operation
RETRIES = int(_env("MONITOR_RETRIES", 2))               # extra attempts after a failure
RETRY_DELAY_S = float(_env("MONITOR_RETRY_DELAY", 2))   # pause between attempts
MAX_REDIRECTS = 5
MAX_WORKERS = int(_env("MONITOR_WORKERS", 10))           # thread-pool size
INTERVAL_S = int(_env("MONITOR_INTERVAL", 300))          # default 5 minutes
DEMO_INTERVAL_S = 30                                     # `run --demo`
USER_AGENT = _env(
    "MONITOR_USER_AGENT",
    "UptimeMonitor/1.0 (college networks project; Python)",
)

# --- operations ------------------------------------------------------------
# Delete checks older than this many days (0 = keep forever). Checked once a day.
RETENTION_DAYS = int(_env("MONITOR_RETENTION_DAYS", 90))
# Optional HTTP Basic Auth for the dashboard (set both to enable).
DASHBOARD_USER = _env("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = _env("DASHBOARD_PASSWORD", "")

# --- alerts (off by default) ---------------------------------------------
ALERTS_ENABLED = _env("ALERTS_ENABLED", "0") == "1"
ALERT_AFTER_FAILURES = int(_env("ALERT_AFTER_FAILURES", 3))

# --- time zones -----------------------------------------------------------
# IST has no daylight saving, so a fixed +05:30 offset is exact.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")
