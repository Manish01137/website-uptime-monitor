"""Tiny dashboard: a standard-library HTTP server that regenerates the
report on every page load, so a refresh always shows the latest data.

  GET  /              report with live + synthetic data
  GET  /?live=1       report with live data only
  GET  /checks.csv, /site_summary.csv            CSV exports (all data)
  GET  /checks_live.csv, /site_summary_live.csv  CSV exports (live only)
  POST /api/check-now run one live monitoring round, then reload the page
"""

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import config, db, report, runner

log = logging.getLogger("server")
_db_lock = threading.Lock()  # sqlite3 connections should not be shared between threads at once


class Handler(BaseHTTPRequestHandler):
    conn = None  # set in serve()

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html", "/report.html"):
            live_only = parse_qs(url.query).get("live", ["0"])[0] == "1"
            with _db_lock:
                html = report.generate(self.conn, include_synthetic=not live_only)["html"].read_bytes()
            self._send(200, html, "text/html; charset=utf-8")
        elif url.path in ("/checks.csv", "/site_summary.csv", "/checks_live.csv", "/site_summary_live.csv"):
            path = config.REPORT_DIR / url.path.lstrip("/")
            if path.exists():
                self._send(200, path.read_bytes(), "text/csv; charset=utf-8")
            else:
                self._send(404, b"Generate the report first", "text/plain")
        elif url.path == "/health":
            self._send(200, b"ok", "text/plain")
        else:
            self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        if urlsplit(self.path).path == "/api/check-now":
            with _db_lock:
                results = runner.run_once(self.conn)
            up = sum(r["is_up"] for r in results)
            self._send(200, f'{{"checked": {len(results)}, "up": {up}}}'.encode(), "application/json")
        else:
            self._send(404, b"Not found", "text/plain")

    def log_message(self, fmt, *args):  # route access logs through our logger
        log.info("%s - %s", self.address_string(), fmt % args)


def serve(host: str, port: int, monitor_interval: int | None = None) -> None:
    # Handler threads take turns using this one connection under _db_lock.
    conn = db.connect(shared=True)
    db.init_db(conn)
    db.sync_sites(conn)
    Handler.conn = conn

    if monitor_interval:  # optional: keep monitoring in a background thread
        def loop():
            mconn = db.connect()
            runner.run_forever(mconn, monitor_interval)
        threading.Thread(target=loop, daemon=True, name="monitor-loop").start()

    httpd = ThreadingHTTPServer((host, port), Handler)
    log.info("Dashboard on http://%s:%d  (live-only view: /?live=1)",
             "localhost" if host in ("0.0.0.0", "127.0.0.1") else host, port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("Stopping dashboard")
    finally:
        httpd.server_close()
