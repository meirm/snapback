"""Tests for operational features: configtest, retries, filters, exit codes, logging."""

import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from snapback.backup import BackupManager
from snapback.cli import main
from snapback.config import Config
from snapback.recovery import RecoveryManager


def _project(tmp_path: Path, extra: str = "") -> tuple[Path, Path]:
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("hello")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n{extra}"
    )
    return config_path, source


# ----------------------------------------------------------------------
# configtest
# ----------------------------------------------------------------------


def test_configtest_valid(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr(sys, "argv", ["snapback", "--config", str(config_path), "configtest"])
    assert main() == 0
    out = capsys.readouterr().out
    assert "Configuration OK" in out
    assert "intervals" in out
    assert "sources" in out


def test_configtest_invalid(tmp_path, capsys, monkeypatch):
    config_path = tmp_path / "bad.conf"
    config_path.write_text("TARGETBASE='/tmp/x'\nDIRS='/tmp/does-not-matter'\nretain hour 0\n")
    monkeypatch.setattr(sys, "argv", ["snapback", "--config", str(config_path), "configtest"])
    assert main() == 1
    assert "Error" in capsys.readouterr().err


def test_configtest_missing_file(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(tmp_path / "nope.conf"), "configtest"]
    )
    assert main() == 1
    assert "Error" in capsys.readouterr().err


def test_configtest_reports_missing_rsync(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path, "cmd_rsync /nonexistent/rsync\n")
    monkeypatch.setattr(sys, "argv", ["snapback", "--config", str(config_path), "configtest"])
    assert main() == 1
    assert "rsync" in capsys.readouterr().err


# ----------------------------------------------------------------------
# retries
# ----------------------------------------------------------------------


def test_run_rsync_retries_until_success(tmp_path):
    config_path, _ = _project(tmp_path, "retries 3\nretry_wait 0\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    ok = MagicMock(returncode=0, stdout="", stderr="")
    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise subprocess.CalledProcessError(1, cmd)
        return ok

    with patch("snapback.utils.subprocess.run", side_effect=fake_run):
        result = manager.run_rsync(str(tmp_path / "source"), tmp_path / "target")

    assert calls["n"] == 3
    assert result.returncode == 0


def test_run_rsync_gives_up_after_retries(tmp_path):
    config_path, _ = _project(tmp_path, "retries 2\nretry_wait 0\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        raise subprocess.CalledProcessError(1, cmd)

    with patch("snapback.utils.subprocess.run", side_effect=fake_run):
        with pytest.raises(subprocess.CalledProcessError):
            manager.run_rsync(str(tmp_path / "source"), tmp_path / "target")

    assert calls["n"] == 2


# ----------------------------------------------------------------------
# rsync filters and destination mapping
# ----------------------------------------------------------------------


def test_global_and_per_source_filters_reach_rsync(tmp_path):
    config_path, source = _project(
        tmp_path,
        "exclude *.global\ninclude keep.global\n",
    )
    config = Config.load(str(config_path))
    # Attach a backup point with its own filters to the same config
    from snapback.config import BackupPoint

    config.sources = [
        BackupPoint(
            source=str(source),
            dest="mapped/source",
            excludes=["*.tmp"],
            includes=["*.txt"],
            rsync_args=["--bwlimit=10"],
        )
    ]

    manager = BackupManager(config)
    cmd = manager.build_rsync_command(
        str(source),
        tmp_path / "target",
        extra_args=config.sources[0].rsync_filter_args(),
    )

    assert "--exclude=*.global" in cmd
    assert "--include=keep.global" in cmd
    assert "--exclude=*.tmp" in cmd
    assert "--include=*.txt" in cmd
    assert "--bwlimit=10" in cmd


def test_destination_mapping_avoids_basename_collisions(tmp_path, capsys):
    """Two sources with the same directory name must not overwrite each other."""
    a = tmp_path / "a" / "data"
    b = tmp_path / "b" / "data"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    (a / "from-a.txt").write_text("a")
    (b / "from-b.txt").write_text("b")

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {a} a-data\n"
        f"backup {b} b-data\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    snap = tmp_path / "snapshots" / "hour-0"
    assert (snap / "a-data" / "from-a.txt").read_text() == "a"
    assert (snap / "b-data" / "from-b.txt").read_text() == "b"


def test_local_excludes_are_not_applied_in_global_mode(tmp_path):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    cmd = BackupManager(config).build_rsync_command(str(source), tmp_path / "target")
    assert "--filter=:- .gitignore" not in cmd


# ----------------------------------------------------------------------
# exit codes
# ----------------------------------------------------------------------


def test_hourly_exit_code_nonzero_on_missing_source(tmp_path, capsys, monkeypatch):
    config_path, source = _project(tmp_path)
    shutil.rmtree(source)  # missing source counts as a failure
    monkeypatch.setattr(sys, "argv", ["snapback", "--config", str(config_path), "hourly"])
    code = main()
    assert code == 1
    assert "failure" in capsys.readouterr().err.lower()


def test_hourly_exit_code_nonzero_when_rsync_fails(tmp_path, capsys):
    false_bin = shutil.which("false") or "/usr/bin/false"
    config_path, _ = _project(tmp_path, f"cmd_rsync {false_bin}\n")
    from snapback.cli import cmd_hourly

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    assert cmd_hourly(args) == 1
    assert "failure" in capsys.readouterr().err.lower()


def test_hourly_exit_code_zero_on_success(tmp_path):
    config_path, _ = _project(tmp_path)
    from snapback.cli import cmd_hourly

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    assert cmd_hourly(args) == 0
    assert (tmp_path / "snapshots" / "hour-0" / "source" / "file.txt").exists()


# ----------------------------------------------------------------------
# logging
# ----------------------------------------------------------------------


def test_logfile_receives_messages(tmp_path):
    logfile = tmp_path / "snapback.log"
    config_path, _ = _project(tmp_path, f"logfile {logfile}\n")
    from snapback.cli import cmd_hourly

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    assert cmd_hourly(args) == 0

    text = logfile.read_text()
    assert "Running:" in text
    assert "hour backup completed" in text


# ----------------------------------------------------------------------
# generic `run` command with custom interval
# ----------------------------------------------------------------------


def test_run_command_custom_interval(tmp_path, capsys, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file.txt").write_text("x")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        "retain alpha 3\nretain beta 2\n"
    )

    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "run", "alpha"]
    )
    assert main() == 0
    snap = tmp_path / "snapshots" / "alpha-0" / "source" / "file.txt"
    assert snap.exists()

    # beta rotation promotes the oldest alpha slot
    (tmp_path / "snapshots" / "alpha-2").mkdir(exist_ok=True)
    (tmp_path / "snapshots" / "alpha-2" / "marker").write_text("promoted")
    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "run", "beta"]
    )
    assert main() == 0
    assert (
        tmp_path / "snapshots" / "beta-0" / "marker"
    ).read_text() == "promoted"


def test_run_command_unknown_interval_fails(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "run", "nope"]
    )
    assert main() == 1
    assert "not configured" in capsys.readouterr().err


# ----------------------------------------------------------------------
# recovery with mapped destinations
# ----------------------------------------------------------------------


def test_recover_and_undel_with_nested_destination(tmp_path):
    a = tmp_path / "a" / "data"
    a.mkdir(parents=True)
    (a / "keep.txt").write_text("keep")

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\nbackup {a} host-a/data/\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()
    assert (tmp_path / "snapshots" / "hour-0" / "host-a" / "data" / "keep.txt").exists()

    (a / "keep.txt").unlink()
    RecoveryManager(config).undel("hour-0")
    assert (a / "keep.txt").read_text() == "keep"

    (a / "keep.txt").write_text("changed")
    RecoveryManager(config).recover("hour-0", keep_existing=False)
    assert (a / "keep.txt").read_text() == "keep"


def test_list_finds_files_in_nested_destinations(tmp_path, capsys, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "needle.txt").write_text("x")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\nbackup {source} host-a/source/\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    monkeypatch.setattr(
        sys, "argv",
        ["snapback", "--config", str(config_path), "list", "needle.txt"],
    )
    assert main() == 0
    out = capsys.readouterr().out
    assert "needle.txt" in out
    assert "hour-0" in out
