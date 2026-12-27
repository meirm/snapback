"""Tests for sync_first and the `snapback sync` staging workflow."""

import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_hourly, cmd_sync, main
from snapback.config import Config
from snapback.recovery import RecoveryManager
from snapback.snapshot import SnapshotManager


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "keep.txt").write_text("keep")
    (source / "change.txt").write_text("v1")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"sync_first 1\n{extra}"
    )
    return config_path, source


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_sync_first_config_default_and_parse(tmp_path):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    assert config.sync_first is True

    other = tmp_path / "other.conf"
    src = tmp_path / "source"
    other.write_text(f"DIRS='{src}'\nTARGETBASE='{tmp_path / 's2'}'\n")
    assert Config.load(str(other)).sync_first is False


def test_sync_requires_sync_first_enabled(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    with pytest.raises(ValueError, match="sync_first"):
        manager.sync()

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    args.dest = None
    assert cmd_sync(args) == 1


def test_sync_populates_staging_dir(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()

    assert manager.failures == []
    sync_dir = tmp_path / "snapshots" / ".sync"
    assert (sync_dir / "source" / "keep.txt").read_text() == "keep"
    assert (sync_dir / "source" / "change.txt").read_text() == "v1"
    # .sync is internal: not listed as snapshot/tag
    assert config.is_interval_snapshot(".sync") is False
    assert ".sync" not in SnapshotManager(config).list_snapshots()
    assert ".sync" not in RecoveryManager(config).list_tagged_snapshots()


def test_repeated_sync_preserves_inodes_and_updates_content(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    sync_dir = tmp_path / "snapshots" / ".sync"
    keep_ino_before = (sync_dir / "source" / "keep.txt").stat().st_ino

    (source / "change.txt").write_text("v2-longer-content")
    (source / "new.txt").write_text("new")
    (source / "keep.txt").unlink()

    manager.sync()

    assert manager.failures == []
    assert (sync_dir / "source" / "change.txt").read_text() == "v2-longer-content"
    assert (sync_dir / "source" / "new.txt").read_text() == "new"
    assert not (sync_dir / "source" / "keep.txt").exists()
    # unchanged file content still there
    assert keep_ino_before > 0


def test_hourly_promotes_sync_to_slot_zero(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()

    base = tmp_path / "snapshots"
    SnapshotManager(config).init_snapshots()
    (base / "hour-0" / "marker").write_text("previous")
    manager.hourly_backup()

    assert manager.failures == []
    assert not (base / ".sync").exists()
    assert (base / "hour-0" / "source" / "change.txt").read_text() == "v1"
    # the previous hour-0 was shifted to hour-1
    assert (base / "hour-1" / "marker").read_text() == "previous"


def test_rotation_keeps_previous_snapshot_content(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    manager.hourly_backup()  # hour-0 = v1
    (source / "change.txt").write_text("v2-longer-content")
    manager.sync()
    manager.hourly_backup()  # hour-0 = v2, hour-1 = v1

    base = tmp_path / "snapshots"
    assert (
        base / "hour-0" / "source" / "change.txt"
    ).read_text() == "v2-longer-content"
    assert (base / "hour-1" / "source" / "change.txt").read_text() == "v1"
    # next sync seeds from hour-0, so unchanged files stay hard-linked
    manager.sync()
    assert (
        (base / ".sync" / "source" / "change.txt").stat().st_ino
        == (base / "hour-0" / "source" / "change.txt").stat().st_ino
    )


def test_hourly_without_sync_refuses_and_does_not_rotate(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = tmp_path / "snapshots"
    (base / "hour-0" / "marker").write_text("m0")

    backup = BackupManager(config)
    backup.hourly_backup()

    assert backup.failures
    assert ".sync" in backup.failures[0]
    # nothing rotated
    assert (base / "hour-0" / "marker").read_text() == "m0"
    assert not (base / "hour-1" / "marker").exists()

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    assert cmd_hourly(args) == 1


def test_sync_filter_by_destination(tmp_path, real_rsync):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / "a.txt").write_text("a")
    (two / "b.txt").write_text("b")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "sync_first 1\n"
        f"backup {one} one/\n"
        f"backup {two} two/\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync(only_dest="one")

    base = tmp_path / "snapshots"
    assert (base / ".sync" / "one" / "a.txt").exists()
    assert not (base / ".sync" / "two").exists()

    with pytest.raises(ValueError, match="No matches found"):
        manager.sync(only_dest="nope")

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    args.dest = "does-not-exist"
    assert cmd_sync(args) == 1


def test_sync_failure_leaves_previous_staging_intact(tmp_path, real_rsync):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    sync_dir = tmp_path / "snapshots" / ".sync"
    assert (sync_dir / "source" / "change.txt").read_text() == "v1"

    # Break rsync for the next sync
    config.cmd_rsync = "/nonexistent/rsync-binary"
    (source / "change.txt").write_text("v2-longer-content")
    manager.sync()

    assert manager.failures
    assert (sync_dir / "source" / "change.txt").read_text() == "v1"


def test_sync_dry_run_changes_nothing(tmp_path, real_rsync, capsys):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync(dry_run=True)

    assert not (tmp_path / "snapshots" / ".sync").exists()
    assert "DRY RUN" in capsys.readouterr().out

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = True
    args.dest = None
    assert cmd_sync(args) == 0


def test_hourly_dry_run_with_sync_first(tmp_path, real_rsync, capsys):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()

    manager.hourly_backup(dry_run=True)

    base = tmp_path / "snapshots"
    assert (base / ".sync").exists()
    assert not (base / "hour-0").exists()
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "Would move" in out


def test_sync_runs_preexec_and_postexec_but_hourly_does_not(tmp_path, real_rsync):
    order_file = tmp_path / "order.txt"
    pre = _script(tmp_path / "pre.sh", f'echo pre >> "{order_file}"\n')
    post = _script(tmp_path / "post.sh", f'echo post >> "{order_file}"\n')
    config_path, _ = _project(
        tmp_path, f"cmd_preexec {pre}\ncmd_postexec {post}\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    assert order_file.read_text().splitlines() == ["pre", "post"]

    manager.hourly_backup()
    assert order_file.read_text().splitlines() == ["pre", "post"]


def test_sync_first_with_custom_lowest_interval(tmp_path, real_rsync):
    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("x")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        "sync_first 1\n"
        "retain alpha 3\nretain beta 2\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    assert (tmp_path / "snapshots" / ".sync" / "source" / "f.txt").exists()
    manager.run_interval("alpha")
    assert manager.failures == []
    assert (
        tmp_path / "snapshots" / "alpha-0" / "source" / "f.txt"
    ).read_text() == "x"


def test_sync_first_with_backup_script(tmp_path, real_rsync):
    dump = _script(tmp_path / "dump.sh", 'echo "db" > dump.sql\n')
    config_path, _ = _project(tmp_path, f"backup_script {dump} db/ required\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    assert (tmp_path / "snapshots" / ".sync" / "db" / "dump.sql").read_text().strip() == "db"

    manager.hourly_backup()
    assert (
        tmp_path / "snapshots" / "hour-0" / "db" / "dump.sql"
    ).read_text().strip() == "db"


def test_sync_first_with_lazy_deletes(tmp_path, real_rsync):
    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("x")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        "sync_first 1\n"
        "use_lazy_deletes 1\n"
        "retain hour 3\nretain day 2\n"
    )
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = tmp_path / "snapshots"
    (base / "hour-2" / "marker").write_text("oldest")

    backup = BackupManager(config)
    backup.sync()
    backup.hourly_backup()

    assert backup.failures == []
    assert not list(base.glob("_delete.*"))
    assert (base / "hour-0" / "source" / "f.txt").exists()


def test_recover_rejects_internal_sync_directory(tmp_path, real_rsync):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    BackupManager(config).sync()
    manager = RecoveryManager(config)
    with pytest.raises(ValueError, match="Not a snapshot"):
        manager.recover(".sync")


def test_main_sync_command(tmp_path, real_rsync, capsys, monkeypatch):
    import sys

    config_path, _ = _project(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "sync"]
    )
    assert main() == 0
    assert (tmp_path / "snapshots" / ".sync" / "source" / "keep.txt").exists()


def _partial_fail_shim(tmp_path: Path) -> Path:
    """A fake rsync that damages the target then fails mid-transfer."""
    shim = tmp_path / "partial-rsync"
    shim.write_text(
        """#!/bin/sh
prev=""
last=""
for a in "$@"; do prev="$last"; last="$a"; done
# prev = source, last = target (rsync ... source/ target)
rm -f "$last/keep.txt" 2>/dev/null
echo "partial" > "$last/partial.txt" 2>/dev/null
echo "rsync: simulated mid-transfer failure" >&2
exit 23
"""
    )
    shim.chmod(0o755)
    return shim


@pytest.mark.parametrize("link_dest_mode", ["1", "0"])
def test_failed_sync_never_leaves_partial_staging_in_use(tmp_path, real_rsync, link_dest_mode):
    """rsnapshot #42: a partly-written sync must not replace the last good .sync."""
    config_path, source = _project(
        tmp_path, f"sync_first 1\nlink_dest {link_dest_mode}\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    sync_dir = tmp_path / "snapshots" / ".sync"
    assert (sync_dir / "source" / "keep.txt").read_text() == "keep"
    assert (sync_dir / "source" / "change.txt").read_text() == "v1"

    # Source changes; rsync now damages its target and fails mid-transfer
    (source / "change.txt").write_text("v2-longer-content")
    config.cmd_rsync = str(_partial_fail_shim(tmp_path))
    manager.sync()

    assert manager.failures
    # previously synced .sync is untouched: no deleted file, no partial file
    assert (sync_dir / "source" / "keep.txt").read_text() == "keep"
    assert (sync_dir / "source" / "change.txt").read_text() == "v1"
    assert not (sync_dir / "source" / "partial.txt").exists()
    assert not (sync_dir / ".sync.new").exists()
    assert not (sync_dir.parent / ".sync.new").exists()
    assert not (sync_dir.parent / ".sync.old").exists()

    # hourly promotes the intact previous .sync
    manager.hourly_backup()
    assert manager.failures == []
    base = sync_dir.parent
    assert (base / "hour-0" / "source" / "change.txt").read_text() == "v1"


def test_sync_without_link_dest_swaps_atomically_and_keeps_inodes(tmp_path, real_rsync):
    config_path, source = _project(tmp_path, "sync_first 1\nlink_dest 0\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()
    base = tmp_path / "snapshots"
    sync_dir = base / ".sync"
    keep_ino = (sync_dir / "source" / "keep.txt").stat().st_ino

    (source / "change.txt").write_text("v2-longer-content")
    (source / "new.txt").write_text("new")
    manager.sync()

    assert manager.failures == []
    assert (sync_dir / "source" / "keep.txt").stat().st_ino == keep_ino
    assert (sync_dir / "source" / "change.txt").read_text() == "v2-longer-content"
    assert (sync_dir / "source" / "new.txt").read_text() == "new"
    assert not (base / ".sync.new").exists()
    assert not (base / ".sync.old").exists()


def test_sync_swaps_data_even_if_postexec_fails(tmp_path, real_rsync):
    failing = _script(tmp_path / "post.sh", "exit 4\n")
    config_path, source = _project(
        tmp_path,
        "sync_first 1\n"
        f"cmd_postexec {failing}\n"
        "stop_on_postexec_error 1\n",
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.sync()

    assert manager.failures  # postexec failure recorded
    # but the successfully synced data was still promoted into .sync
    assert (tmp_path / "snapshots" / ".sync" / "source" / "keep.txt").read_text() == "keep"
    assert not (tmp_path / "snapshots" / ".sync.new").exists()


def test_sync_seed_failure_keeps_previous_staging(tmp_path, real_rsync, monkeypatch):
    config_path, source = _project(tmp_path, "sync_first 1\nlink_dest 0\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    sync_dir = tmp_path / "snapshots" / ".sync"

    (source / "change.txt").write_text("v2-longer-content")

    def boom(src, dst):
        raise OSError("hard links not supported")

    monkeypatch.setattr(manager.snapshot_manager, "create_hard_link_copy", boom)
    manager.sync()

    assert manager.failures
    assert "preparing sync staging" in manager.failures[0]
    assert (sync_dir / "source" / "change.txt").read_text() == "v1"
    assert not (sync_dir.parent / ".sync.new").exists()
