"""Production health monitor with independent webhook and email delivery.

It deliberately has no Docker socket and cannot restart or mutate services.
Readiness, web liveness and backup freshness are enough to tell an operator
that the single-host deployment needs attention without making the monitor a
second orchestrator.
"""

from __future__ import annotations

import json
import logging
import os
import smtplib
import ssl
import stat
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from http.client import HTTPException
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format='{"service":"monitor","level":"%(levelname)s","message":"%(message)s"}',
)
logger = logging.getLogger("production-monitor")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


TARGETS = {
    "core-api": "http://core-api:8080/health/ready",
    "ai-service": "http://ai-service:8000/health/ready",
    "web": "http://web:3000/health",
    # Not a liveness probe. A source that polls successfully for days and has
    # never stored a document is broken, and nothing else here can see it:
    # `openai-news` held zero items for 37 days while every check above stayed
    # green. 503 when any source is in that state, and the body names them.
    "sources": "http://ai-service:8000/health/sources",
}


def _stalled_detail(body: bytes) -> str:
    """Name the sources rather than making an operator go and look."""
    try:
        rows = json.loads(body).get("stalled") or []
        if not isinstance(rows, list) or any("error" in row for row in rows):
            return "source_check_unavailable"
        ids = [str(row.get("source_id")) for row in rows if row.get("source_id")]
    except (ValueError, AttributeError, TypeError, RecursionError):
        return "source_check_unavailable"
    if not ids:
        return "source_check_unavailable"
    return "stalled: " + ", ".join(ids[:6]) + (" …" if len(ids) > 6 else "")


def check_url(name: str, url: str, *, timeout: float = 5.0) -> Check:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - fixed URLs
            if response.status != 200:
                return Check(name, False, f"http_{response.status}")
            return Check(name, True, "ok")
    except urllib.error.HTTPError as exc:
        # `/health/sources` answers 503 *with a body* naming what is stalled.
        # urllib raises on 503, so the body has to be read from the exception.
        if name == "sources" and exc.code == 503:
            try:
                return Check(name, False, _stalled_detail(exc.read(16 * 1024)))
            except (OSError, HTTPException):
                return Check(name, False, "http_503")
        return Check(name, False, f"http_{exc.code}")
    except (OSError, HTTPException) as exc:
        return Check(name, False, type(exc).__name__)


STATUS_FILE = Path("/run/ahr-backup-status/status.json")
STATUS_LIMIT = 1024
VERIFY_GRACE_SECONDS = 240  # backup-status.py publishes UNVERIFIED while hashing.


def _instant(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError
    return result.astimezone(UTC)


def check_backup(path: Path, *, max_age_seconds: int, now: float | None = None) -> Check:
    """Match BackupOverviewStatus's observation contract, then apply the backup age SLO."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return Check("backup", False, "status_unreadable")
        with path.open("rb") as stream:
            raw = stream.read(STATUS_LIMIT + 1)
        if len(raw) > STATUS_LIMIT:
            raise ValueError
        record = json.loads(raw.decode("utf-8"))
        if not isinstance(record, dict):
            raise ValueError
        observed = _instant(record["observedAt"])
        status = record["checksumStatus"]
        current = datetime.now(UTC) if now is None else datetime.fromtimestamp(now, UTC)
        if observed > current + timedelta(seconds=5):
            raise ValueError
        if current - observed > timedelta(seconds=300):
            return Check("backup", False, "status_stale")
        if record["backupAt"] is None and status == "UNVERIFIED":
            return Check("backup", False, "missing")
        backup = _instant(record["backupAt"])
        if backup > observed or status not in ("PASSED", "FAILED", "UNVERIFIED"):
            raise ValueError
    except FileNotFoundError:
        return Check("backup", False, "status_missing")
    except OSError:
        return Check("backup", False, "status_unreadable")
    except (ValueError, KeyError, OverflowError, RecursionError):
        return Check("backup", False, "status_invalid")

    age = (current - backup).total_seconds()
    if status == "FAILED":
        return Check("backup", False, "checksum_failed")
    if age > max_age_seconds:
        return Check("backup", False, "stale")
    if status == "UNVERIFIED":
        return Check("backup", False, "checksum_unverified")
    return Check("backup", True, f"age_{max(0, int(age))}s")


def run_checks() -> list[Check]:
    checks = [check_url(name, url) for name, url in TARGETS.items()]
    checks.append(
        check_backup(
            STATUS_FILE,
            max_age_seconds=int(os.environ.get("BACKUP_MAX_AGE_SECONDS", "93600")),
        )
    )
    return checks


def notify_webhook(message: str) -> bool:
    webhook = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    if not webhook:
        return False
    request = urllib.request.Request(
        webhook,
        data=json.dumps({"text": message}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - operator URL
            return 200 <= int(response.status) < 300
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        logger.error("failed to deliver alert: %s", type(exc).__name__)
        return False


def notify_email(message: str) -> bool:
    recipient = os.environ.get("ALERT_EMAIL_TO", "").strip()
    if not recipient:
        return False

    host = os.environ.get("SMTP_HOST", "").strip()
    sender = os.environ.get("EMAIL_FROM", "").strip()
    if not host or not sender:
        logger.error("alert email is incomplete; host_or_sender_missing")
        return False

    email = EmailMessage()
    email["Subject"] = "AI Hot Radar production alert"
    email["From"] = sender
    email["To"] = recipient
    email.set_content(message)

    port = int(os.environ.get("SMTP_PORT", "587"))
    auth = os.environ.get("SMTP_AUTH", "true").lower() == "true"
    starttls = os.environ.get("SMTP_STARTTLS", "true").lower() == "true"
    username = os.environ.get("SMTP_USERNAME", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")

    try:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.ehlo()
            if starttls:
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            if auth:
                smtp.login(username, password)
            smtp.send_message(email)
        return True
    except (OSError, smtplib.SMTPException, TimeoutError, ValueError) as exc:
        logger.error("failed to deliver alert email: %s", type(exc).__name__)
        return False


def channels() -> dict[str, Callable[[str], bool]]:
    configured: dict[str, Callable[[str], bool]] = {}
    if os.environ.get("ALERT_WEBHOOK_URL", "").strip():
        configured["webhook"] = notify_webhook
    if os.environ.get("ALERT_EMAIL_TO", "").strip():
        configured["email"] = notify_email
    return configured


@dataclass
class Delivery:
    """Each channel can only recover an incident it actually received."""

    alerted: bool = False
    attempts: int = 0
    retry_at: float = 0

    def update(self, check: Check, channel: str, send: Callable[[str], bool], now: float) -> None:
        needs_alert = not check.ok
        if self.alerted == needs_alert:
            self.attempts = 0
            self.retry_at = 0
            return
        if now < self.retry_at:
            return
        event = "recovered" if check.ok else "alert"
        message = f"AI Hot Radar {event}: {check.name}"
        if not check.ok:
            message += f" {check.detail}"
        try:
            delivered = send(message)
        except (OSError, ValueError, HTTPException) as exc:
            logger.error("notification error: channel=%s error=%s", channel, type(exc).__name__)
            delivered = False
        if delivered:
            self.alerted = needs_alert
            self.attempts = 0
            self.retry_at = 0
            logger.info("delivered: name=%s event=%s channel=%s", check.name, event, channel)
            return
        # Three attempts per burst. A continuing outage is rechecked after cooldown.
        delay = (60, 120, 900)[self.attempts]
        self.attempts = (self.attempts + 1) % 3
        self.retry_at = now + delay
        logger.error(
            "not delivered: name=%s event=%s channel=%s retry_after=%ss",
            check.name,
            event,
            channel,
            delay,
        )


@dataclass
class MonitorState:
    failures: int = 0
    verifying_since: float | None = None
    deliveries: dict[str, Delivery] = field(default_factory=dict)

    def update(self, check: Check, *, threshold: int, now: float) -> None:
        if check.name == "backup" and check.detail == "checksum_unverified":
            if self.verifying_since is None:
                self.verifying_since = now
            if now - self.verifying_since < VERIFY_GRACE_SECONDS:
                return  # Neither a failure nor proof that a previous failure recovered.
        else:
            self.verifying_since = None

        if check.ok:
            self.failures = 0
        else:
            self.failures += 1
            logger.warning(
                "check failed: name=%s detail=%s consecutive=%s",
                check.name,
                check.detail,
                self.failures,
            )
        for name, send in channels().items():
            delivery = self.deliveries.setdefault(name, Delivery())
            if check.ok or self.failures >= threshold or delivery.alerted:
                delivery.update(check, name, send, now)


def main() -> int:
    once = "--once" in sys.argv
    threshold = max(int(os.environ.get("ALERT_FAILURE_THRESHOLD", "3")), 1)
    interval = max(int(os.environ.get("MONITOR_INTERVAL_SECONDS", "60")), 10)
    states = {name: MonitorState() for name in (*TARGETS, "backup")}
    if not channels():
        logger.error("no alert channel is configured")

    while True:
        checks = run_checks()
        for check in checks:
            states[check.name].update(check, threshold=threshold, now=time.monotonic())

        if once:
            return 0 if all(check.ok for check in checks) else 1
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
