-- =====================================================================
-- schema.sql  -  Website Uptime & Performance Monitor (SQLite)
-- =====================================================================
-- Normalised design (3NF):
--   * `sites`  holds one row per monitored website (static facts).
--   * `checks` holds one row per probe (facts that change every check).
--   A check refers to its site through a FOREIGN KEY, so the URL/name is
--   stored once and never duplicated across ~30,000 check rows.
--
-- All timestamps are stored in UTC as ISO-8601 text ('YYYY-MM-DD HH:MM:SS').
-- They are converted to IST (UTC+05:30) only when displayed / analysed.
-- =====================================================================

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sites (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT    NOT NULL UNIQUE,
    url       TEXT    NOT NULL UNIQUE,
    category  TEXT    NOT NULL DEFAULT 'other',
    region    TEXT    NOT NULL DEFAULT 'Global',
    active    INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))   -- 0 = removed from sites.json
);

CREATE TABLE IF NOT EXISTS checks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id       INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
    checked_at    TEXT    NOT NULL,                 -- UTC, 'YYYY-MM-DD HH:MM:SS'
    status_code   INTEGER,                          -- NULL when no HTTP response at all
    is_up         INTEGER NOT NULL CHECK (is_up IN (0, 1)),
    dns_ms        REAL,                             -- DNS lookup
    tcp_ms        REAL,                             -- TCP 3-way handshake
    tls_ms        REAL,                             -- TLS handshake
    ttfb_ms       REAL,                             -- request sent -> first byte (server wait)
    total_ms      REAL,                             -- whole check, end to end
    size_bytes    INTEGER,                          -- response body bytes (as sent on the wire)
    error_type    TEXT,                             -- NULL when OK, else TIMEOUT / DNS_FAILURE / ...
    error_detail  TEXT,                             -- human-readable error message
    attempts      INTEGER NOT NULL DEFAULT 1,       -- 1 + number of retries used
    is_synthetic  INTEGER NOT NULL DEFAULT 0 CHECK (is_synthetic IN (0, 1))  -- 1 = seeded demo data
);

-- Index 1: almost every query filters/sorts one site's checks by time
-- ("last 3 checks of site X", per-site percentiles, outage detection).
-- A composite index (site_id, checked_at) serves all of those directly.
CREATE INDEX IF NOT EXISTS idx_checks_site_time ON checks (site_id, checked_at);

-- Index 2: time-range queries across all sites ("last 24 hours").
CREATE INDEX IF NOT EXISTS idx_checks_time ON checks (checked_at);

-- Convenience view: joins site info and adds IST columns, so analysis
-- queries stay short. 330 minutes = 5h30m = the IST offset from UTC.
CREATE VIEW IF NOT EXISTS v_checks AS
SELECT
    c.*,
    s.name      AS site_name,
    s.url       AS site_url,
    s.category  AS category,
    s.region    AS region,
    s.active    AS site_active,
    datetime(c.checked_at, '+330 minutes')                           AS checked_at_ist,
    CAST(strftime('%H', c.checked_at, '+330 minutes') AS INTEGER)    AS hour_ist,
    date(c.checked_at, '+330 minutes')                               AS day_ist
FROM checks c
JOIN sites  s ON s.id = c.site_id;
