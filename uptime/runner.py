"""One monitoring round, and the scheduling loop around it."""

import logging
import threading
import time

from . import alerts, checker, config, db, report

log = logging.getLogger("monitor")

# Only one round at a time (the dashboard's "check now" button and the
# background loop could otherwise overlap).
_round_lock = threading.Lock()


def run_once(conn) -> list[dict]:
    with _round_lock:
        sites = db.sync_sites(conn)              # pick up edits to sites.json
        log.info("Checking %d sites (timeout %ss, retries %d, %d threads)...",
                 len(sites), config.TIMEOUT_S, config.RETRIES, config.MAX_WORKERS)
        started = time.perf_counter()
        results = checker.check_all(sites)
        db.insert_checks(conn, results)

        for r in sorted(results, key=lambda r: r["site_name"]):
            phases = (f"dns={r['dns_ms']:6.0f} tcp={r['tcp_ms']:6.0f} tls={r['tls_ms']:6.0f} "
                      f"ttfb={r['ttfb_ms']:6.0f} total={r['total_ms']:7.0f} ms")
            if r["is_up"]:
                log.info("UP    %-20s %s  %s  %s bytes", r["site_name"], r["status_code"], phases,
                         f"{r['size_bytes']:,}")
            else:
                log.warning("DOWN  %-20s %-4s %s  %s (%s) after %d attempt(s)", r["site_name"],
                            r["status_code"] or "-", phases, r["error_type"], r["error_detail"],
                            r["attempts"])
        up = sum(r["is_up"] for r in results)
        log.info("Round done in %.1fs: %d/%d sites up", time.perf_counter() - started, up, len(results))
        alerts.evaluate(conn, results)
        return results


def run_forever(conn, interval: int, make_report: bool = False, rounds: int | None = None,
                stop_event: threading.Event | None = None) -> None:
    """Simple scheduler: run a round, then sleep until the next interval
    boundary. (Sleeping 'interval minus time taken' keeps rounds evenly
    spaced; APScheduler or cron would do the same job.)"""
    log.info("Monitoring every %ss. Press Ctrl+C to stop.", interval)
    done = 0
    last_prune = None
    while True:
        start = time.monotonic()
        try:
            run_once(conn)
            if make_report:
                report.generate(conn)
            # Retention: at most once a day, drop rows older than RETENTION_DAYS
            if config.RETENTION_DAYS > 0 and (last_prune is None or start - last_prune > 86400):
                removed = db.prune(conn, config.RETENTION_DAYS)
                last_prune = start
                if removed:
                    log.info("Retention: deleted %d checks older than %d days", removed,
                             config.RETENTION_DAYS)
        except Exception:  # keep going: one bad round must not kill the monitor
            log.exception("Round failed")
        done += 1
        if rounds is not None and done >= rounds:
            return
        wait = max(0.0, interval - (time.monotonic() - start))
        log.info("Next round in %.0fs", wait)
        if stop_event:
            if stop_event.wait(wait):
                return
        else:
            time.sleep(wait)
