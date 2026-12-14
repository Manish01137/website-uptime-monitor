"""The network probe (Networks topic).

Why not just `requests.get()`? Because requests hides the individual
phases of a request. To measure them separately we do each step by hand
with the standard library:

    1. DNS lookup      socket.getaddrinfo()          hostname -> IP address
    2. TCP connect     socket.connect()              SYN, SYN-ACK, ACK (1 round trip)
    3. TLS handshake   ssl.SSLContext.wrap_socket()  cert exchange + key agreement
    4. TTFB            http.client request/response  request sent -> first response byte
    5. Download        resp.read()                   rest of the body

time.perf_counter() (a monotonic, high-resolution clock) is read before
and after each step. Redirects (e.g. microsoft.com -> /en-in) are
followed, and the phase timings of every hop are added together.
"""

import http.client
import logging
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

from . import config
from .db import TS_FORMAT

log = logging.getLogger("checker")

try:  # certifi gives an up-to-date CA bundle on every OS (macOS Python lacks one)
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:  # pragma: no cover
    _SSL_CONTEXT = ssl.create_default_context()

REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_BODY_BYTES = 10 * 1024 * 1024  # don't download more than 10 MB per check


class CheckError(Exception):
    """A failed check, with one of our error-type labels."""

    def __init__(self, error_type: str, detail: str):
        super().__init__(detail)
        self.error_type = error_type
        self.detail = detail


def classify_exception(exc: BaseException) -> tuple[str, str]:
    """Map a Python exception to a short, explainable error type.
    Order matters: some exception classes inherit from others."""
    detail = f"{type(exc).__name__}: {exc}"[:300]
    if isinstance(exc, CheckError):
        return exc.error_type, exc.detail
    if isinstance(exc, socket.gaierror):                  # getaddrinfo failed
        return "DNS_FAILURE", detail
    if isinstance(exc, (socket.timeout, TimeoutError)):   # no answer within TIMEOUT_S
        return "TIMEOUT", detail
    if isinstance(exc, ssl.SSLError):                     # bad cert, handshake failure
        return "SSL_ERROR", detail
    if isinstance(exc, ConnectionRefusedError):           # TCP RST in reply to SYN
        return "CONNECTION_REFUSED", detail
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError,
                        http.client.RemoteDisconnected)):
        return "CONNECTION_RESET", detail
    if isinstance(exc, http.client.HTTPException):
        return "PROTOCOL_ERROR", detail
    if isinstance(exc, OSError):                          # unreachable network etc.
        return "NETWORK_ERROR", detail
    return "UNKNOWN_ERROR", detail


def _resolve(host: str, port: int):
    """DNS lookup. Prefer IPv4 because IPv6 routes are often broken on campus Wi-Fi."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    infos.sort(key=lambda info: 0 if info[0] == socket.AF_INET else 1)
    return infos[0]  # (family, type, proto, canonname, sockaddr)


@contextmanager
def _timed(timings: dict, phase: str):
    """Add the time spent inside the `with` block to timings[phase] (in ms).
    The `finally` means a phase that FAILS is still timed, e.g. a 10 s TCP timeout."""
    t0 = time.perf_counter()
    try:
        yield
    finally:
        timings[phase] += (time.perf_counter() - t0) * 1000


def probe(url: str) -> dict:
    """One attempt at checking `url`. Always returns a dict; on failure the
    phases measured so far are kept, and error_type is set."""
    t = {"dns_ms": 0.0, "tcp_ms": 0.0, "tls_ms": 0.0, "ttfb_ms": 0.0}
    result = {"status_code": None, "size_bytes": None, "error_type": None,
              "error_detail": None, "final_url": url}
    start = time.perf_counter()
    current = url
    sock = None
    try:
        for _hop in range(config.MAX_REDIRECTS + 1):
            parts = urlsplit(current)
            host = parts.hostname
            https = parts.scheme == "https"
            port = parts.port or (443 if https else 80)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query

            # 1) DNS --------------------------------------------------------
            with _timed(t, "dns_ms"):
                family, socktype, proto, _, sockaddr = _resolve(host, port)

            # 2) TCP 3-way handshake ----------------------------------------
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(config.TIMEOUT_S)
            with _timed(t, "tcp_ms"):
                sock.connect(sockaddr)

            # 3) TLS handshake (only for https). server_hostname = SNI, and
            #    it is also the name the certificate is verified against.
            if https:
                with _timed(t, "tls_ms"):
                    sock = _SSL_CONTEXT.wrap_socket(sock, server_hostname=host)

            # 4) HTTP request -> first byte (TTFB) ---------------------------
            conn = http.client.HTTPConnection(host, port, timeout=config.TIMEOUT_S)
            conn.sock = sock  # reuse our already-connected (and encrypted) socket
            with _timed(t, "ttfb_ms"):
                conn.request("GET", path, headers={
                "Host": host if parts.port is None else f"{host}:{port}",
                "User-Agent": config.USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Encoding": "gzip, deflate",   # realistic: size = bytes on the wire
                "Connection": "close",
            })
                resp = conn.getresponse()  # returns once status line + headers arrive

            # 5) Download the body ------------------------------------------
            body = resp.read(MAX_BODY_BYTES)
            result["status_code"] = resp.status
            result["size_bytes"] = len(body)
            location = resp.getheader("Location")
            conn.close()
            sock = None

            if resp.status in REDIRECT_CODES and location:
                current = urljoin(current, location)   # follow the redirect
                result["final_url"] = current
                continue
            break
        else:
            raise CheckError("TOO_MANY_REDIRECTS", f"more than {config.MAX_REDIRECTS} redirects")

        status = result["status_code"]
        if status >= 500:
            result["error_type"], result["error_detail"] = "HTTP_5XX", f"HTTP {status}"
        elif status >= 400:
            result["error_type"], result["error_detail"] = "HTTP_4XX", f"HTTP {status}"
    except Exception as exc:  # noqa: BLE001 - we classify every failure
        result["error_type"], result["error_detail"] = classify_exception(exc)
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    result.update({k: round(v, 2) for k, v in t.items()})
    result["total_ms"] = round((time.perf_counter() - start) * 1000, 2)
    # A site is "up" when it answered with a non-error HTTP status (< 400).
    result["is_up"] = 1 if result["error_type"] is None else 0
    return result


def check_site(site) -> dict:
    """Check one site with retries. Only failures that might be temporary
    (network errors, 5xx) are retried; a 404 will still be 404 in 2 seconds."""
    checked_at = datetime.now(timezone.utc).strftime(TS_FORMAT)
    attempts = 0
    while True:
        attempts += 1
        result = probe(site["url"])
        retryable = result["error_type"] not in (None, "HTTP_4XX")
        if not retryable or attempts > config.RETRIES:
            break
        log.debug("%s failed (%s), retrying in %ss", site["name"], result["error_type"],
                  config.RETRY_DELAY_S)
        time.sleep(config.RETRY_DELAY_S)

    result.update(site_id=site["id"], site_name=site["name"], checked_at=checked_at,
                  attempts=attempts, is_synthetic=0)
    return result


def check_all(sites) -> list[dict]:
    """Check every site concurrently. Checks spend almost all their time
    waiting on the network (I/O-bound), so threads give a big speed-up even
    with Python's GIL: 16 sites take ~ the time of the slowest one."""
    with ThreadPoolExecutor(max_workers=config.MAX_WORKERS) as pool:
        return list(pool.map(check_site, sites))
