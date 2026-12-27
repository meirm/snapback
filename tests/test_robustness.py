"""Tests for error diagnostics, hard-link failure handling and filesystem probes."""

import errno
import os
import stat
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_configtest, cmd_hourly, main
from snapback.config import Config
from snapback.recovery import RecoveryManager
from snapback.snapshot import SnapshotManager
from snapback.utils import probe_filesystem


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("hello")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n{extra}"
    )
    return config_path, source


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# ----------------------------------------------------------------------
# rsync failure diagnostics
# ----------------------------------------------------------------------


def test_rsync_failure_includes_stderr_in_failures_and_log(tmp_path, capsys):
    diagnostic = "rsync: real diagnostic: permission denied on /secret"
    bad = _script(
        tmp_path / "badrsync",
        f'echo "{diagnostic}" >&2\nexit 23\n',
    )
    logfile = tmp_path / "snapback.log"
    config_path, _ = _project(
        tmp_path, f"cmd_rsync {bad}\nlogfile {logfile}\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    from snapback.log import configure_logging, reset_logging

    configure_logging(str(logfile))
    try:
        manager.hourly_backup()
    finally:
        reset_logging()

    assert manager.failures
    assert diagnostic in manager.failures[0]
    captured = capsys.readouterr()
    assert diagnostic in captured.err or diagnostic in captured.out
    assert diagnostic in logfile.read_text()


def test_rsync_failure_cli_reports_diagnostic(tmp_path, capsys):
    diagnostic = "rsync: some detailed failure"
    bad = _script(tmp_path / "badrsync", f'echo "{diagnostic}" >&2\nexit 12\n')
    config_path, _ = _project(tmp_path, f"cmd_rsync {bad}\n")
    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False

    assert cmd_hourly(args) == 1
    captured = capsys.readouterr()
    assert diagnostic in captured.err or diagnostic in captured.out


def test_backup_script_rsync_failure_includes_diagnostic(tmp_path, real_rsync):
    diagnostic = "rsync: dump rsync failed badly"
    bad = _script(tmp_path / "badrsync", f'echo "{diagnostic}" >&2\nexit 23\n')
    script = _script(tmp_path / "dump.sh", 'echo "x" > data.txt\n')
    config_path, _ = _project(
        tmp_path,
        f"cmd_rsync {bad}\nbackup_script {script} db/ required\n",
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup()

    assert manager.failures
    assert any(diagnostic in f for f in manager.failures)


def test_recover_failure_includes_rsync_diagnostic(tmp_path, real_rsync, capsys):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()
    assert (tmp_path / "snapshots" / "hour-0" / "source" / "file.txt").exists()

    diagnostic = "rsync: restore diagnostic message"
    bad = _script(tmp_path / "badrsync", f'echo "{diagnostic}" >&2\nexit 23\n')
    config.cmd_rsync = str(bad)

    with pytest.raises(RuntimeError) as excinfo:
        RecoveryManager(config).recover("hour-0")
    assert diagnostic in str(excinfo.value)


# ----------------------------------------------------------------------
# hard-link copy failure handling
# ----------------------------------------------------------------------


def test_hardlink_copy_failure_is_recorded_and_preserves_oldest(tmp_path, monkeypatch):
    config_path, source = _project(
        tmp_path,
        "link_dest 0\nuse_lazy_deletes 1\nretain hour 3\nretain day 2\n",
    )
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "hour-1" / "marker").write_text("previous")
    (base / "hour-2" / "marker").write_text("oldest")

    manager = BackupManager(config)

    def boom(src, dst):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(manager.snapshot_manager, "create_hard_link_copy", boom)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(manager, "run_rsync", MagicMock())
        manager.hourly_backup()
        manager.run_rsync.assert_not_called()

    assert manager.failures
    assert "Error creating snapshot" in manager.failures[0]
    # partial slot 0 is cleaned up
    assert not (base / "hour-0").exists()
    # deferred oldest snapshot is preserved (not deleted)
    deferred = list(base.glob("_delete.*"))
    assert len(deferred) == 1
    assert (deferred[0] / "marker").read_text() == "oldest"


def test_python_fallback_refuses_copy_when_hardlinks_unsupported(tmp_path, monkeypatch):
    config_path, source = _project(tmp_path, "link_dest 0\ncmd_cp none\n")
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    (source / "extra.txt").write_text("extra")

    real_link = os.link

    def fake_link(src, dst=None, *args, **kwargs):
        if dst is not None:
            raise OSError(errno.ENOTSUP, "Operation not supported")
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr("snapback.snapshot.os.link", fake_link)
    dst = tmp_path / "copy1"
    with pytest.raises(OSError) as excinfo:
        manager.create_hard_link_copy(source, dst)
    assert "must support hard links" in str(excinfo.value)
    assert "cmd_cp copy" in str(excinfo.value)


def test_python_fallback_copies_when_cmd_cp_copy(tmp_path, monkeypatch):
    config_path, source = _project(tmp_path, "link_dest 0\ncmd_cp copy\n")
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    assert manager._copy_fallback_allowed() is True

    def fake_link(src, dst=None, *args, **kwargs):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr("snapback.snapshot.os.link", fake_link)
    dst = tmp_path / "copy2"
    manager.create_hard_link_copy(source, dst)

    copied = dst / "file.txt"
    assert copied.read_text() == "hello"
    assert copied.stat().st_ino != (source / "file.txt").stat().st_ino


# ----------------------------------------------------------------------
# filesystem probe + configtest/init integration
# ----------------------------------------------------------------------


def test_probe_filesystem_on_tmp(tmp_path):
    probe = probe_filesystem(tmp_path / "does-not-exist-yet")
    assert probe["directory"] == str(tmp_path)
    assert probe["writable"] is True
    assert probe["hardlinks"] is True
    assert probe["case_sensitive"] in (True, False)
    assert probe["error"] is None


def test_probe_filesystem_unwritable(tmp_path, monkeypatch):
    monkeypatch.setattr("snapback.utils.os.access", lambda *a, **k: False)
    probe = probe_filesystem(tmp_path)
    assert probe["writable"] is False
    assert "not writable" in probe["error"]


def test_configtest_fails_without_hardlink_support(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr("snapback.utils._probe_hardlinks", lambda d: False)

    args = MagicMock()
    args.config = str(config_path)
    args.json = False
    assert cmd_configtest(args) == 1
    err = capsys.readouterr().err
    assert "does not support hard links" in err
    assert "cmd_cp copy" in err


def test_configtest_allows_no_hardlinks_with_cmd_cp_copy(
    tmp_path, capsys, monkeypatch
):
    config_path, _ = _project(tmp_path, "cmd_cp copy\n")
    monkeypatch.setattr("snapback.utils._probe_hardlinks", lambda d: False)

    args = MagicMock()
    args.config = str(config_path)
    args.json = False
    assert cmd_configtest(args) == 0
    err = capsys.readouterr().err
    assert "full copies" in err
    # 'copy' is not treated as a binary to look up on PATH
    assert "cp binary not found" not in err


def test_configtest_warns_on_case_insensitive_filesystem(
    tmp_path, capsys, monkeypatch
):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr("snapback.utils._probe_case_sensitive", lambda d: False)

    args = MagicMock()
    args.config = str(config_path)
    args.json = False
    assert cmd_configtest(args) == 0
    assert "case-insensitive" in capsys.readouterr().err


def test_configtest_json_includes_filesystem_and_errors(
    tmp_path, capsys, monkeypatch
):
    import json

    config_path, _ = _project(tmp_path)
    monkeypatch.setattr("snapback.utils._probe_hardlinks", lambda d: False)
    args = MagicMock()
    args.config = str(config_path)
    args.json = True
    assert cmd_configtest(args) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["filesystem"]["hardlinks"] is False
    assert any("hard links" in e for e in payload["errors"])


def test_init_refuses_filesystem_without_hardlinks(
    tmp_path, capsys, monkeypatch
):
    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "src" / "app.txt").write_text("x")
    monkeypatch.chdir(project)
    monkeypatch.setattr("snapback.utils._probe_hardlinks", lambda d: False)
    monkeypatch.setattr(
        sys, "argv", ["snapback", "init", "--local", "--snapshots-dir", ".snapshots"]
    )

    assert main() == 1
    assert "does not support hard links" in capsys.readouterr().err
    assert not (project / ".snapshots" / "hour-0").exists()
