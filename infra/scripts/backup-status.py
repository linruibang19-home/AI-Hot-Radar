"""Publish a small observation of the latest backup without running pg_dump."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

BACKUP_NAME = re.compile(r"ai_hot_radar-(\d{8}T\d{6}Z)\.dump")
CHUNK_BYTES = 1024 * 1024
MANIFEST_LIMIT = 1024
VERIFY_SECONDS = 240


def file_signature(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def regular_file(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info if stat.S_ISREG(info.st_mode) else None


@dataclass(frozen=True)
class Backup:
    path: Path
    created_at: datetime
    archive_signature: tuple[int, int, int, int, int]
    manifest_signature: tuple[int, int, int, int, int] | None

    @property
    def manifest(self) -> Path:
        return self.path.with_suffix(".dump.sha256")


def latest_backup(directory: Path) -> Backup | None:
    for path in sorted(directory.iterdir(), reverse=True):
        match = BACKUP_NAME.fullmatch(path.name)
        if not match:
            continue
        try:
            created_at = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        archive = regular_file(path)
        if archive is None:
            continue
        manifest = regular_file(path.with_suffix(".dump.sha256"))
        return Backup(
            path,
            created_at,
            file_signature(archive),
            file_signature(manifest) if manifest else None,
        )
    return None


def open_regular(path: Path) -> BinaryIO:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    return os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb")


def verify(backup: Backup) -> str:
    manifest_signature = backup.manifest_signature
    if manifest_signature is None:
        return "UNVERIFIED"
    try:
        with open_regular(backup.manifest) as stream:
            # Windows can report a different ctime through an open handle.
            # The comparison after verification checks the full path signatures.
            if file_signature(os.fstat(stream.fileno()))[:-1] != manifest_signature[:-1]:
                return "UNVERIFIED"
            manifest = stream.read(MANIFEST_LIMIT + 1)
        if not manifest:
            return "UNVERIFIED"
        # Read the expected digest from coreutils format. Never follow the path
        # written in the manifest, even when it uses the producer's absolute path.
        match = re.fullmatch(rb"([0-9a-fA-F]{64}) [ *]([^\r\n]+)\r?\n?", manifest)
        if (
            len(manifest) > MANIFEST_LIMIT
            or not match
            or match[2].rsplit(b"/", 1)[-1] != backup.path.name.encode("ascii")
            or backup.archive_signature[2] == 0
        ):
            return "FAILED"

        digest = hashlib.sha256()
        deadline = time.monotonic() + VERIFY_SECONDS
        with open_regular(backup.path) as stream:
            if file_signature(os.fstat(stream.fileno()))[:-1] != backup.archive_signature[:-1]:
                return "UNVERIFIED"
            while chunk := stream.read(CHUNK_BYTES):
                if time.monotonic() >= deadline:
                    return "UNVERIFIED"
                digest.update(chunk)
        return "PASSED" if digest.hexdigest().encode("ascii") == match[1].lower() else "FAILED"
    except OSError:
        return "UNVERIFIED"


class Observer:
    def __init__(self, directory: Path, result: Path) -> None:
        self.directory = directory
        self.result = result
        self.checked: tuple[Backup, str] | None = None

    def publish(self, backup: Backup | None, status: str) -> None:
        payload = {
            "backupAt": backup.created_at.isoformat() if backup else None,
            "checksumStatus": status,
            "observedAt": datetime.now(UTC).isoformat(),
        }
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.result.parent, delete=False
        ) as file:
            temporary = Path(file.name)
        try:
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            temporary.chmod(0o644)
            temporary.replace(self.result)
        finally:
            temporary.unlink(missing_ok=True)

    def refresh(self) -> None:
        backup = latest_backup(self.directory)
        if backup is None or backup.manifest_signature is None:
            self.checked = None
            self.publish(backup, "UNVERIFIED")
            return
        if self.checked is not None and self.checked[0] == backup:
            self.publish(backup, self.checked[1])
            return

        self.checked = None
        self.publish(backup, "UNVERIFIED")
        status = verify(backup)
        current = latest_backup(self.directory)
        if current != backup:
            self.publish(current, "UNVERIFIED")
            return
        if status != "UNVERIFIED":
            self.checked = (backup, status)
        self.publish(backup, status)


def main() -> None:
    observer = Observer(Path("/backups"), Path("/run/ahr-backup-status/status.json"))
    while True:
        try:
            observer.refresh()
        except OSError:
            print("backup status observation unavailable", file=sys.stderr, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    main()
