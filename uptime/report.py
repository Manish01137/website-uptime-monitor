"""Builds reports/report.html (+ CSV exports) from the SQL in queries.sql.

Flow:  queries.sql --(sqlite3)--> rows --(Python)--> insights + JSON
       --> injected into templates/report.html --> one self-contained file
       (Chart.js is loaded from a CDN, all data is embedded in the page).
"""

import csv
import json
import logging
import re
from datetime import datetime

from . import config

log = logging.getLogger("report")


def load_queries(path=None) -> dict[str, str]:
    """Split queries.sql into {name: sql} using the '-- name: xyz' markers."""
    text = (path or config.QUERIES_FILE).read_text(encoding="utf-8")
    parts = re.split(r"^--\s*name:\s*(\w+)\s*$", text, flags=re.MULTILINE)
    # parts = [header, name1, sql1, name2, sql2, ...]
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}


def run_query(conn, sql: str, include_synthetic: bool) -> list[dict]:
    cur = conn.execute(sql, {"include_synthetic": 1 if include_synthetic else 0})
    return [dict(row) for row in cur.fetchall()]


def fmt_hour(h: int) -> str:
    """21 -> '9 PM'."""
    suffix = "AM" if h < 12 else "PM"
    return f"{(h % 12) or 12} {suffix}"


def fmt_minutes(m) -> str:
    if m is None:
        return "-"
    if m >= 1440:
        return f"{m / 1440:.1f} days"
    if m >= 60:
        return f"{m / 60:.1f} h"
    return f"{m:.0f} min"


def test_sites(d: dict) -> set[str]:
    """Names of sites in the 'test' category (the deliberately broken URL)."""
    return {x["site_name"] for x in d["site_stats"] if x["category"] == "test"}


def build_insights(d: dict) -> list[str]:
    """Turn query results into short plain-English findings."""
    out = []
    s = d["summary"]
    sites = [x for x in d["site_stats"] if x["avg_ms"] is not None]
    if not s["total_checks"]:
        return ["No data yet. Run `python monitor.py once` or `python monitor.py seed-demo`."]

    if sites:
        slow = max(sites, key=lambda x: x["avg_ms"])
        fast = min(sites, key=lambda x: x["avg_ms"])
        out.append(f"Slowest site is <b>{slow['site_name']}</b> (avg {slow['avg_ms']:.0f} ms, "
                   f"p95 {slow['p95_ms'] or 0:.0f} ms); fastest is <b>{fast['site_name']}</b> "
                   f"(avg {fast['avg_ms']:.0f} ms), so the slowest takes {slow['avg_ms'] / fast['avg_ms']:.1f}x as long.")

    worst = min(d["site_stats"], key=lambda x: x["uptime_pct"])
    if worst["uptime_pct"] < 100:
        out.append(f"Least reliable site is <b>{worst['site_name']}</b> with "
                   f"{worst['uptime_pct']:.2f}% uptime ({worst['failures']} failed checks).")
    # The deliberately broken test URL always "wins", so also name the worst real site.
    real = [x for x in d["site_stats"] if x["category"] != "test"]
    if worst["category"] == "test" and real:
        w2 = min(real, key=lambda x: x["uptime_pct"])
        if w2["uptime_pct"] < 100:
            out.append(f"Least reliable real site is <b>{w2['site_name']}</b> with "
                       f"{w2['uptime_pct']:.2f}% uptime ({w2['failures']} failed checks).")

    hours = [h for h in d["hourly_pattern"] if h["avg_ms"] is not None]
    if len(hours) >= 6:
        peak = max(hours, key=lambda h: h["avg_ms"])
        quiet = min(hours, key=lambda h: h["avg_ms"])
        out.append(f"Peak latency hour is <b>{fmt_hour(peak['hour_ist'])} IST</b> "
                   f"(avg {peak['avg_ms']:.0f} ms); quietest is {fmt_hour(quiet['hour_ist'])} IST "
                   f"({quiet['avg_ms']:.0f} ms).")
    pv = d["peak_vs_offpeak"][0] if d["peak_vs_offpeak"] else {}
    if pv.get("peak_avg_ms") and pv.get("offpeak_avg_ms"):
        diff = 100 * (pv["peak_avg_ms"] / pv["offpeak_avg_ms"] - 1)
        out.append(f"Evenings (6 PM-12 AM IST) are <b>{diff:+.0f}%</b> slower than early mornings "
                   f"(1-6 AM IST): {pv['peak_avg_ms']:.0f} ms vs {pv['offpeak_avg_ms']:.0f} ms.")

    # Outages per site (ignoring single-check blips for the headline)
    outages = d["outages"]
    if outages:
        per_site = {}
        for o in outages:
            per_site.setdefault(o["site_name"], []).append(o)
        name, items = max(per_site.items(), key=lambda kv: len(kv[1]))
        longest = max(items, key=lambda o: o["duration_min"] or 0)
        out.append(f"<b>{name}</b> had {len(items)} outage(s); the longest lasted "
                   f"{fmt_minutes(longest['duration_min'])} ({longest['error_types']}).")
        longest_all = max((o for o in outages if o["site_name"] not in test_sites(d)),
                          key=lambda o: o["duration_min"] or 0, default=None)
        if longest_all and longest_all is not longest:
            out.append(f"Longest outage: <b>{longest_all['site_name']}</b>, "
                       f"{fmt_minutes(longest_all['duration_min'])} from {longest_all['started_ist']} IST "
                       f"({longest_all['error_types']}).")
        ongoing = [o for o in outages if o["ongoing"]]
        if ongoing:
            names = ", ".join(f"{o['site_name']} ({o['error_types']})" for o in ongoing)
            out.append(f"Currently DOWN: <b>{names}</b>.")

    if d["error_breakdown"]:
        e = d["error_breakdown"][0]
        out.append(f"Most common failure type: <b>{e['error_type']}</b> "
                   f"({e['failures']} checks across {e['sites_affected']} site(s)).")

    phases = d["phase_breakdown"]
    if phases:
        tot = sum(p["total_ms"] for p in phases)
        ttfb = sum(p["ttfb_ms"] for p in phases)
        dns = sum(p["dns_ms"] for p in phases)
        out.append(f"Networks view: waiting for the server (TTFB) is <b>{100 * ttfb / tot:.0f}%</b> "
                   f"of response time on average, DNS only {100 * dns / tot:.0f}% (thanks to caching).")
        tls = max(phases, key=lambda p: p["tls_ms"])
        out.append(f"Slowest TLS handshake: <b>{tls['site_name']}</b> ({tls['tls_ms']:.0f} ms on average).")
    return out


def collect(conn, include_synthetic: bool = True) -> dict:
    queries = load_queries()
    data = {name: run_query(conn, sql, include_synthetic)
            for name, sql in queries.items() if name != "export_checks"}
    data["summary"] = data["summary"][0]
    data["insights"] = build_insights(data)
    data["meta"] = {
        "generated_ist": datetime.now(config.IST).strftime("%d %b %Y, %I:%M %p IST"),
        "include_synthetic": include_synthetic,
        "has_synthetic": data["summary"]["synthetic_checks"] > 0,
    }
    return data


def render_html(data: dict) -> str:
    template = config.TEMPLATE_FILE.read_text(encoding="utf-8")
    # '</' is escaped so a site name can never close the <script> tag early.
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return template.replace("/*__REPORT_DATA__*/null", payload)


def write_csv(path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        if not rows:
            f.write("")
            return
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def generate(conn, include_synthetic: bool = True, out_dir=None) -> dict:
    """Write report.html, checks.csv and site_summary.csv. Returns file paths."""
    out_dir = out_dir or config.REPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    data = collect(conn, include_synthetic)

    # Live-only output gets its own file names so it never overwrites the full report.
    suffix = "" if include_synthetic else "_live"
    html_path = out_dir / f"report{suffix}.html"
    checks_csv = out_dir / f"checks{suffix}.csv"
    summary_csv = out_dir / f"site_summary{suffix}.csv"
    data["meta"]["checks_csv"] = checks_csv.name     # used by the download links
    data["meta"]["summary_csv"] = summary_csv.name

    write_csv(checks_csv, run_query(conn, load_queries()["export_checks"], include_synthetic))
    write_csv(summary_csv, data["site_stats"])
    html_path.write_text(render_html(data), encoding="utf-8")

    s = data["summary"]
    log.info("Report: %s checks, %s%% uptime, %s ms avg -> %s",
             s["total_checks"], s["uptime_pct"], s["avg_ms"], html_path)
    return {"html": html_path, "checks_csv": checks_csv, "summary_csv": summary_csv, "data": data}
