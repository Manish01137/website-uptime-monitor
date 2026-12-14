"""`seed-demo`: back-fill 7 days of SYNTHETIC history so the report has a
week of data during the demo. Every row gets is_synthetic = 1, so it can be
filtered out (`report --live-only`) or deleted (`seed-demo --clear`).

Patterns built in (so the analysis has something real to find):
  * Time of day (IST): quiet at night, rising through the morning, a peak
    around 8-10 PM when Indian home traffic is highest.
  * Indian-hosted sites feel that peak more than global CDN-backed ones.
  * IRCTC is the "flaky" site: random timeouts, plus a rush at 10:00 and
    11:00 IST (Tatkal booking windows) that slows it down and breaks it.
  * A few random outages (10-90 minutes) on random sites.
  * The broken demo URL fails DNS on every single check.
"""

import logging
import random
from datetime import datetime, timedelta, timezone

from . import db

log = logging.getLogger("seed")

STEP = timedelta(minutes=5)

# Relative load by IST hour (1.0 = average). Peak at 21:00 (9 PM).
HOUR_LOAD = [1.15, 1.00, 0.85, 0.80, 0.78, 0.82, 0.90, 1.00, 1.10, 1.20, 1.25, 1.25,
             1.20, 1.15, 1.12, 1.15, 1.20, 1.30, 1.45, 1.60, 1.75, 1.85, 1.60, 1.35]

# Baseline phase timings in ms: (dns, tcp, tls, ttfb, download, size_bytes, peak_sensitivity)
# Sensitivity 1.0 = feels the full evening peak, 0.2 = barely (big global CDN).
PROFILES = {
    "Google":              (18, 25, 35, 140, 40, 31_000, 0.20),
    "GitHub":              (22, 95, 45, 110, 90, 95_000, 0.30),
    "Wikipedia":           (20, 60, 55, 150, 50, 29_000, 0.30),
    "Amazon India":        (25, 30, 60, 380, 260, 480_000, 0.80),
    "Flipkart":            (30, 20, 40, 420, 200, 190_000, 0.90),
    "IRCTC":               (60, 35, 120, 650, 120, 2_500, 1.00),
    "NPTEL":               (35, 70, 140, 420, 160, 33_000, 0.90),
    "Alliance University": (40, 90, 90, 520, 300, 141_000, 0.70),
    "India.gov.in":        (45, 80, 130, 600, 150, 41_000, 0.80),
    "Cloudflare":          (10, 15, 25, 160, 110, 306_000, 0.20),
    "Microsoft":           (15, 35, 70, 230, 70, 24_000, 0.30),
    "Azure Status":        (25, 25, 40, 240, 120, 330_000, 0.30),
    "Vercel":              (8, 40, 45, 110, 60, 82_000, 0.25),
    "Netlify":             (8, 30, 55, 95, 50, 42_000, 0.25),
    "Stack Overflow":      (12, 30, 50, 260, 80, 160_000, 0.40),
}
DEFAULT_PROFILE = (30, 60, 80, 300, 100, 50_000, 0.6)  # for sites you add later
FLAKY_SITE = "IRCTC"
BROKEN_CATEGORY = "test"   # sites in this category fail DNS on every check


def _ts(dt: datetime) -> str:
    return dt.strftime(db.TS_FORMAT)


def _random_outages(rng, sites, start, end):
    """Pick a few (site_id, from, to, error_type) outage windows."""
    windows = []
    candidates = [s for s in sites if s["category"] != BROKEN_CATEGORY]
    for site in rng.sample(candidates, k=min(5, len(candidates))):
        for _ in range(rng.randint(1, 2)):
            begin = start + timedelta(minutes=rng.randrange(0, int((end - start).total_seconds() // 60)))
            length = timedelta(minutes=rng.choice([10, 15, 20, 30, 45, 60, 90]))
            kind = rng.choice(["HTTP_5XX", "TIMEOUT", "CONNECTION_REFUSED", "HTTP_5XX"])
            windows.append((site["id"], begin, begin + length, kind))
    return windows


def _failure_row(rng, kind, dns, tcp):
    """Realistic values for a failed check of type `kind`."""
    if kind == "HTTP_5XX":
        code = rng.choice([500, 502, 503, 503, 504])
        return dict(status_code=code, dns_ms=dns, tcp_ms=tcp, tls_ms=rng.uniform(30, 90),
                    ttfb_ms=rng.uniform(50, 400), size_bytes=rng.randint(200, 3000),
                    error_detail=f"HTTP {code}")
    if kind == "TIMEOUT":
        return dict(status_code=None, dns_ms=dns, tcp_ms=tcp, tls_ms=rng.uniform(30, 120),
                    ttfb_ms=10_000.0, size_bytes=None, error_detail="TimeoutError: timed out")
    if kind == "CONNECTION_REFUSED":
        return dict(status_code=None, dns_ms=dns, tcp_ms=rng.uniform(5, 40), tls_ms=0.0,
                    ttfb_ms=0.0, size_bytes=None,
                    error_detail="ConnectionRefusedError: [Errno 61] Connection refused")
    # DNS_FAILURE
    return dict(status_code=None, dns_ms=rng.uniform(2, 40), tcp_ms=0.0, tls_ms=0.0,
                ttfb_ms=0.0, size_bytes=None,
                error_detail="gaierror: [Errno 8] nodename nor servname provided, or not known")


def generate(sites, days: int = 7, seed: int = 42, now: datetime | None = None) -> list[dict]:
    rng = random.Random(seed)  # fixed seed -> same demo data every time
    now = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
    end = now - timedelta(minutes=now.minute % 5) - STEP  # stop just before live data begins
    start = end - timedelta(days=days)
    outages = _random_outages(rng, sites, start, end)
    rows = []

    t = start
    while t <= end:
        ist = t + timedelta(hours=5, minutes=30)
        hour, minute = ist.hour, ist.minute
        weekend = ist.weekday() >= 5
        for site in sites:
            dns_b, tcp_b, tls_b, ttfb_b, dl_b, size, sens = PROFILES.get(site["name"], DEFAULT_PROFILE)
            # Smoothly interpolate the hourly load so the line chart isn't step-shaped.
            load = HOUR_LOAD[hour] + (HOUR_LOAD[(hour + 1) % 24] - HOUR_LOAD[hour]) * minute / 60
            factor = 1 + (load - 1) * sens
            if weekend and site["category"] == "ecommerce":
                factor *= 1.10  # weekend shopping
            tatkal = site["name"] == FLAKY_SITE and (ist.hour in (10, 11)) and minute < 30
            if tatkal:
                factor *= 2.2

            def noisy(base, sigma=0.25):
                return base * rng.lognormvariate(0, sigma)

            dns = noisy(dns_b, 0.5) if rng.random() < 0.3 else rng.uniform(0.5, 3)  # mostly cached
            tcp = noisy(tcp_b * (1 + (factor - 1) * 0.3))   # network RTT rises a little at peak
            tls = noisy(tls_b * (1 + (factor - 1) * 0.3))
            ttfb = noisy(ttfb_b * factor, 0.3)              # server time feels the load most
            download = noisy(dl_b * factor)
            if rng.random() < 0.01:                         # occasional random spike
                ttfb *= rng.uniform(2.5, 5)

            # --- decide whether this check failed ---
            kind = None
            if site["category"] == BROKEN_CATEGORY:
                kind = "DNS_FAILURE"
            else:
                for sid, a, b, k in outages:
                    if sid == site["id"] and a <= t < b:
                        kind = k
                        break
                if kind is None and site["name"] == FLAKY_SITE:
                    if rng.random() < (0.15 if tatkal else 0.03):
                        kind = rng.choice(["TIMEOUT", "TIMEOUT", "HTTP_5XX"])
                elif kind is None and rng.random() < 0.002:  # rare one-off blip
                    kind = rng.choice(["TIMEOUT", "HTTP_5XX"])

            row = dict(site_id=site["id"], checked_at=_ts(t + timedelta(seconds=rng.randint(0, 4))),
                       is_synthetic=1, attempts=1, error_type=kind)
            if kind:
                f = _failure_row(rng, kind, dns, tcp)
                row.update(f, is_up=0, attempts=3)
                row["total_ms"] = f["dns_ms"] + f["tcp_ms"] + f["tls_ms"] + f["ttfb_ms"] + rng.uniform(1, 20)
            else:
                row.update(status_code=200, is_up=1, dns_ms=dns, tcp_ms=tcp, tls_ms=tls, ttfb_ms=ttfb,
                           size_bytes=int(size * rng.uniform(0.95, 1.05)), error_detail=None,
                           total_ms=dns + tcp + tls + ttfb + download)
            for k in ("dns_ms", "tcp_ms", "tls_ms", "ttfb_ms", "total_ms"):
                row[k] = round(row[k], 2)
            rows.append(row)
        t += STEP
    return rows


def seed_demo(conn, days: int = 7, seed: int = 42) -> int:
    sites = db.active_sites(conn)
    with conn:
        deleted = conn.execute("DELETE FROM checks WHERE is_synthetic = 1").rowcount
    if deleted:
        log.info("Removed %d old synthetic rows", deleted)
    rows = generate(sites, days=days, seed=seed)
    db.insert_checks(conn, rows)
    log.info("Inserted %d synthetic checks (%d sites x %d days, every 5 min)",
             len(rows), len(sites), days)
    return len(rows)


def clear_synthetic(conn) -> int:
    with conn:
        return conn.execute("DELETE FROM checks WHERE is_synthetic = 1").rowcount

