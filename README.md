# Website Uptime & Performance Monitor

A Python tool that checks 16 public websites (Indian and global) on a schedule.
For every check it measures **DNS, TCP, TLS, time-to-first-byte and total
response time**, logs the results to **SQLite**, and analyses them with **SQL**
(GROUP BY, CTEs, window functions). It produces an HTML report with charts plus
CSV exports. It runs locally, in **Docker**, on **Azure**, or on a schedule in
**GitHub Actions**.

Course topics covered: **Networks** (request phases, error types), **DBMS**
(normalised schema, indexes, analytical SQL) and **Cloud** (containers, scheduled
CI, Azure deployment).

---

## What it does

| Feature | Where |
|---|---|
| 16 sites in an editable list (one deliberately broken) | `sites.json` |
| Separate DNS / TCP / TLS / TTFB / total timings, status code, size, error type | `uptime/checker.py` |
| 10 s timeout, 2 retries with a 2 s delay, honest User-Agent, 10-thread pool | `uptime/checker.py`, `uptime/config.py` |
| Scheduler: every 5 min (default), 30 s demo mode, or a custom interval | `uptime/runner.py` |
| Normalised SQLite schema with foreign keys and indexes | `schema.sql` |
| All analysis in SQL, commented for the viva | `queries.sql` |
| HTML report: cards, per-site table, 3 charts, heatmap, outage log, insights | `uptime/report.py`, `uptime/templates/report.html` |
| CSV export (raw checks and per-site summary) | `reports/*.csv` |
| 7 days of synthetic demo history, clearly labelled | `uptime/seed.py` |
| Local dashboard with a "Run a live check now" button | `uptime/server.py` |
| Telegram / e-mail alert after 3 failures in a row (off by default) | `uptime/alerts.py` |
| Docker, docker-compose, GitHub Actions, Azure guide | `Dockerfile`, `docker-compose.yml`, `.github/workflows/monitor.yml`, `DEPLOY.md` |

## Architecture

```mermaid
flowchart LR
    J[sites.json] -->|sync on every run| DB[(SQLite<br/>sites + checks)]
    subgraph Monitor["monitor.py run / once"]
        S[Scheduler loop<br/>every 5 min] --> P[ThreadPool<br/>10 workers]
        P --> C1[check site 1] & C2[check site 2] & C3[... site N]
    end
    C1 & C2 & C3 -->|DNS → TCP → TLS → HTTP| W((Internet))
    P -->|one transaction per round| DB
    P --> A[Alerts<br/>Telegram / e-mail]
    SEED[seed-demo<br/>is_synthetic = 1] --> DB
    DB -->|queries.sql<br/>CTEs + window functions| R[report.py]
    R --> H[report.html<br/>Chart.js]
    R --> CSV[checks.csv<br/>site_summary.csv]
    DB --> D[serve: dashboard<br/>localhost:8000]
```

ASCII version:

```
sites.json ──► [ Scheduler ] ──► [ ThreadPool x10 ] ──► DNS → TCP → TLS → HTTP ──► Internet
                                        │
                                        ▼ (INSERT, one transaction per round)
seed-demo ─────────────────────► [ SQLite: sites ─< checks ] ──► alerts (3 fails in a row)
                                        │
                               queries.sql (CTEs, windows)
                                        ▼
                     report.html (Chart.js) + CSVs   ◄── serve (dashboard, refresh = rebuild)
```

### Database schema

```
sites                               checks
─────                               ──────
id        PK                   ┌──< site_id       FK → sites.id
name      UNIQUE               │    id            PK
url       UNIQUE               │    checked_at    UTC text, indexed
category                       │    status_code, is_up
region                         │    dns_ms, tcp_ms, tls_ms, ttfb_ms, total_ms
active    (0 = removed)  ──────┘    size_bytes, error_type, error_detail
                                    attempts, is_synthetic
Indexes: (site_id, checked_at), (checked_at)      View: v_checks (join + IST columns)
```

## Setup

Requires Python 3.11 or newer.

```bash
cd Website-Monitor
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # only 'certifi'; everything else is the standard library
```

## Commands

| Command | What it does |
|---|---|
| `python monitor.py init-db` | Create `data/monitor.db` and load `sites.json` |
| `python monitor.py once` | Check every site once (add `--report` to rebuild the report) |
| `python monitor.py run` | Check every 5 minutes until Ctrl+C |
| `python monitor.py run --demo --report` | Check every **30 s** and rebuild the report each round |
| `python monitor.py run --interval 60` | Custom interval in seconds |
| `python monitor.py seed-demo` | Add 7 days of **synthetic** history (re-running replaces it) |
| `python monitor.py seed-demo --clear` | Delete all synthetic rows; live data is kept |
| `python monitor.py report` | Build `reports/report.html`, `checks.csv`, `site_summary.csv` |
| `python monitor.py report --live-only` | Build `reports/report_live.html` from real checks only |
| `python monitor.py report --open` | Build the report and open it in the browser |
| `python monitor.py serve` | Dashboard at http://localhost:8000 (`/?live=1` = live only) |
| `python monitor.py serve --monitor --demo` | Dashboard **and** a 30 s monitor loop in one process |
| `python monitor.py health` | Exit 0 if the latest live check is recent (used by Docker / Azure health probes) |
| `python monitor.py prune --days 90` | Delete checks older than N days (the `run` loop also does this daily) |
| `python -m unittest discover -s tests -v` | Run the 11 offline unit tests (SQL, schema, error types, seed, report) |

Configuration is done with environment variables (see `uptime/config.py`):
`MONITOR_INTERVAL`, `MONITOR_TIMEOUT`, `MONITOR_RETRIES`, `MONITOR_WORKERS`,
`MONITOR_DB`, `MONITOR_RETENTION_DAYS`, `DASHBOARD_USER`, `DASHBOARD_PASSWORD`,
`ALERTS_ENABLED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `SMTP_*`.
Copy `.env.example` to `.env` to set them for Docker.

**Add or remove a site:** edit `sites.json`. The next run picks it up. A removed
site is marked `active = 0`, so its history is kept but hidden.

## Demo script (in this order)

```bash
# 0. fresh start (optional)
rm -f data/monitor.db*

# 1. create the database and show the schema
python monitor.py init-db
sqlite3 data/monitor.db ".schema sites"          # optional, if sqlite3 CLI is installed

# 2. one live round: watch DNS/TCP/TLS/TTFB per site in the console
python monitor.py once

# 3. back-fill a week of synthetic history (marked is_synthetic = 1)
python monitor.py seed-demo

# 4. build the report and open it (yellow "includes synthetic data" banner)
python monitor.py report --open

# 5. same report from REAL checks only (green "live data only" banner)
python monitor.py report --live-only --open

# 6. live dashboard + a check every 30 s; press "Run a live check now" in the page
python monitor.py serve --monitor --demo
#    open http://localhost:8000  and  http://localhost:8000/?live=1   (Ctrl+C to stop)
```

Talking points while it runs:
- **Broken Demo Site** (`*.invalid`, a TLD reserved by RFC 6761 that can never
  resolve) fails with `DNS_FAILURE` and is retried 3 times.
- **Stack Overflow** returns **HTTP 403** to automated clients (bot protection). This
  is a real `HTTP_4XX` failure: the server is reachable but refuses us.
- **IRCTC** is behind Akamai bot protection. Over HTTP/1.1 it answers with a small
  2.4 KB page, and `curl` (HTTP/2) gets its connection dropped. In the synthetic
  data it is the "flaky" site, with a rush at the 10 AM and 11 AM IST Tatkal windows.
- After 3 failed checks in a row an `ALERT:` line is logged; it is sent to Telegram
  or e-mail only when `ALERTS_ENABLED=1`.

## Deployment readiness

| Concern | How it's handled |
|---|---|
| Packaging | `Dockerfile` (slim Python, non-root user, data/reports/logs on volumes) |
| Orchestration | `docker-compose.yml`: monitor + dashboard, `restart: unless-stopped`, capped log size |
| Health | `HEALTHCHECK` runs `monitor.py health` (fails if no live check for 3 intervals); dashboard has `/health` |
| Graceful shutdown | SIGTERM (`docker stop`) is handled like Ctrl+C; the current DB transaction completes |
| Config and secrets | Environment variables only; `.env.example` template; `.env` is git-ignored |
| Security | Optional HTTP Basic Auth (`DASHBOARD_PASSWORD`), with a warning if exposed without it; binds to localhost by default |
| Data growth | Daily retention (`MONITOR_RETENTION_DAYS`, default 90) + `prune` command |
| Concurrency | SQLite WAL mode + busy timeout, so the dashboard reads while the monitor writes |
| CI | `.github/workflows/ci.yml`: unit tests on Python 3.11/3.12, CLI smoke test, Docker build + health check |
| Scheduled cloud runs | `.github/workflows/monitor.yml` (runs from the default branch) |
| Serverless demo | `app.py` (WSGI) + `vercel.json` for Vercel; see DEPLOY.md, Option D |

Run with Docker:

```bash
cp .env.example .env              # set DASHBOARD_PASSWORD if the port is public
docker compose up -d --build
docker compose ps                 # both services should become "healthy"
open http://localhost:8000
```

## What the report shows (screenshot guide)

1. **Header and banner**: a yellow banner when synthetic rows are included (with exact
   live/synthetic counts), a green "LIVE DATA ONLY" banner otherwise. Every chart heading
   also carries an "incl. synthetic data" tag.
2. **Summary cards**: total checks, overall uptime %, average response time, total failures, sites.
3. **Insights**: auto-generated sentences, e.g. *"Peak latency hour is 8 PM IST"*,
   *"Evenings are +43% slower than early mornings"*, *"Longest outage: Flipkart, 45 min"*.
4. **Per-site table**: uptime %, avg / p95 / max ms, failures, last status. The slowest
   site is highlighted amber and the least reliable red. Click a column to sort.
5. **Bar chart**: average response time per site.
6. **Stacked bar**: DNS / TCP / TLS / waiting (TTFB) / download per site (the Networks view).
7. **Line chart**: response time by hour of day (IST), showing the evening peak.
8. **Heatmap**: site × hour. Toggle between "per site" (daily pattern) and "one scale"
   (compare sites).
9. **Failures and downtime log**: each outage with start, error type, number of failed checks,
   recovery time and duration. Single-check blips are hidden by default.
10. **Daily trend**: uptime and latency per day, with change vs the previous day (`LAG()`).

Light and dark mode follow the OS setting. Charts need internet access to load
Chart.js from a CDN; the tables work offline.

## Project structure

```
Website-Monitor/
├── monitor.py              CLI entry point
├── app.py                  serverless (Vercel) WSGI entrypoint
├── vercel.json, .python-version, .vercelignore
├── sites.json              sites to monitor (edit me)
├── schema.sql              tables, indexes, view
├── queries.sql             every analysis query, commented
├── uptime/
│   ├── config.py           settings (env-var overridable)
│   ├── checker.py          the network probe (DNS/TCP/TLS/TTFB) + thread pool
│   ├── db.py               connection, schema init, sites sync, inserts
│   ├── runner.py           one round + the scheduling loop
│   ├── seed.py             synthetic 7-day history generator
│   ├── report.py           runs queries.sql, builds insights, HTML, CSV
│   ├── server.py           tiny dashboard (http.server)
│   ├── alerts.py           Telegram / e-mail alerts
│   ├── logutil.py          console + rotating file logging
│   └── templates/report.html
├── tests/test_core.py      unit tests (unittest, offline)
├── Dockerfile, docker-compose.yml, .dockerignore, .env.example
├── .github/workflows/ci.yml       tests + Docker build on every push
├── .github/workflows/monitor.yml  scheduled checks + report artifact
├── DEPLOY.md               Azure VM / ACI / Azure Monitor
├── data/  logs/  reports/  (generated)
```

---

## Viva cheat sheet

**1. What happens, network-wise, when you check one URL?**
DNS resolves the hostname to an IP (`getaddrinfo`). TCP opens a connection with
the 3-way handshake (SYN, SYN-ACK, ACK = 1 round trip). TLS negotiates the version and
cipher, the server proves its identity with a certificate, and both sides agree on keys
(1 RTT in TLS 1.3, 2 in TLS 1.2). Then the HTTP GET is sent and we wait for the first
byte (TTFB) and download the body. We time each step with `time.perf_counter()`.
`requests` hides these steps, so we use `socket`, `ssl` and `http.client` directly.

**2. Why is DNS usually so fast here, and when isn't it?**
Answers are cached (by the OS, the router and the ISP resolver) for the record's TTL.
Only a cache miss goes to the root, TLD and authoritative servers. A failure
(`NXDOMAIN`, as for our `.invalid` site) is a `DNS_FAILURE`: there is no IP, so no
TCP connection is even attempted.

**3. What does TTFB measure and why is it the biggest part?**
The time from sending the request to receiving the first response byte, which is
one network round trip plus **server processing** (app code, database, cache misses).
In our data it is about 45–60% of total time. That is why server load at peak hours
shows up mostly in TTFB.

**4. How do you tell the failure types apart?**
By the exception raised at each stage: `socket.gaierror` → DNS_FAILURE,
`TimeoutError` → TIMEOUT (no reply within 10 s), `ConnectionRefusedError` →
CONNECTION_REFUSED (TCP RST: host up but nothing listening on the port), `ssl.SSLError` →
SSL_ERROR (bad or expired certificate), and a status ≥ 400 → HTTP_4XX / HTTP_5XX
(the server answered with an error). Only network errors and 5xx are retried. A 4xx is
deterministic, so retrying it is pointless.

**5. Why SQLite and not MySQL or PostgreSQL?**
It is a file-based, serverless, zero-configuration, ACID database built into Python.
That is ideal for a single-writer monitor with ~5,000 rows a day. WAL mode lets the
dashboard read while the monitor writes. For many writers or remote access we would
move to PostgreSQL; the SQL is standard and ports easily.

**6. Explain your schema and normalisation.**
Two tables: `sites` (one row per site) and `checks` (one row per probe), linked by a
foreign key `checks.site_id → sites.id`. The URL and name are stored once rather than
30,000 times (no update anomalies), so the design is in 3NF. `CHECK` constraints
keep `is_up` / `is_synthetic` to 0/1. A view `v_checks` joins the tables and adds IST
columns so the queries stay readable.

**7. Why those two indexes?**
`(site_id, checked_at)` is a composite B-tree. Almost every query is "this site's checks
in time order" (latest status, last 3 checks for alerts, percentiles, outage detection),
and this index answers it without scanning the table. `(checked_at)` serves time-range
queries across all sites. The trade-off is slightly slower inserts and extra disk space,
which is negligible here.

**8. p95 vs average: why report both?**
An average hides outliers and is pulled around by them. p95 means "95% of checks were
faster than this": it describes the experience of the slowest 1 in 20 users, which is
what SLAs and SRE teams track. SQLite has no percentile function, so we compute it with
`ROW_NUMBER() OVER (PARTITION BY site ORDER BY total_ms)` and take the row at
`ceil(0.95 × n)` (the nearest-rank method).

**9. How do you detect outages and their duration in SQL?**
With the "gaps and islands" technique. Two `ROW_NUMBER()`s (one over all checks, one
within each up/down state) have a constant difference across a run of consecutive
failures. Grouping by that difference gives one row per outage. `LEAD()` gives the
next check's time, which is the recovery time, so duration = recovery − start.

**10. How is it scheduled in the cloud, and what about time zones?**
Locally: a loop that sleeps `interval − time taken`. In Docker it is a long-running
container with `restart: unless-stopped`. On GitHub Actions a `cron` schedule starts a
fresh runner every 30 min (stateless, so the DB is carried between runs with
`actions/cache`). On Azure: a VM, a Container Instance, or an Azure Functions timer
trigger. All timestamps are stored in **UTC** (unambiguous, no DST, servers can be in
any region) and converted to **IST (+05:30)** only for display
(`datetime(checked_at, '+330 minutes')`).

**Bonus: why threads and not processes?** The checks are I/O-bound (mostly waiting on
the network), and Python releases the GIL while waiting on sockets, so 10 threads run
16 checks in about the time of the slowest one (~5 s instead of ~15 s).

**Bonus: is the demo data real?** The 7-day history is **synthetic** (`is_synthetic = 1`),
generated with realistic patterns (evening peak, random outages, a flaky site). The
report says so in a banner and on every chart, and `report --live-only` shows only real
measurements. The live checks are 100% real.
