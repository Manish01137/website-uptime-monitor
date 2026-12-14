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
"""

import argparse
import logging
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
        log.info("Stopped by user")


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
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
