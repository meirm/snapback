"""Tests for hook commands (cmd_preexec/cmd_postexec) and backup_exec/backup_script."""

import os
import stat
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_hourly
from snapback.config import Config, ConfigError
from snapback.snapshot import SnapshotManager


def _project(tmp_path: Path, extra: str = "", local: bool = False):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("hello")
    config_path = tmp_path / ("snapback.conf")
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n{extra}"
    )
    return config_path, source


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_preexec_and_postexec_run_in_order(tmp_path, capsys):
    order_file = tmp_path / "order.txt"
    pre = _script(tmp_path / "pre.sh", f'echo pre >> "{order_file}"\n')
    post = _script(tmp_path / "post.sh", f'echo post >> "{order_file}"\n')
    config_path, _ = _project(
        tmp_path,
        f"cmd_preexec {pre}\ncmd_postexec {post}\n",
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup()

    assert manager.failures == []
    assert order_file.read_text().splitlines() == ["pre", "post"]
    assert (tmp_path / "snapshots" / "hour-0" / "source" / "file.txt").exists()


def test_preexec_failure_aborts_before_rotation(tmp_path, capsys):
    failing = _script(tmp_path / "pre.sh", "exit 7\n")
    config_path, _ = _project(tmp_path, f"cmd_preexec {failing}\n")
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)
    (base / "hour-1" / "marker.txt").write_text("old")
    (base / "hour-0" / "marker.txt").write_text("current")

    backup = BackupManager(config)
    with patch.object(backup, "run_rsync") as mock_rsync:
        backup.hourly_backup()

    assert backup.failures, "failed preexec must be recorded"
    mock_rsync.assert_not_called()
    # rotation did not happen: markers are exactly where they were
    assert (base / "hour-0" / "marker.txt").read_text() == "current"
    assert (base / "hour-1" / "marker.txt").read_text() == "old"
    assert not (base / "hour-2" / "marker.txt").exists()


def test_preexec_failure_exit_code(tmp_path):
    failing = _script(tmp_path / "pre.sh", "exit 7\n")
    config_path, _ = _project(tmp_path, f"cmd_preexec {failing}\n")
    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False

    assert cmd_hourly(args) == 1


def test_postexec_failure_is_warning_by_default(tmp_path, capsys):
    failing = _script(tmp_path / "post.sh", "exit 5\n")
    config_path, _ = _project(tmp_path, f"cmd_postexec {failing}\n")
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    backup.hourly_backup()

    assert backup.failures == []
    assert "cmd_postexec failed" in capsys.readouterr().out


def test_postexec_failure_stops_when_configured(tmp_path, capsys):
    failing = _script(tmp_path / "post.sh", "exit 5\n")
    config_path, _ = _project(
        tmp_path, f"cmd_postexec {failing}\nstop_on_postexec_error 1\n"
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    backup.hourly_backup()

    assert backup.failures
    assert "cmd_postexec" in backup.failures[0]


def test_backup_exec_runs_and_optional_failure_is_warning(tmp_path, capsys):
    marker = tmp_path / "exec-ran.txt"
    ok_cmd = _script(tmp_path / "ok.sh", f'echo ran > "{marker}"\n')
    fail_cmd = _script(tmp_path / "fail.sh", "exit 3\n")
    config_path, _ = _project(
        tmp_path,
        f"backup_exec {ok_cmd}\n"
        f"backup_exec {fail_cmd} optional\n",
    )
    # 'backup_exec' directive needs at least a backup point? no - DIRS provides it
    config = Config.load(str(config_path))
    backup = BackupManager(config)
    backup.hourly_backup()

    assert marker.read_text().strip() == "ran"
    assert backup.failures == []
    assert "backup_exec failed" in capsys.readouterr().out


def test_backup_exec_required_failure_aborts_and_fails(tmp_path, capsys):
    fail_cmd = _script(tmp_path / "fail.sh", "exit 3\n")
    after_marker = tmp_path / "after.txt"
    after_cmd = _script(tmp_path / "after.sh", f'echo ran > "{after_marker}"\n')
    config_path, _ = _project(
        tmp_path,
        f"backup_exec {fail_cmd} required\n"
        f"backup_exec {after_cmd}\n",
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    backup.hourly_backup()

    assert backup.failures
    assert not after_marker.exists(), "required failure must stop remaining points"


def test_backup_script_output_is_synced_to_destination(tmp_path, real_rsync):
    script = _script(tmp_path / "dump.sh", 'mkdir -p sub\necho "dump" > sub/data.txt\n')
    config_path, _ = _project(tmp_path, f"backup_script {script} db/\n")
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    backup.hourly_backup()

    assert backup.failures == []
    snap = tmp_path / "snapshots" / "hour-0"
    assert (snap / "db" / "sub" / "data.txt").read_text().strip() == "dump"
    assert not (tmp_path / "snapshots" / "tmp").exists()
    assert (snap / "source" / "file.txt").exists()


def test_backup_script_required_failure_keeps_previous_snapshot(tmp_path, real_rsync):
    good = _script(tmp_path / "good.sh", 'echo "good" > data.txt\n')
    bad = _script(tmp_path / "bad.sh", "exit 9\n")
    config_path, _ = _project(tmp_path, f"backup_script {good} db/\n")
    config = Config.load(str(config_path))
    backup = BackupManager(config)
    backup.hourly_backup()
    assert (
        tmp_path / "snapshots" / "hour-0" / "db" / "data.txt"
    ).read_text().strip() == "good"

    # swap in the failing script and require it to succeed
    config_path.write_text(
        f"DIRS='{tmp_path / 'source'}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup_script {bad} db/ required\n"
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)
    backup.hourly_backup()

    assert backup.failures
    # default link_dest mode: the previous snapshot (now hour-1) keeps the good
    # data, and the failed slot contains no partial dump
    assert (
        tmp_path / "snapshots" / "hour-1" / "db" / "data.txt"
    ).read_text().strip() == "good"
    assert not (tmp_path / "snapshots" / "hour-0" / "db" / "data.txt").exists()


def test_backup_script_failure_with_cp_al_mode_preserves_slot_content(tmp_path, real_rsync):
    """With link_dest 0 the hard-link copy keeps the old data in hour-0 too."""
    good = _script(tmp_path / "good.sh", 'echo "good" > data.txt\n')
    bad = _script(tmp_path / "bad.sh", "exit 9\n")
    config_path, _ = _project(
        tmp_path, f"link_dest 0\nsync_first 0\nbackup_script {good} db/\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()
    assert (
        tmp_path / "snapshots" / "hour-0" / "db" / "data.txt"
    ).read_text().strip() == "good"

    config_path.write_text(
        f"DIRS='{tmp_path / 'source'}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "link_dest 0\n"
        f"backup_script {bad} db/ required\n"
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)
    backup.hourly_backup()

    assert backup.failures
    assert (
        tmp_path / "snapshots" / "hour-0" / "db" / "data.txt"
    ).read_text().strip() == "good"


def test_backup_script_optional_failure_is_warning(tmp_path, real_rsync, capsys):
    bad = _script(tmp_path / "bad.sh", "exit 9\n")
    config_path, _ = _project(tmp_path, f"backup_script {bad} db/\n")
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    backup.hourly_backup()

    assert backup.failures == []
    assert "backup_script failed" in capsys.readouterr().out


def test_points_run_in_config_order(tmp_path):
    """backup_exec placed before a backup directive runs before its rsync."""
    order_file = tmp_path / "order.txt"
    hook = _script(tmp_path / "hook.sh", f'echo exec >> "{order_file}"\n')
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup_exec {hook}\n"
        f"backup {source} source/\n"
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    def fake_rsync(*args, **kwargs):
        with order_file.open("a") as handle:
            handle.write("rsync\n")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(backup, "run_rsync", side_effect=fake_rsync):
        backup.hourly_backup()

    assert order_file.read_text().splitlines() == ["exec", "rsync"]


def test_hooks_return_to_normal_sync_order_after_exec(tmp_path):
    """A backup point after an exec point still syncs."""
    order_file = tmp_path / "order.txt"
    hook = _script(tmp_path / "hook.sh", f'echo exec >> "{order_file}"\n')
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        f"backup_exec {hook}\n"
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    def fake_rsync(*args, **kwargs):
        with order_file.open("a") as handle:
            handle.write("rsync\n")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(backup, "run_rsync", side_effect=fake_rsync):
        backup.hourly_backup()

    assert order_file.read_text().splitlines() == ["rsync", "exec"]


def test_hooks_dry_run_does_not_execute(tmp_path, capsys):
    marker = tmp_path / "ran.txt"
    pre = _script(tmp_path / "pre.sh", f'echo ran > "{marker}"\n')
    post = _script(tmp_path / "post.sh", f'echo ran > "{marker}"\n')
    exec_sh = _script(tmp_path / "exec.sh", f'echo ran > "{marker}"\n')
    config_path, _ = _project(
        tmp_path,
        f"cmd_preexec {pre}\n"
        f"cmd_postexec {post}\n"
        f"backup_exec {exec_sh}\n"
        f"backup_script {exec_sh} db/\n",
    )
    config = Config.load(str(config_path))
    backup = BackupManager(config)

    backup.hourly_backup(dry_run=True)

    assert not marker.exists()
    out = capsys.readouterr().out
    assert "DRY RUN: Would run cmd_preexec" in out
    assert "DRY RUN: Would run backup_exec" in out
    assert "DRY RUN: Would run backup_script" in out
    assert "DRY RUN: Would run cmd_postexec" in out


def test_hooks_disabled_in_local_mode(tmp_path, monkeypatch, capsys):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "src").mkdir()
    (project / "src" / "app.txt").write_text("v1")
    hook = _script(project / "hook.sh", "true\n")
    (project / ".snapshotrc").write_text(
        "DIRS='.'\n"
        "TARGETBASE='./.snapshots'\n"
        f"cmd_preexec {hook}\n"
    )
    monkeypatch.chdir(project)

    with pytest.raises(ValueError, match="allow_local_hooks"):
        Config.load()

    # enabling the flag loads and runs the hook
    (project / ".snapshotrc").write_text(
        "DIRS='.'\n"
        "TARGETBASE='./.snapshots'\n"
        f"cmd_preexec {hook}\n"
        "allow_local_hooks 1\n"
    )
    config = Config.load()
    assert config.allow_local_hooks is True
    backup = BackupManager(config)
    backup.hourly_backup()
    assert backup.failures == []
    assert (project / ".snapshots" / "hour-0" / "src" / "app.txt").exists()


def test_backup_script_destination_collision_rejected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    script = _script(tmp_path / "s.sh", "true\n")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} db/\n"
        f"backup_script {script} db/\n"
    )
    with pytest.raises(ValueError, match="Destination collision"):
        Config.load(str(config_path))


def test_exec_and_script_points_do_not_break_list_tags(tmp_path, real_rsync):
    script = _script(tmp_path / "dump.sh", "echo hi > f.txt\n")
    config_path, _ = _project(tmp_path, f"backup_script {script} db/\n")
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    from snapback.recovery import RecoveryManager

    tags = RecoveryManager(config).list_tagged_snapshots()
    assert tags == [], "tmp/internal dirs must not be listed as tags"
