"""Tests for CLI flags (-v/-V/-D/-q), configtest --json and diff-snapshots."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_configtest, main
from snapback.config import Config


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("hello")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n{extra}"
    )
    return config_path, source


def test_quiet_suppresses_stdout_but_not_errors(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["snapback", "-q", "--config", str(config_path), "hourly"]
    )
    assert main() == 0
    captured = capsys.readouterr()
    assert captured.out == ""

    # errors still reach stderr even when quiet
    bad = tmp_path / "bad.conf"
    bad.write_text(
        f"DIRS='{tmp_path / 'missing-source'}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots2'}'\n"
    )
    monkeypatch.setattr(
        sys, "argv", ["snapback", "-q", "--config", str(bad), "hourly"]
    )
    assert main() == 1
    captured = capsys.readouterr()
    assert "failure" in captured.err.lower()


def test_verbose_shows_resolved_interval(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["snapback", "-v", "--dry-run", "--config", str(config_path), "hourly"],
    )
    assert main() == 0
    assert "Resolved interval" in capsys.readouterr().out


def test_extra_verbose_and_debug_show_rsync_command(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    for flag in ("-V", "-D"):
        monkeypatch.setattr(
            sys,
            "argv",
            ["snapback", flag, "--config", str(config_path), "hourly"],
        )
        assert main() == 0
        out = capsys.readouterr().out
        assert "rsync command:" in out, f"{flag} should enable debug-level command logging"


def test_config_verbose_level_enables_debug_output(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path, "verbose 3\n")
    monkeypatch.setattr(
        sys,
        "argv",
        ["snapback", "--dry-run", "--config", str(config_path), "hourly"],
    )
    assert main() == 0
    assert "Resolved interval" in capsys.readouterr().out


def test_config_loglevel_enables_extra_verbose(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, _ = _project(tmp_path, "loglevel 9\n")
    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "hourly"]
    )
    assert main() == 0
    assert "rsync command:" in capsys.readouterr().out


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as excinfo:
        sys.argv = ["snapback", "--version"]
        main()
    assert excinfo.value.code == 0
    assert "snapback" in capsys.readouterr().out


def test_configtest_json(tmp_path, capsys):
    config_path, _ = _project(tmp_path, "retain hour 4\n")
    args = MagicMock()
    args.config = str(config_path)
    args.json = True
    assert cmd_configtest(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["target_base"] == str(tmp_path / "snapshots")
    assert payload["intervals"] == [{"name": "hour", "retain": 4}]
    assert len(payload["sources"]) == 1
    assert payload["lockfile"].endswith(".snapback.lock")


def test_configtest_json_is_not_suppressed_by_quiet(tmp_path, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["snapback", "-q", "--config", str(config_path), "configtest", "--json"],
    )
    assert main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True


def test_diff_snapshots_command(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    from snapback.snapshot import SnapshotManager

    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "hour-0" / "source").mkdir(parents=True)
    (base / "hour-1" / "source").mkdir(parents=True)
    (base / "hour-0" / "source" / "file.txt").write_text("new-content")
    (base / "hour-1" / "source" / "file.txt").write_text("old-content")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "snapback",
            "--config",
            str(config_path),
            "diff-snapshots",
            "hour-0",
            "hour-1",
        ],
    )
    assert main() == 0
    out = capsys.readouterr().out
    assert "Comparing hour-0 and hour-1" in out
    assert "old-content" in out or "new-content" in out

    # path argument restricts the comparison
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "snapback",
            "--config",
            str(config_path),
            "diff-snapshots",
            "hour-0",
            "hour-1",
            "source/file.txt",
        ],
    )
    assert main() == 0

    # missing snapshot and internal dirs fail
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "snapback",
            "--config",
            str(config_path),
            "diff-snapshots",
            "hour-0",
            "nope",
        ],
    )
    assert main() == 1
    assert "does not exist" in capsys.readouterr().out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "snapback",
            "--config",
            str(config_path),
            "diff-snapshots",
            ".sync",
            "hour-1",
        ],
    )
    assert main() == 1
    assert "not a snapshot" in capsys.readouterr().err


def test_quiet_does_not_suppress_json_du(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    BackupManager(Config.load(str(config_path))).hourly_backup()
    capsys.readouterr()  # discard setup output
    monkeypatch.setattr(
        sys, "argv", ["snapback", "-q", "--config", str(config_path), "du", "--json"]
    )
    assert main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert "snapshots" in payload
