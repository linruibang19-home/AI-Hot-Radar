"""Production assets are executable gates, not deployment-shaped prose."""

from __future__ import annotations

import importlib.util
import json
import os
import runpy
import shutil
import smtplib
import subprocess
import sys
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]


def load_monitor():
    path = REPO / "infra" / "scripts" / "monitor.py"
    spec = importlib.util.spec_from_file_location("production_monitor", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_preflight_accepts_only_the_explicit_structural_fixture() -> None:
    if shutil.which("sh") is None:
        pytest.skip("POSIX shell validation runs in the Linux CI/container gate")
    result = subprocess.run(
        [
            "sh",
            str(REPO / "infra" / "scripts" / "preflight.sh"),
            str(REPO / "infra" / "compose" / "preflight.env.example"),
        ],
        env={**os.environ, "PREFLIGHT_ALLOW_EXAMPLE": "true"},
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "preflight OK" in result.stdout


def test_preflight_rejects_a_mutable_image_tag(tmp_path: Path) -> None:
    if shutil.which("sh") is None:
        pytest.skip("POSIX shell validation runs in the Linux CI/container gate")
    source = (REPO / "infra" / "compose" / "preflight.env.example").read_text(encoding="utf-8")
    candidate = tmp_path / "production.env"
    candidate.write_text(
        source.replace("PREFLIGHT_EXAMPLE=true", "PREFLIGHT_EXAMPLE=false").replace(
            "IMAGE_TAG=sha-0000000000000000000000000000000000000000",
            "IMAGE_TAG=latest",
        )
    )
    candidate.chmod(0o600)
    result = subprocess.run(
        ["sh", str(REPO / "infra" / "scripts" / "preflight.sh"), str(candidate)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "immutable" in result.stderr


def test_production_compose_exposes_only_caddy() -> None:
    compose = yaml.safe_load(
        (REPO / "infra" / "compose" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    )
    services = compose["services"]
    exposed = {name for name, service in services.items() if service.get("ports")}
    assert exposed == {"caddy"}
    assert all("build" not in service for service in services.values())
    assert services["restore-verify"]["profiles"] == ["tools"]
    assert services["monitor"]["healthcheck"]["disable"] is True
    for service_name in ("ai-service", "scheduler", "pipeline"):
        assert services[service_name]["depends_on"]["redis"]["condition"] == "service_healthy"


def test_release_build_waits_for_the_reusable_full_gate() -> None:
    release = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/ci.yml" in release
    assert "needs: verify" in release
    assert "workflow_call:" in ci


def test_caddy_trusts_cloudflare_strictly_instead_of_private_ranges() -> None:
    caddy = (REPO / "infra" / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    assert "trusted_proxies_strict" in caddy
    assert "client_ip_headers CF-Connecting-IP" in caddy
    assert "103.21.244.0/22" in caddy
    assert "2c0f:f248::/32" in caddy
    assert "trusted_proxies static private_ranges" not in caddy


def test_monitor_reads_only_the_verifier_status() -> None:
    services = yaml.safe_load(
        (REPO / "infra/compose/docker-compose.prod.yml").read_text(encoding="utf-8")
    )["services"]
    monitor = services["monitor"]
    assert "backup_status:/run/ahr-backup-status:ro" in monitor["volumes"]
    assert all("/backups" not in mount for mount in monitor["volumes"])
    assert "BACKUP_DIR" not in monitor["environment"]
    assert "backup-status" in monitor["depends_on"]


def test_source_check_error_is_not_an_empty_feed() -> None:
    monitor = load_monitor()
    assert monitor._stalled_detail(b'{"stalled":[{"source_id":"sample"}]}') == "stalled: sample"
    for body in (b'{"stalled":[{"error":"OperationalError"}]}', b"invalid", b'{"stalled":1}'):
        assert monitor._stalled_detail(body) == "source_check_unavailable"


def test_real_verifier_observation_reaches_monitor_without_archive_access(tmp_path: Path) -> None:
    m = load_monitor()
    observer = runpy.run_path(str(REPO / "infra/scripts/backup-status.py"))["Observer"]
    backups = tmp_path / "private"
    backups.mkdir()
    record = tmp_path / "status.json"
    verifier = observer(backups, record)
    verifier.refresh()
    assert m.check_backup(record, max_age_seconds=93600).detail == "missing"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dump = backups / f"ai_hot_radar-{stamp}.dump"
    dump.write_bytes(b"abc")
    verifier.refresh()
    age_limit = 93600
    assert m.check_backup(record, max_age_seconds=age_limit).detail == "checksum_unverified"
    digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    dump.with_suffix(".dump.sha256").write_text(f"{digest}  {dump.name}\n", encoding="ascii")
    verifier.refresh()
    assert m.check_backup(record, max_age_seconds=age_limit).ok
    dump.write_bytes(b"broken")
    verifier.refresh()
    assert m.check_backup(record, max_age_seconds=age_limit).detail == "checksum_failed"


def test_monitor_distinguishes_unreadable_status_from_missing_archive(tmp_path: Path) -> None:
    monitor = load_monitor()
    path = tmp_path / "status.json"
    assert monitor.check_backup(path, max_age_seconds=60).detail == "status_missing"
    assert monitor.check_backup(tmp_path, max_age_seconds=60).detail == "status_unreadable"
    for raw in (b"not JSON", b"[]", b"{}", b"\xff", b" " * 1025, b"[" * 512 + b"]" * 512):
        path.write_bytes(raw)
        assert monitor.check_backup(path, max_age_seconds=60).detail == "status_invalid"


@pytest.mark.parametrize(
    ("backup", "status", "observed", "detail"),
    [
        ("00:15:40+00:00", "PASSED", "00:16:40Z", "age_60s"),
        ("00:15:39+00:00", "PASSED", "00:16:40Z", "stale"),
        ("00:16:00Z", "FAILED", "00:16:40Z", "checksum_failed"),
        ("00:16:00Z", "UNVERIFIED", "00:16:40Z", "checksum_unverified"),
        (None, "UNVERIFIED", "00:16:40Z", "missing"),
        (None, "PASSED", "00:16:40Z", "status_invalid"),
        ("00:11:39Z", "PASSED", "00:11:39Z", "status_stale"),
        ("00:16:00Z", "PASSED", "00:16:46Z", "status_invalid"),
        ("00:16:41Z", "PASSED", "00:16:40Z", "status_invalid"),
        ("00:16:00", "PASSED", "00:16:40Z", "status_invalid"),
        ("00:16:00Z", "UNKNOWN", "00:16:40Z", "status_invalid"),
    ],
)
def test_backup_status_contract(tmp_path: Path, backup, status, observed, detail) -> None:
    monitor = load_monitor()
    path = tmp_path / "status.json"
    record = {
        "backupAt": "1970-01-01T" + backup if backup else None,
        "checksumStatus": status,
        "observedAt": "1970-01-01T" + observed,
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    result = monitor.check_backup(path, max_age_seconds=60, now=1000)
    assert result.detail == detail
    assert result.ok == (detail == "age_60s")


def test_backup_script_catalog_checks_before_publishing_dump() -> None:
    script = (REPO / "infra" / "scripts" / "backup.sh").read_text(encoding="utf-8")
    assert 'pg_restore --list "$target.partial"' in script
    assert 'sha256sum "$target"' in script
    assert "BACKUP_RUN_ONCE" in script


def test_verify_window_does_not_send_early_alert_or_spurious_recovery(monkeypatch) -> None:
    m = load_monitor()
    events = []

    def record(msg):
        events.append(msg)
        return True

    monkeypatch.setattr(m, "channels", lambda: {"test": record})
    state = m.MonitorState()
    pending = m.Check("backup", False, "checksum_unverified")
    passed = m.Check("backup", True, "age_60s")
    for now in (0, 60, 120, 180, 239):
        state.update(pending, threshold=1, now=now)
    assert events == []
    state.update(pending, threshold=1, now=240)
    assert events == ["AI Hot Radar alert: backup checksum_unverified"]
    state.update(m.Check("backup", False, "checksum_failed"), threshold=1, now=260)
    state.update(pending, threshold=1, now=300)
    assert len(events) == 1
    state.update(passed, threshold=1, now=360)
    assert events[-1] == "AI Hot Radar recovered: backup"


def test_only_unsuccessful_channels_retry_both_edges(monkeypatch) -> None:
    m = load_monitor()
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://alerts.invalid")
    monkeypatch.setenv("ALERT_EMAIL_TO", "test@example.invalid")
    web, email = [], []
    outcomes = iter([False, True, False, True])

    def mail(msg):
        email.append(msg)
        return next(outcomes)

    def webhook(msg):
        web.append(msg)
        return True

    monkeypatch.setattr(m, "notify_email", mail)
    monkeypatch.setattr(m, "notify_webhook", webhook)
    state = m.MonitorState()
    failed = m.Check("sources", False, "stalled: sample")
    healthy = m.Check("sources", True, "ok")
    state.update(failed, threshold=2, now=0)
    assert web == email == []
    for now in (60, 119, 120, 180):
        state.update(failed, threshold=2, now=now)
    assert web == ["AI Hot Radar alert: sources stalled: sample"]
    assert email == web * 2
    for now in (240, 241, 300, 360):
        state.update(healthy, threshold=2, now=now)
    assert web == ["AI Hot Radar alert: sources stalled: sample", "AI Hot Radar recovered: sources"]
    assert email == [web[0], web[0], web[1], web[1]]


def test_delivery_cooldown_is_bounded_and_cancelled_on_recovery(monkeypatch, caplog) -> None:
    m = load_monitor()
    attempts = []

    def fail(msg):
        attempts.append(msg)
        raise ValueError("private-channel-secret")

    monkeypatch.setattr(m, "channels", lambda: {"test": fail})
    state = m.MonitorState()
    failed = m.Check("backup", False, "checksum_failed")
    for now in (0, 50, 60, 120, 180, 240, 1079):
        state.update(failed, threshold=1, now=now)
    assert len(attempts) == 3
    state.update(failed, threshold=1, now=1080)
    assert len(attempts) == 4
    state.update(m.Check("backup", True, "age_10s"), threshold=1, now=1090)
    assert len(attempts) == 4
    state.update(failed, threshold=1, now=1100)
    assert attempts == ["AI Hot Radar alert: backup checksum_failed"] * 5
    assert "private-channel-secret" not in caplog.text


def test_recovery_retry_cancelled_if_incident_returns(monkeypatch) -> None:
    m = load_monitor()
    events = []

    def send(msg):
        events.append(msg)
        return len(events) != 2

    monkeypatch.setattr(m, "channels", lambda: {"test": send})
    state = m.MonitorState()
    for now, ok in enumerate((False, False, True, False, False, True)):
        state.update(m.Check("web", ok, "test"), threshold=2, now=now * 60)
    assert events == [
        "AI Hot Radar alert: web test",
        "AI Hot Radar recovered: web",
        "AI Hot Radar recovered: web",
    ]


def test_monitor_email_alert_uses_starttls_and_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = load_monitor()
    calls: list[object] = []

    class FakeSmtp:
        def __init__(self, host: str, port: int, timeout: int) -> None:
            calls.append(("connect", host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def ehlo(self) -> None:
            calls.append("ehlo")

        def starttls(self, *, context: object) -> None:
            calls.append(("starttls", context is not None))

        def login(self, username: str, password: str) -> None:
            calls.append(("login", username, password))

        def send_message(self, message: EmailMessage) -> None:
            calls.append(("send", message["To"], message.get_content().strip()))

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    monkeypatch.setenv("ALERT_EMAIL_TO", "operator@example.com")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "mailer")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setenv("EMAIL_FROM", "reports@example.com")
    monkeypatch.setenv("SMTP_AUTH", "true")
    monkeypatch.setenv("SMTP_STARTTLS", "true")

    assert monitor.notify_email("AI Hot Radar recovered: web") is True
    assert calls[0] == ("connect", "smtp.example.com", 587, 10)
    assert ("login", "mailer", "secret") in calls
    assert ("send", "operator@example.com", "AI Hot Radar recovered: web") in calls
