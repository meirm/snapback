"""Tests for link_dest (rsync --link-dest) snapshots."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_configtest
from snapback.config import Config
from snapback.snapshot import SnapshotManager


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "keep.txt").write_text("keep")
    (source / "change.txt").write_text("v1")
    (source / "gone.txt").write_text("gone")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "link_dest 1\n"
        f"{extra}"
    )
    return config_path, source


def test_link_dest_reuses_inodes_for_unchanged_files(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup()
    base = tmp_path / "snapshots"
    keep_ino = (base / "hour-0" / "source" / "keep.txt").stat().st_ino
    change_ino = (base / "hour-0" / "source" / "change.txt").stat().st_ino

    (source / "change.txt").write_text("v2-longer-content")
    (source / "gone.txt").unlink()
    manager.hourly_backup()

    assert manager.failures == []
    # unchanged file shares the inode with hour-1
    assert (base / "hour-0" / "source" / "keep.txt").stat().st_ino == keep_ino
    # changed file gets a new inode; old content stays in hour-1
    assert (base / "hour-0" / "source" / "change.txt").stat().st_ino != change_ino
    assert (
        base / "hour-0" / "source" / "change.txt"
    ).read_text() == "v2-longer-content"
    assert (base / "hour-1" / "source" / "change.txt").read_text() == "v1"
    # deleted file removed from new slot, preserved in the old one
    assert not (base / "hour-0" / "source" / "gone.txt").exists()
    assert (base / "hour-1" / "source" / "gone.txt").exists()


def test_link_dest_first_run_without_previous_slot(tmp_path, real_rsync):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup()

    assert manager.failures == []
    snap = tmp_path / "snapshots" / "hour-0" / "source" / "keep.txt"
    assert snap.read_text() == "keep"


def test_link_dest_command_contains_link_dest(tmp_path):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    prev = tmp_path / "snapshots" / "hour-1"
    prev.mkdir(parents=True)

    cmd = manager.build_rsync_command(
        str(source), tmp_path / "target", link_dest=prev
    )
    assert f"--link-dest={prev}" in cmd


def test_link_dest_dry_run_changes_nothing(tmp_path, real_rsync, capsys):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup(dry_run=True)

    assert not (tmp_path / "snapshots" / "hour-0").exists()
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "link-dest" in out


def test_link_dest_with_lazy_deletes(tmp_path, real_rsync):
    config_path, _ = _project(
        tmp_path, "use_lazy_deletes 1\nretain hour 3\nretain day 2\n"
    )
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "hour-2" / "marker").write_text("oldest")

    manager = BackupManager(config)
    manager.hourly_backup()

    assert manager.failures == []
    assert not list(base.glob("_delete.*"))
    assert not (base / "hour-2" / "marker").exists()
    assert (base / "hour-0" / "source" / "keep.txt").exists()


def test_link_dest_with_sync_first(tmp_path, real_rsync):
    config_path, source = _project(tmp_path, "sync_first 1\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    manager.hourly_backup()  # hour-0 from .sync
    base = tmp_path / "snapshots"
    keep_ino = (base / "hour-0" / "source" / "keep.txt").stat().st_ino
    assert not (base / ".sync").exists()

    (source / "change.txt").write_text("v2-longer-content")
    manager.sync()

    assert manager.failures == []
    assert (base / ".sync" / "source" / "keep.txt").exists()
    # unchanged file hard-linked from hour-0 via --link-dest
    assert (base / ".sync" / "source" / "keep.txt").stat().st_ino == keep_ino
    assert not (base / ".sync.new").exists()
    assert not (base / ".sync.old").exists()


def test_link_dest_sync_failure_keeps_previous_staging(tmp_path, real_rsync):
    config_path, source = _project(tmp_path, "sync_first 1\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    base = tmp_path / "snapshots"
    assert (base / ".sync" / "source" / "keep.txt").read_text() == "keep"

    config.cmd_rsync = "/nonexistent/rsync-binary"
    (source / "change.txt").write_text("v2-longer-content")
    manager.sync()

    assert manager.failures
    assert (base / ".sync" / "source" / "keep.txt").read_text() == "keep"
    assert not (base / ".sync.new").exists()


def test_link_dest_internal_dirs_not_listed(tmp_path, real_rsync):
    config_path, _ = _project(tmp_path, "sync_first 1\n")
    config = Config.load(str(config_path))
    base = tmp_path / "snapshots"
    base.mkdir(parents=True, exist_ok=True)
    (base / ".sync.new").mkdir()
    (base / ".sync.old").mkdir()

    snapshots = SnapshotManager(config).list_snapshots()
    assert ".sync.new" not in snapshots
    assert ".sync.old" not in snapshots


def test_configtest_warns_when_link_dest_and_cmd_cp(tmp_path, capsys):
    config_path, _ = _project(tmp_path, "cmd_cp /bin/cp\n")
    args = MagicMock()
    args.config = str(config_path)
    assert cmd_configtest(args) == 0
    assert "cmd_cp is ignored" in capsys.readouterr().err


def test_link_dest_is_the_default(tmp_path):
    """New configurations default to link_dest (safe metadata handling)."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("x")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n"
    )
    config = Config.load(str(config_path))
    assert config.link_dest is True

    # explicit opt-out
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\nlink_dest 0\n"
    )
    assert Config.load(str(config_path)).link_dest is False


def test_configtest_warns_when_link_dest_disabled(tmp_path, capsys):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\nlink_dest 0\n"
    )
    args = MagicMock()
    args.config = str(config_path)
    assert cmd_configtest(args) == 0
    err = capsys.readouterr().err
    assert "metadata-only changes" in err
    assert "older snapshots" in err
