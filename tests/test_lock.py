"""Tests for lockfile acquisition, stale detection and CLI integration."""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from snapback.cli import cmd_hourly
from snapback.config import Config
from snapback.lock import LockError, LockFile


def test_acquire_writes_pid_and_release_removes(tmp_path):
    lock_path = tmp_path / "snapback.lock"
    lock = LockFile(lock_path)
    lock.acquire()

    assert lock_path.exists()
    assert lock_path.read_text().splitlines()[0] == str(os.getpid())

    lock.release()
    assert not lock_path.exists()


def test_disabled_lock_is_a_noop(tmp_path):
    lock = LockFile(None)
    lock.acquire()
    lock.release()


def test_live_lock_is_refused(tmp_path):
    lock_path = tmp_path / "snapback.lock"
    # Our own PID is alive
    lock_path.write_text(f"{os.getpid()}\n0\n")

    lock = LockFile(lock_path)
    with pytest.raises(LockError, match="already running"):
        lock.acquire()
    # the existing lockfile is left untouched
    assert lock_path.exists()


def test_stale_lock_is_taken_over(tmp_path, capsys):
    lock_path = tmp_path / "snapback.lock"
    # A PID that cannot exist (macOS/Linux max pid is below this)
    lock_path.write_text("9999999\n0\n")

    lock = LockFile(lock_path)
    lock.acquire()

    assert lock_path.read_text().splitlines()[0] == str(os.getpid())
    captured = capsys.readouterr()
    assert "stale lockfile" in captured.out.lower()
    lock.release()


def test_stop_on_stale_lockfile_refuses(tmp_path):
    lock_path = tmp_path / "snapback.lock"
    lock_path.write_text("9999999\n0\n")

    lock = LockFile(lock_path, stop_on_stale_lockfile=True)
    with pytest.raises(LockError, match="stale"):
        lock.acquire()
    assert lock_path.exists()


def test_corrupt_lockfile_is_treated_as_stale(tmp_path):
    lock_path = tmp_path / "snapback.lock"
    lock_path.write_text("not-a-pid\n")

    lock = LockFile(lock_path)
    lock.acquire()
    assert lock_path.read_text().splitlines()[0] == str(os.getpid())
    lock.release()


def test_context_manager_releases_on_exception(tmp_path):
    lock_path = tmp_path / "snapback.lock"
    with pytest.raises(RuntimeError):
        with LockFile(lock_path):
            assert lock_path.exists()
            raise RuntimeError("boom")
    assert not lock_path.exists()


def _config(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("data")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n"
    )
    return config_path


def test_cli_refuses_to_run_with_live_lock(tmp_path, capsys):
    config_path = _config(tmp_path)
    config = Config.load(str(config_path))
    lock_path = Path(config.lockfile)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(f"{os.getpid()}\n0\n")

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False

    with patch("snapback.backup.BackupManager.hourly_backup") as mock_backup:
        result = cmd_hourly(args)

    assert result == 1
    mock_backup.assert_not_called()
    assert "already running" in capsys.readouterr().err


def test_cli_removes_stale_lock_and_runs(tmp_path):
    config_path = _config(tmp_path)
    config = Config.load(str(config_path))
    lock_path = Path(config.lockfile)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text("9999999\n0\n")

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False

    with patch("snapback.backup.BackupManager.hourly_backup") as mock_backup:
        result = cmd_hourly(args)

    assert result == 0
    mock_backup.assert_called_once_with(dry_run=False)
    # lock released after the command
    assert not lock_path.exists()


def test_lockfile_can_be_disabled(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\nlockfile none\n"
    )
    config = Config.load(str(config_path))
    assert config.lockfile is None
