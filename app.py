"""Serverless entrypoint (Vercel) - a plain WSGI app, no framework.

Vercel looks for `app.py` exposing a top-level `app`, and runs it as a
short-lived serverless function. That changes how the monitor works:

  * There is no always-on process, so instead of a 5-minute loop the app
    runs a LIVE check round when a page is requested and the newest live
    check is older than VERCEL_REFRESH_S (default 300 s).
  * Only /tmp is writable and it is wiped when the function instance stops,
    so the SQLite DB lives in /tmp and history is NOT permanent. On a cold
    start the 7-day SYNTHETIC history is seeded (clearly labelled in the
    report) so the dashboard is never empty. Set VERCEL_SEED_DEMO=0 to
    show live data only.
  * For real 24x7 monitoring with permanent history use Docker / an Azure VM
    / GitHub Actions (see DEPLOY.md). Vercel is the public demo dashboard.

Run locally:  python app.py   ->  http://localhost:8001
"""

import logging
import os
import threading
from urllib.parse import parse_qs

# Serverless settings must be in place BEFORE uptime.config is imported.
# Only /tmp is writable on Vercel; shorter timeouts keep a round well under
# the function's time limit even if several sites hang.
if os.environ.get("VERCEL"):
    for key, value in {
        "MONITOR_DB": "/tmp/monitor.db",
        "MONITOR_REPORT_DIR": "/tmp/reports",
        "MONITOR_LOG": "/tmp/monitor.log",
        "MONITOR_TIMEOUT": "6",
        "MONITOR_RETRIES": "1",
        "MONITOR_RETRY_DELAY": "1",
        "MONITOR_WORKERS": "16",
    }.items():
        os.environ.setdefault(key, value)

from uptime import config, db, report, runner, seed  # noqa: E402
from uptime.logutil import setup_logging  # noqa: E402
from uptime.server import CSV_FILES, auth_ok  # noqa: E402

REFRESH_S = int(os.environ.get("VERCEL_REFRESH_S", 300))
SEED_DEMO = os.environ.get("VERCEL_SEED_DEMO", "1") == "1"

log = logging.getLogger("vercel")
_lock = threading.Lock()   # one request at a time touches the DB
_conn = None


def _get_conn():
    """Open the DB once per function instance (warm requests reuse it)."""
    global _conn
    if _conn is None:
        setup_logging()
        _conn = db.connect(shared=True)
        db.init_db(_conn)
        db.sync_sites(_conn)
        has_synthetic = _conn.execute("SELECT 1 FROM checks WHERE is_synthetic = 1 LIMIT 1").fetchone()
        if SEED_DEMO and not has_synthetic:
            seed.seed_demo(_conn)   # cold start: labelled demo history
    return _conn


def _refresh_if_stale(conn) -> None:
    """Run a live round if the newest live check is older than REFRESH_S."""
    age = db.last_live_check_age_s(conn)
    if age is None or age > REFRESH_S:
        runner.run_once(conn)


def _respond(start_response, status: str, body: bytes, ctype: str, extra=()):
    start_response(status, [("Content-Type", ctype), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store"), *extra])
    return [body]


def app(environ, start_response):
    """WSGI entrypoint: Vercel (or any WSGI server) calls this for every request."""
    path = environ.get("PATH_INFO", "/") or "/"
    method = environ.get("REQUEST_METHOD", "GET")
    query = parse_qs(environ.get("QUERY_STRING", ""))

    if not auth_ok(path, environ.get("HTTP_AUTHORIZATION")):
        return _respond(start_response, "401 Unauthorized", b"Login required", "text/plain",
                        [("WWW-Authenticate", 'Basic realm="Uptime Monitor"')])

    if path == "/health":
        return _respond(start_response, "200 OK", b"ok", "text/plain")

    try:
        with _lock:
            conn = _get_conn()
            if method == "POST" and path == "/api/check-now":
                results = runner.run_once(conn)
                up = sum(r["is_up"] for r in results)
                body = f'{{"checked": {len(results)}, "up": {up}}}'.encode()
                return _respond(start_response, "200 OK", body, "application/json")

            if method == "GET" and path in ("/", "/index.html", "/report.html"):
                _refresh_if_stale(conn)
                live_only = query.get("live", ["0"])[0] == "1"
                html = report.generate(conn, include_synthetic=not live_only)["html"].read_bytes()
                return _respond(start_response, "200 OK", html, "text/html; charset=utf-8")

            if method == "GET" and path in CSV_FILES:
                live_only = "_live" in path
                report.generate(conn, include_synthetic=not live_only)  # make sure it's current
                csv_path = config.REPORT_DIR / path.lstrip("/")
                return _respond(start_response, "200 OK", csv_path.read_bytes(),
                                "text/csv; charset=utf-8",
                                [("Content-Disposition", f'attachment; filename="{csv_path.name}"')])
    except Exception:
        log.exception("Request failed: %s %s", method, path)
        return _respond(start_response, "500 Internal Server Error", b"Internal error, see logs",
                        "text/plain")

    return _respond(start_response, "404 Not Found", b"Not found", "text/plain")


if __name__ == "__main__":  # local test of the serverless app
    from wsgiref.simple_server import make_server
    print("Serverless app on http://localhost:8001")
    make_server("127.0.0.1", 8001, app).serve_forever()
