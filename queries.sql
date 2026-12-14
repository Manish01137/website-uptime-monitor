-- =====================================================================
-- queries.sql  -  All analysis queries used by the report.
-- =====================================================================
-- report.py loads THIS file and runs each block by its "-- name:" tag, so
-- what you read here is exactly what produces the report.
--
-- Every query starts with the same CTE `base`:
--     :include_synthetic = 1  -> use live + seeded demo rows
--     :include_synthetic = 0  -> live rows only   (report --live-only)
-- and reads from the view v_checks (defined in schema.sql), which joins
-- checks with sites and adds IST columns (checked_at_ist, hour_ist, day_ist).
--
-- Convention: response-time averages use only SUCCESSFUL checks (is_up = 1).
-- A 10-second timeout is not a "response time", and mixing it in would make
-- a site that is down look merely slow.
-- =====================================================================


-- name: summary
-- Headline numbers for the summary cards. One row.
-- Uses plain aggregates (COUNT, SUM, AVG) over the whole data set.
-- SUM(is_up) works because is_up is stored as 0/1.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT
    COUNT(*)                                             AS total_checks,
    COALESCE(SUM(is_up), 0)                              AS up_checks,
    COUNT(*) - COALESCE(SUM(is_up), 0)                   AS failures,
    ROUND(100.0 * SUM(is_up) / NULLIF(COUNT(*), 0), 2)   AS uptime_pct,
    ROUND(AVG(CASE WHEN is_up = 1 THEN total_ms END), 1) AS avg_ms,
    COUNT(DISTINCT site_id)                              AS sites,
    COALESCE(SUM(is_synthetic), 0)                       AS synthetic_checks,
    COUNT(*) - COALESCE(SUM(is_synthetic), 0)            AS live_checks,
    MIN(checked_at_ist)                                  AS first_check_ist,
    MAX(checked_at_ist)                                  AS last_check_ist
FROM base;


-- name: site_stats
-- One row per site: uptime %, avg / p95 / max latency, failures, last status.
-- Shows CTEs + WINDOW FUNCTIONS:
--   * ROW_NUMBER() OVER (PARTITION BY site ORDER BY total_ms) numbers each
--     site's successful checks from fastest to slowest; COUNT(*) OVER (...)
--     gives the site's total n. The p95 is the value at position
--     ceil(0.95 * n)  ("nearest-rank" percentile). SQLite has no PERCENTILE
--     function, so we build it; (95*n + 99) / 100 is integer ceil(0.95*n).
--   * ROW_NUMBER() OVER (... ORDER BY checked_at DESC) = 1 picks the latest
--     check per site, i.e. its current status.
--   * RANK() OVER (ORDER BY ...) ranks sites by slowness and by reliability.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
),
agg AS (
    SELECT
        site_id, site_name, site_url, category, region,
        COUNT(*)                                             AS checks,
        SUM(is_up)                                           AS up_checks,
        COUNT(*) - SUM(is_up)                                AS failures,
        ROUND(100.0 * SUM(is_up) / COUNT(*), 2)              AS uptime_pct,
        ROUND(AVG(CASE WHEN is_up = 1 THEN total_ms END), 1) AS avg_ms,
        ROUND(MAX(CASE WHEN is_up = 1 THEN total_ms END), 1) AS max_ms
    FROM base
    GROUP BY site_id, site_name, site_url, category, region
),
ranked AS (
    SELECT site_id, total_ms,
           ROW_NUMBER() OVER (PARTITION BY site_id ORDER BY total_ms) AS rn,
           COUNT(*)     OVER (PARTITION BY site_id)                   AS n
    FROM base
    WHERE is_up = 1
),
p95 AS (
    SELECT site_id, ROUND(total_ms, 1) AS p95_ms
    FROM ranked
    WHERE rn = (95 * n + 99) / 100
),
latest AS (
    SELECT site_id, status_code, is_up, error_type, checked_at_ist, is_synthetic,
           ROW_NUMBER() OVER (PARTITION BY site_id ORDER BY checked_at DESC) AS rn
    FROM base
)
SELECT
    a.*,
    p.p95_ms,
    l.status_code     AS last_status,
    l.is_up           AS last_is_up,
    l.error_type      AS last_error,
    l.checked_at_ist  AS last_checked_ist,
    l.is_synthetic    AS last_is_synthetic,
    RANK() OVER (ORDER BY a.avg_ms DESC)     AS slowness_rank,     -- 1 = slowest
    RANK() OVER (ORDER BY a.uptime_pct ASC)  AS unreliability_rank -- 1 = least reliable
FROM agg a
LEFT JOIN p95    p ON p.site_id = a.site_id
LEFT JOIN latest l ON l.site_id = a.site_id AND l.rn = 1
ORDER BY a.avg_ms DESC;


-- name: hourly_pattern
-- Time-of-day pattern across ALL sites: GROUP BY the IST hour (0-23).
-- This is the query that answers "is the internet slower at 9 PM?".
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT
    hour_ist,
    COUNT(*)                                              AS checks,
    ROUND(AVG(CASE WHEN is_up = 1 THEN total_ms END), 1)  AS avg_ms,
    ROUND(AVG(CASE WHEN is_up = 1 THEN ttfb_ms  END), 1)  AS avg_ttfb_ms,
    COUNT(*) - SUM(is_up)                                 AS failures,
    ROUND(100.0 * SUM(is_up) / COUNT(*), 2)               AS uptime_pct
FROM base
GROUP BY hour_ist
ORDER BY hour_ist;


-- name: heatmap
-- Site x hour-of-day matrix of average latency (GROUP BY two columns).
-- The report pivots these rows into a 24-column grid.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT site_name, hour_ist, ROUND(AVG(total_ms), 1) AS avg_ms, COUNT(*) AS checks
FROM base
WHERE is_up = 1
GROUP BY site_id, site_name, hour_ist
ORDER BY site_name, hour_ist;


-- name: phase_breakdown
-- Where does the time go? Average of each network phase per site.
--   dns  = name resolution          tcp = 3-way handshake (~1 RTT)
--   tls  = TLS handshake (~1-2 RTT) ttfb = server think time + 1 RTT
--   download = everything left over (transferring the body)
-- MAX(0, x) (SQLite's 2-argument scalar max) clamps rounding noise.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT
    site_name,
    ROUND(AVG(dns_ms), 1)   AS dns_ms,
    ROUND(AVG(tcp_ms), 1)   AS tcp_ms,
    ROUND(AVG(tls_ms), 1)   AS tls_ms,
    ROUND(AVG(ttfb_ms), 1)  AS ttfb_ms,
    ROUND(AVG(MAX(0, total_ms - dns_ms - tcp_ms - tls_ms - ttfb_ms)), 1) AS download_ms,
    ROUND(AVG(total_ms), 1) AS total_ms
FROM base
WHERE is_up = 1
GROUP BY site_id, site_name
ORDER BY total_ms DESC;


-- name: outages
-- Downtime log using the classic "GAPS AND ISLANDS" technique.
-- 1. Number every check of a site in time order (rn_all), and separately
--    number checks within the same up/down state (rn_state).
-- 2. For consecutive checks with the same state, rn_all - rn_state is
--    constant, so it labels each unbroken "island" of failures.
-- 3. GROUP BY that label -> one row per outage: start, last failed check,
--    number of failed checks. LEAD() gives the time of the NEXT check, so
--    the first successful check after the island = when it recovered.
-- 4. Duration = recovered_at - started_at  (julianday difference in days * 1440 = minutes).
--    Outages still in progress have no recovery time; we measure up to now.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
),
ordered AS (
    SELECT
        site_id, site_name, checked_at, is_up, error_type, status_code, is_synthetic,
        ROW_NUMBER() OVER (PARTITION BY site_id ORDER BY checked_at)        AS rn_all,
        ROW_NUMBER() OVER (PARTITION BY site_id, is_up ORDER BY checked_at) AS rn_state,
        LEAD(checked_at) OVER (PARTITION BY site_id ORDER BY checked_at)    AS next_checked_at
    FROM base
),
islands AS (
    SELECT
        site_id, site_name,
        MIN(checked_at)                                        AS started_at,
        MAX(checked_at)                                        AS last_failed_at,
        COUNT(*)                                               AS failed_checks,
        GROUP_CONCAT(DISTINCT error_type)                      AS error_types,
        MAX(status_code)                                       AS http_status,
        MAX(is_synthetic)                                      AS synthetic,
        -- the island's last row has the largest next_checked_at; NULL means "still down"
        MAX(CASE WHEN next_checked_at IS NULL THEN 1 ELSE 0 END) AS ongoing,
        MAX(next_checked_at)                                   AS recovered_at
    FROM ordered
    WHERE is_up = 0
    GROUP BY site_id, site_name, rn_all - rn_state
)
SELECT
    site_name,
    datetime(started_at, '+330 minutes')                                AS started_ist,
    CASE WHEN ongoing = 1 THEN NULL
         ELSE datetime(recovered_at, '+330 minutes') END                AS recovered_ist,
    ongoing,
    failed_checks,
    error_types,
    http_status,
    synthetic,
    ROUND((julianday(CASE WHEN ongoing = 1 THEN 'now' ELSE recovered_at END)
           - julianday(started_at)) * 24 * 60, 1)                       AS duration_min
FROM islands
ORDER BY started_at DESC;


-- name: error_breakdown
-- How do sites fail? Count failures by error type.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT error_type, COUNT(*) AS failures, COUNT(DISTINCT site_id) AS sites_affected
FROM base
WHERE is_up = 0
GROUP BY error_type
ORDER BY failures DESC;


-- name: daily_trend
-- Day-by-day (IST) uptime and latency, with LAG() comparing each day to
-- the previous one: a window function that looks at the previous row.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
),
daily AS (
    SELECT day_ist,
           COUNT(*)                                             AS checks,
           ROUND(100.0 * SUM(is_up) / COUNT(*), 2)              AS uptime_pct,
           ROUND(AVG(CASE WHEN is_up = 1 THEN total_ms END), 1) AS avg_ms
    FROM base
    GROUP BY day_ist
)
SELECT day_ist, checks, uptime_pct, avg_ms,
       ROUND(avg_ms - LAG(avg_ms) OVER (ORDER BY day_ist), 1) AS avg_ms_change
FROM daily
ORDER BY day_ist;


-- name: peak_vs_offpeak
-- Compare evening peak (6 PM - midnight IST) with early morning (1-6 AM IST).
-- Conditional aggregation: AVG(CASE WHEN ... THEN x END) ignores NULLs.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT
    ROUND(AVG(CASE WHEN hour_ist BETWEEN 18 AND 23 THEN total_ms END), 1) AS peak_avg_ms,
    ROUND(AVG(CASE WHEN hour_ist BETWEEN 1  AND 6  THEN total_ms END), 1) AS offpeak_avg_ms
FROM base
WHERE is_up = 1;


-- name: export_checks
-- Raw data for the CSV export, with UTC and IST timestamps side by side.
WITH base AS (
    SELECT * FROM v_checks
    WHERE (:include_synthetic = 1 OR is_synthetic = 0) AND site_active = 1
)
SELECT id, site_name, site_url, checked_at AS checked_at_utc, checked_at_ist,
       status_code, is_up, dns_ms, tcp_ms, tls_ms, ttfb_ms, total_ms, size_bytes,
       error_type, error_detail, attempts, is_synthetic
FROM base
ORDER BY checked_at, site_name;
