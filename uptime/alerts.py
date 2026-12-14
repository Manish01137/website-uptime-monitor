"""Optional alerts (off by default). A site triggers ONE alert when it has
failed exactly ALERT_AFTER_FAILURES live checks in a row, and one
"recovered" message when it comes back. Credentials come from env vars:

  ALERTS_ENABLED=1
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID                      (Telegram)
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD,
  ALERT_EMAIL_FROM, ALERT_EMAIL_TO                          (e-mail)
"""

import json
import logging
import os
import smtplib
import urllib.parse
import urllib.request
from email.message import EmailMessage

from . import config, db

log = logging.getLogger("alerts")


def _send_telegram(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                data=data, timeout=10) as resp:
        json.load(resp)


def _send_email(subject: str, text: str) -> None:
    host, to = os.environ.get("SMTP_HOST"), os.environ.get("ALERT_EMAIL_TO")
    if not (host and to):
        return
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    msg["From"] = os.environ.get("ALERT_EMAIL_FROM", os.environ.get("SMTP_USER", "monitor@localhost"))
    msg.set_content(text)
    with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", 587)), timeout=15) as smtp:
        smtp.starttls()
        if os.environ.get("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        smtp.send_message(msg)


def notify(subject: str, text: str) -> None:
    log.warning("ALERT: %s", text)
    if not config.ALERTS_ENABLED:
        return
    for sender in (lambda: _send_telegram(text), lambda: _send_email(subject, text)):
        try:
            sender()
        except Exception as exc:  # an alert failure must never stop monitoring
            log.error("Could not send alert: %s", exc)


def evaluate(conn, results: list[dict]) -> None:
    """Called after each round has been saved to the DB."""
    n = config.ALERT_AFTER_FAILURES
    for r in results:
        recent = db.last_checks(conn, r["site_id"], n + 1)  # newest first
        downs = [row["is_up"] == 0 for row in recent]
        # Down: exactly the last n failed and the one before was OK (or no history).
        if len(downs) >= n and all(downs[:n]) and (len(downs) == n or not downs[n]):
            notify(f"[DOWN] {r['site_name']}",
                   f"🔴 {r['site_name']} is DOWN: {n} failed checks in a row "
                   f"({r['error_type']}: {r['error_detail']})")
        # Recovered: this check OK, and the previous n were all failures.
        elif len(downs) == n + 1 and not downs[0] and all(downs[1:]):
            notify(f"[UP] {r['site_name']}", f"🟢 {r['site_name']} has RECOVERED "
                   f"(HTTP {r['status_code']}, {r['total_ms']:.0f} ms)")
