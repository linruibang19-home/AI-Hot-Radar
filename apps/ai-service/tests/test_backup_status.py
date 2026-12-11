"""Replay the read-only production verifier against real file checksums."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "infra" / "scripts" / "backup-status.py"


@pytest.fixture
def observer_module():
    spec = importlib.util.spec_from_file_location("backup_status_observer", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_backup(
    directory: Path, stamp: str, payload: bytes, *, with_manifest: bool = True
) -> Path:
    archive = directory / f"ai_hot_radar-{stamp}.dump"
    archive.write_bytes(payload)
    if with_manifest:
        digest = hashlib.sha256(payload).hexdigest()
        archive.with_suffix(".dump.sha256").write_text(
            f"{digest}  /backups/{archive.name}\n", encoding="ascii"
        )
    return archive


def test_latest_completed_backup_and_actual_checksums(
    tmp_path: Path, observer_module, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    result = tmp_path / "status.json"
    observer = observer_module.Observer(backups, result)

    (backups / "ai_hot_radar-20261213T000000Z.dump.partial").write_bytes(b"unfinished")
    observer.refresh()
    state = json.loads(result.read_text())
    assert state["backupAt"] is None
    assert state["checksumStatus"] == "UNVERIFIED"

    write_backup(backups, "20261210T010000Z", b"previous archive")
    archive = write_backup(backups, "20261211T010000Z", b"new archive", with_manifest=False)
    observer.refresh()
    state = json.loads(result.read_text())
    assert state["backupAt"] == "2026-12-11T01:00:00+00:00"
    assert state["checksumStatus"] == "UNVERIFIED"

    path = write_backup(backups, "20261211T010000Z", b"new archive")
    observer.refresh()
    state = json.loads(result.read_text())
    assert set(state) == {"backupAt", "checksumStatus", "observedAt"}
    assert state["checksumStatus"] == "PASSED"
    assert not (backups / "status.json").exists()
    assert str(path) not in result.read_text()

    original = observer_module.verify

    def unexpected_verification(_backup):
        pytest.fail("the same stable archive should not be hashed again")

    monkeypatch.setattr(observer_module, "verify", unexpected_verification)
    observer.refresh()
    assert json.loads(result.read_text())["checksumStatus"] == "PASSED"

    monkeypatch.setattr(observer_module, "verify", original)
    archive.write_bytes(b"damaged archive")
    observer.refresh()
    assert json.loads(result.read_text())["checksumStatus"] == "FAILED"


def test_never_marks_a_newer_archive_verified_from_an_old_hash(
    tmp_path: Path, observer_module, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    write_backup(backups, "20261210T010000Z", b"first")
    result = tmp_path / "status.json"
    observer = observer_module.Observer(backups, result)

    def verify_during_rotation(_backup):
        assert json.loads(result.read_text())["checksumStatus"] == "UNVERIFIED"
        write_backup(backups, "20261211T010000Z", b"second")
        return "PASSED"

    monkeypatch.setattr(observer_module, "verify", verify_during_rotation)
    observer.refresh()
    state = json.loads(result.read_text())
    assert state["backupAt"] == "2026-12-11T01:00:00+00:00"
    assert state["checksumStatus"] == "UNVERIFIED"


def test_a_malformed_manifest_never_supplies_a_path_to_open(
    tmp_path: Path, observer_module
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    archive = write_backup(backups, "20261211T010000Z", b"backup")
    archive.with_suffix(".dump.sha256").write_text(
        f"{'a' * 64}  /private/other\n", encoding="ascii"
    )
    result = tmp_path / "status.json"
    observer_module.Observer(backups, result).refresh()
    assert json.loads(result.read_text())["checksumStatus"] == "FAILED"
    assert "/private/other" not in result.read_text()


def test_production_mounts_raw_backups_only_in_the_verifier_and_existing_backup_tools() -> None:
    compose = yaml.safe_load(
        (REPO / "infra" / "compose" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    )
    services = compose["services"]
    verifier = services["backup-status"]
    assert verifier["network_mode"] == "none"
    assert verifier["read_only"] is True
    assert verifier["cap_drop"] == ["ALL"]
    assert verifier["mem_limit"] == "32m"
    assert "./backups:/backups:ro" in verifier["volumes"]
    assert "backup_status:/run/ahr-backup-status:ro" in services["core-api"]["volumes"]
    for name in ("core-api", "web"):
        assert all("/backups" not in mount for mount in services[name].get("volumes", []))


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI verifies the verifier memory budget")
def test_streams_an_archive_larger_than_the_verifier_memory_budget(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    write_backup(backups, "20261211T010000Z", b"x" * (40 * 1024 * 1024))
    result = tmp_path / "status.json"
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import resource
import runpy
import sys
from pathlib import Path

budget = 32 * 1024 * 1024
resource.setrlimit(resource.RLIMIT_AS, (budget, budget))
observer = runpy.run_path(sys.argv[1])["Observer"]
observer(Path(sys.argv[2]), Path(sys.argv[3])).refresh()
""",
            str(SCRIPT),
            str(backups),
            str(result),
        ],
        check=True,
        timeout=20,
    )
    assert json.loads(result.read_text())["checksumStatus"] == "PASSED"
