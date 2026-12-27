"""Integration: link_dest with one existing snapshot and real rsync."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_hourly
from snapback.config import Config
from snapback.snapshot import SnapshotManager

pytestmark = pytest.mark.integration


def _config(tmp_path: Path, extra: str = "") -> Path:
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("same")
    (source / "sub").mkdir(exist_ok=True)
    (source / "sub" / "nested.txt").write_text("nested")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        "link_dest 1\n"
        "retain hour 3\nretain day 2\n"
        f"{extra}"
    )
    return config_path


def test_link_dest_with_only_one_existing_snapshot(tmp_path, real_rsync):
    """Port of rsnapshot t/link-dest_-t_when_only_one_snapshot.

    When only hour-0 exists (no hour-1 yet), the next run must rotate hour-0 to
    hour-1 and use it as --link-dest for hour-0 without failing.
    """
    config_path = _config(tmp_path)
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    manager = BackupManager(config)

    manager.hourly_backup()
    base = tmp_path / "snapshots"
    inode_first = (base / "hour-0" / "source" / "file.txt").stat().st_ino

    manager.hourly_backup()

    assert manager.failures == []
    assert (base / "hour-1" / "source" / "file.txt").exists()
    assert (base / "hour-0" / "source" / "file.txt").stat().st_ino == inode_first
    assert (
        base / "hour-0" / "source" / "sub" / "nested.txt"
    ).stat().st_ino == (base / "hour-1" / "source" / "sub" / "nested.txt").stat().st_ino


def test_link_dest_cli_multiple_runs(tmp_path, real_rsync, capsys):
    config_path = _config(tmp_path)
    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False

    assert cmd_hourly(args) == 0
    assert cmd_hourly(args) == 0
    base = tmp_path / "snapshots"
    assert (base / "hour-0" / "source" / "file.txt").read_text() == "same"
    assert (base / "hour-1" / "source" / "file.txt").read_text() == "same"
