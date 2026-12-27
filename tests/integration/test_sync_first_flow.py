"""Integration: sync_first ordering and lazy-delete ordering with real rsync."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_hourly, cmd_sync
from snapback.config import Config
from snapback.snapshot import SnapshotManager

pytestmark = pytest.mark.integration


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("v1")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        f"{extra}"
    )
    return config_path, source


def test_sync_then_rotate_with_failure_injection(tmp_path, real_rsync, capsys):
    false_bin = Path("/nonexistent/rsync-binary")
    config_path, source = _project(
        tmp_path,
        f"cmd_rsync {false_bin}\nsync_first 1\nretain hour 3\nretain day 2\n",
    )
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"

    # hourly before any sync refuses
    manager = BackupManager(config)
    manager.hourly_backup()
    assert manager.failures
    assert not (base / "hour-0" / "source").exists()

    # Make rsync work, sync, and rotate
    config.cmd_rsync = real_rsync
    manager = BackupManager(config)
    manager.sync()
    assert manager.failures == []
    manager.hourly_backup()
    assert manager.failures == []
    assert (base / "hour-0" / "source" / "file.txt").read_text() == "v1"
    assert not (base / ".sync").exists()

    # Break rsync: the staged sync fails and is discarded; there is no .sync
    # left behind (and no .sync.new), and hour-0 is untouched.
    (source / "file.txt").write_text("v2-not-synced")
    config.cmd_rsync = str(false_bin)
    manager = BackupManager(config)
    manager.sync()
    assert manager.failures
    assert not (base / ".sync").exists()
    assert not (base / ".sync.new").exists()

    # hourly refuses to rotate without a successful sync
    manager = BackupManager(config)
    manager.hourly_backup()
    assert manager.failures
    assert (base / "hour-0" / "source" / "file.txt").read_text() == "v1"
    assert not (base / "hour-1" / "source" / "file.txt").exists()

    # Fix rsync: sync picks up v2 and rotates
    config.cmd_rsync = real_rsync
    manager = BackupManager(config)
    manager.sync()
    assert manager.failures == []
    manager.hourly_backup()
    assert manager.failures == []
    assert (base / "hour-0" / "source" / "file.txt").read_text() == "v2-not-synced"
    assert (base / "hour-1" / "source" / "file.txt").read_text() == "v1"


def test_lazy_delete_ordering_success_and_failure(tmp_path, real_rsync):
    false_bin = "/nonexistent/rsync-binary"
    config_path, _ = _project(
        tmp_path,
        "use_lazy_deletes 1\nretain hour 3\nretain day 2\n",
    )
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"

    # Successful run retires the oldest slot and cleans up the deferred delete
    (base / "hour-2" / "marker.txt").write_text("oldest-1")
    manager = BackupManager(config)
    manager.hourly_backup()
    assert manager.failures == []
    assert not (base / "hour-2" / "marker.txt").exists()
    assert not list(base.glob("_delete.*"))

    # Failed run preserves the deferred delete with the oldest data
    (base / "hour-2" / "marker.txt").write_text("oldest-2")
    config.cmd_rsync = false_bin
    manager = BackupManager(config)
    manager.hourly_backup()
    assert manager.failures
    deferred = list(base.glob("_delete.*"))
    assert len(deferred) == 1
    assert (deferred[0] / "marker.txt").read_text() == "oldest-2"

    # Next successful run sweeps the stale deferred delete
    config.cmd_rsync = real_rsync
    manager = BackupManager(config)
    manager.hourly_backup()
    assert manager.failures == []
    assert not list(base.glob("_delete.*"))


def test_cli_sync_and_hourly_ordering(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, source = _project(tmp_path, "sync_first 1\n")
    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    args.dest = None

    assert cmd_sync(args) == 0
    assert cmd_hourly(args) == 0
    base = tmp_path / "snapshots"
    assert (base / "hour-0" / "source" / "file.txt").read_text() == "v1"

    (source / "file.txt").write_text("v2-longer")
    assert cmd_sync(args) == 0
    assert cmd_hourly(args) == 0
    assert (base / "hour-0" / "source" / "file.txt").read_text() == "v2-longer"
    assert (base / "hour-1" / "source" / "file.txt").read_text() == "v1"
