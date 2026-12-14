"""Unit tests (standard-library unittest, no network needed).

Run:  python -m unittest discover -s tests -v
"""

import http.client
import socket
import ssl
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from uptime import checker, config, db, report, seed  # noqa: E402


def make_db():
    """Fresh DB in a temp folder with the real schema + sites.json."""
    tmp = tempfile.mkdtemp()
    conn = db.connect(Path(tmp) / "test.db")
    db.init_db(conn)
    db.sync_sites(conn)
    return conn


def add_check(conn, site_id, ts, is_up=1, total=100.0, error=None, synthetic=0):
    db.insert_checks(conn, [dict(
        site_id=site_id, checked_at=ts, status_code=200 if is_up else None, is_up=is_up,
        dns_ms=1.0, tcp_ms=2.0, tls_ms=3.0, ttfb_ms=4.0, total_ms=total, size_bytes=10,
        error_type=error, error_detail=error, attempts=1, is_synthetic=synthetic)])


class TestErrorClassification(unittest.TestCase):
    def test_mapping(self):
        cases = {
            socket.gaierror(8, "nodename nor servname"): "DNS_FAILURE",
            TimeoutError("timed out"): "TIMEOUT",
            ConnectionRefusedError(61, "refused"): "CONNECTION_REFUSED",
            ssl.SSLCertVerificationError("bad cert"): "SSL_ERROR",
            ConnectionResetError(54, "reset"): "CONNECTION_RESET",
            http.client.BadStatusLine("x"): "PROTOCOL_ERROR",
            OSError("unreachable"): "NETWORK_ERROR",
        }
        for exc, expected in cases.items():
            self.assertEqual(checker.classify_exception(exc)[0], expected, repr(exc))

    def test_invalid_tld_is_dns_failure(self):
        # .invalid is reserved (RFC 6761) and never resolves: no internet needed
        r = checker.probe("https://never.resolves.invalid")
        self.assertEqual(r["error_type"], "DNS_FAILURE")
        self.assertEqual(r["is_up"], 0)


class TestSchema(unittest.TestCase):
    def test_foreign_key_enforced(self):
        conn = make_db()
        with self.assertRaises(Exception):
            add_check(conn, site_id=99999, ts="2026-01-01 00:00:00")

    def test_sites_synced_and_indexes_exist(self):
        conn = make_db()
        self.assertEqual(len(db.active_sites(conn)), len(db.load_sites_file()))
        idx = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("idx_checks_site_time", idx)
        self.assertIn("idx_checks_time", idx)

    def test_ist_conversion(self):
        conn = make_db()
        add_check(conn, 1, "2026-01-01 18:00:00")  # 18:00 UTC = 23:30 IST
        row = conn.execute("SELECT checked_at_ist, hour_ist FROM v_checks").fetchone()
        self.assertEqual(row["checked_at_ist"], "2026-01-01 23:30:00")
        self.assertEqual(row["hour_ist"], 23)


class TestQueries(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.q = report.load_queries()

    def run_q(self, name, include_synthetic=True):
        return report.run_query(self.conn, self.q[name], include_synthetic)

    def test_p95_nearest_rank(self):
        # 20 successful checks of 1..20 ms: ceil(0.95*20) = 19th value = 19
        for i in range(1, 21):
            add_check(self.conn, 1, f"2026-01-01 00:{i:02d}:00", total=float(i))
        stats = {r["site_id"]: r for r in self.run_q("site_stats")}
        self.assertEqual(stats[1]["p95_ms"], 19.0)
        self.assertEqual(stats[1]["avg_ms"], 10.5)
        self.assertEqual(stats[1]["uptime_pct"], 100.0)

    def test_outage_islands(self):
        # up, DOWN, DOWN, up, DOWN(ongoing) -> 2 outages, first one lasted 10 min
        pattern = [1, 0, 0, 1, 0]
        for i, up in enumerate(pattern):
            add_check(self.conn, 2, f"2026-01-01 00:{i * 5:02d}:00", is_up=up,
                      error=None if up else "TIMEOUT")
        outages = sorted(self.run_q("outages"), key=lambda o: o["started_ist"])
        self.assertEqual(len(outages), 2)
        self.assertEqual(outages[0]["failed_checks"], 2)
        self.assertEqual(outages[0]["duration_min"], 10.0)   # 00:05 -> recovered 00:15
        self.assertEqual(outages[0]["ongoing"], 0)
        self.assertEqual(outages[1]["ongoing"], 1)

    def test_live_only_filter(self):
        add_check(self.conn, 1, "2026-01-01 00:00:00", synthetic=1)
        add_check(self.conn, 1, "2026-01-01 00:05:00", synthetic=0)
        self.assertEqual(self.run_q("summary", True)[0]["total_checks"], 2)
        self.assertEqual(self.run_q("summary", False)[0]["total_checks"], 1)


class TestSeedAndReport(unittest.TestCase):
    def test_seed_marks_synthetic_and_report_renders(self):
        conn = make_db()
        n = seed.seed_demo(conn, days=1)
        sites = len(db.active_sites(conn))
        self.assertGreaterEqual(n, sites * 287)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM checks WHERE is_synthetic=0").fetchone()[0], 0)
        out = report.generate(conn, out_dir=Path(tempfile.mkdtemp()))
        html = out["html"].read_text()
        self.assertNotIn("/*__REPORT_DATA__*/null", html)    # data was injected
        self.assertTrue(out["data"]["meta"]["has_synthetic"])
        self.assertTrue(out["checks_csv"].stat().st_size > 0)
        # the broken test site is down on every synthetic check
        broken = [s for s in out["data"]["site_stats"] if s["category"] == "test"]
        self.assertTrue(all(s["uptime_pct"] == 0 for s in broken))

    def test_health_age(self):
        conn = make_db()
        self.assertIsNone(db.last_live_check_age_s(conn))
        add_check(conn, 1, db.utc_now_str())
        self.assertLess(db.last_live_check_age_s(conn), 60)

    def test_prune(self):
        conn = make_db()
        add_check(conn, 1, "2000-01-01 00:00:00")
        add_check(conn, 1, db.utc_now_str())
        self.assertEqual(db.prune(conn, 90), 1)


class TestAuthAndServerless(unittest.TestCase):
    def setUp(self):
        self._old = config.DASHBOARD_PASSWORD
        config.DASHBOARD_PASSWORD = "s3cret"

    def tearDown(self):
        config.DASHBOARD_PASSWORD = self._old

    def test_basic_auth(self):
        import base64
        from uptime.server import auth_ok
        good = "Basic " + base64.b64encode(b"admin:s3cret").decode()
        bad = "Basic " + base64.b64encode(b"admin:nope").decode()
        self.assertTrue(auth_ok("/", good))
        self.assertFalse(auth_ok("/", bad))
        self.assertFalse(auth_ok("/", None))
        self.assertTrue(auth_ok("/health", None))   # probes never need a password

    def test_wsgi_app_auth_and_health(self):
        import app as vercel_app
        statuses = []

        def start_response(status, headers):
            statuses.append(status)

        vercel_app.app({"PATH_INFO": "/", "REQUEST_METHOD": "GET"}, start_response)
        body = vercel_app.app({"PATH_INFO": "/health", "REQUEST_METHOD": "GET"}, start_response)
        self.assertEqual(statuses, ["401 Unauthorized", "200 OK"])
        self.assertEqual(b"".join(body), b"ok")


if __name__ == "__main__":
    unittest.main()
