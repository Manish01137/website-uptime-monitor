#!/usr/bin/env python3
"""Website Uptime & Performance Monitor - command-line entry point.

    python monitor.py init-db              create data/monitor.db from schema.sql
    python monitor.py once                 check every site one time
    python monitor.py run                  check every 5 min, forever (Ctrl+C to stop)
    python monitor.py run --demo           check every 30 s (for live demos)
    python monitor.py seed-demo            add 7 days of SYNTHETIC history
    python monitor.py report               build reports/report.html + CSVs
    python monitor.py report --live-only   ...using real checks only
    python monitor.py serve                dashboard at http://localhost:8000
    python monitor.py health               exit 0 if live checks are recent (for Docker/Azure)
    python monitor.py prune --days 90      delete checks older than N days
"""

import argparse
import logging
import signal
import sys
import webbrowser

from uptime import config, db, report, runner, seed
from uptime.logutil import setup_logging

log = logging.getLogger("cli")


def open_db():
    """Every command starts here: connect, make sure tables exist, sync sites.json."""
    conn = db.connect()
    db.init_db(conn)
    db.sync_sites(conn)
    return conn


def cmd_init_db(args):
    conn = open_db()
    n = len(db.active_sites(conn))
    log.info("Database ready at %s with %d active sites", config.DB_PATH, n)


def cmd_once(args):
    conn = open_db()
    runner.run_once(conn)
    if args.report:
        report.generate(conn)


def cmd_run(args):
    interval = config.DEMO_INTERVAL_S if args.demo else (args.interval or config.INTERVAL_S)
    conn = open_db()
    try:
        runner.run_forever(conn, interval, make_report=args.report, rounds=args.rounds)
    except KeyboardInterrupt:
        log.info("Stopped (Ctrl+C or SIGTERM)")


def cmd_seed_demo(args):
    conn = open_db()
    if args.clear:
        log.info("Deleted %d synthetic rows (live data untouched)", seed.clear_synthetic(conn))
        return
    seed.seed_demo(conn, days=args.days, seed=args.seed)


def cmd_report(args):
    conn = open_db()
    out = report.generate(conn, include_synthetic=not args.live_only)
    print(f"\nReport:       {out['html']}\nChecks CSV:   {out['checks_csv']}\n"
          f"Summary CSV:  {out['summary_csv']}")
    print("\nInsights:")
    for line in out["data"]["insights"]:
        print("  -", line.replace("<b>", "").replace("</b>", ""))
    if args.open:
        webbrowser.open(out["html"].resolve().as_uri())


def cmd_serve(args):
    from uptime import server  # imported here so other commands start faster
    interval = None
    if args.monitor:
        interval = config.DEMO_INTERVAL_S if args.demo else (args.interval or config.INTERVAL_S)
    server.serve(args.host, args.port, monitor_interval=interval)


def cmd_health(args):
    """Health probe: healthy when the newest live check is younger than
    max-age (default 3 x interval). Exit code 0 = healthy, 1 = unhealthy."""
    max_age = args.max_age or 3 * config.INTERVAL_S
    conn = db.connect()
    db.init_db(conn)
    age = db.last_live_check_age_s(conn)
    if age is None or age > max_age:
        print(f"UNHEALTHY: last live check {'never' if age is None else f'{age:.0f}s ago'} "
              f"(max {max_age}s)")
        sys.exit(1)
    print(f"OK: last live check {age:.0f}s ago")


def cmd_prune(args):
    conn = open_db()
    log.info("Deleted %d checks older than %d days", db.prune(conn, args.days), args.days)


def build_parser():
    p = argparse.ArgumentParser(description="Website Uptime & Performance Monitor")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the database and load sites.json").set_defaults(func=cmd_init_db)

    s = sub.add_parser("once", help="run one round of checks")
    s.add_argument("--report", action="store_true", help="regenerate the report afterwards")
    s.set_defaults(func=cmd_once)

    s = sub.add_parser("run", help="check on a schedule until stopped")
    s.add_argument("--interval", type=int, help=f"seconds between rounds (default {config.INTERVAL_S})")
    s.add_argument("--demo", action="store_true", help=f"demo mode: every {config.DEMO_INTERVAL_S}s")
    s.add_argument("--report", action="store_true", help="regenerate the report after every round")
    s.add_argument("--rounds", type=int, help="stop after N rounds (handy for testing)")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("seed-demo", help="back-fill SYNTHETIC history for demos")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--seed", type=int, default=42, help="random seed (same seed = same data)")
    s.add_argument("--clear", action="store_true", help="delete all synthetic rows instead")
    s.set_defaults(func=cmd_seed_demo)

    s = sub.add_parser("report", help="generate reports/report.html and CSV exports")
    s.add_argument("--live-only", action="store_true", help="exclude synthetic rows")
    s.add_argument("--open", action="store_true", help="open the report in a browser")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("serve", help="local dashboard that regenerates the report on refresh")
    s.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 inside Docker / on a VM")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--monitor", action="store_true", help="also run the monitor loop in the background")
    s.add_argument("--interval", type=int)
    s.add_argument("--demo", action="store_true")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("health", help="exit 0 if the latest live check is recent")
    s.add_argument("--max-age", type=int, help="seconds (default 3 x MONITOR_INTERVAL)")
    s.set_defaults(func=cmd_health)

    s = sub.add_parser("prune", help="delete checks older than N days")
    s.add_argument("--days", type=int, default=config.RETENTION_DAYS or 90)
    s.set_defaults(func=cmd_prune)
    return p


def _on_sigterm(signum, frame):
    """`docker stop` / Azure send SIGTERM: treat it like Ctrl+C so the current
    DB transaction finishes and the process exits cleanly."""
    raise KeyboardInterrupt


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command != "health":     # keep the health probe's output short
        setup_logging(args.verbose)
    signal.signal(signal.SIGTERM, _on_sigterm)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
