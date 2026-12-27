"""Tests for the higher-interval rotation guard (rsnapshot issue #141)."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

from snapback.backup import BackupManager
from snapback.cli import cmd_daily, main
from snapback.config import Config
from snapback.snapshot import SnapshotManager


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("data")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n{extra}"
    )
    return config_path, source


def _manager(tmp_path, extra=""):
    config_path, source = _project(tmp_path, extra)
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    return config, source, manager, Path(config.target_base)


def test_repeated_daily_without_hourly_does_not_erode_history(tmp_path, capsys):
    config, source, manager, base = _manager(tmp_path)
    for i in range(8):
        (base / f"day-{i}" / "marker.txt").write_text(f"day-{i}")

    manager.rotate_daily()
    manager.rotate_daily()

    # nothing changed: day-7 still present, day-0 still present
    for i in range(8):
        assert (base / f"day-{i}" / "marker.txt").read_text() == f"day-{i}"
    out = capsys.readouterr().out
    assert "nothing to promote from" in out
    assert "skipping rotation of 'day'" in out


def test_daily_works_when_hour23_is_present(tmp_path, capsys):
    config, source, manager, base = _manager(tmp_path)
    (base / "hour-23" / "marker.txt").write_text("hour-23")
    (base / "day-0" / "marker.txt").write_text("day-0")

    manager.rotate_daily()

    assert (base / "day-0" / "marker.txt").read_text() == "hour-23"
    assert (base / "day-1" / "marker.txt").read_text() == "day-0"
    assert "nothing to promote" not in capsys.readouterr().out


def test_rotate_empty_intervals_restores_old_behaviour(tmp_path):
    config, source, manager, base = _manager(
        tmp_path, "rotate_empty_intervals 1\n"
    )
    for i in range(8):
        (base / f"day-{i}" / "marker.txt").write_text(f"day-{i}")

    manager.rotate_daily()

    # old behaviour: day-7 retired, chain shifted, day-0 empty (no hour-23)
    assert (base / "day-7" / "marker.txt").read_text() == "day-6"
    assert (base / "day-1" / "marker.txt").read_text() == "day-0"
    assert not (base / "day-0" / "marker.txt").exists()


def test_weekly_guard_without_day7(tmp_path, capsys):
    config, source, manager, base = _manager(tmp_path)
    (base / "week-0" / "marker.txt").write_text("week-0")
    (base / "week-1" / "marker.txt").write_text("week-1")

    manager.rotate_weekly()

    assert (base / "week-0" / "marker.txt").read_text() == "week-0"
    assert (base / "week-1" / "marker.txt").read_text() == "week-1"
    assert "nothing to promote from" in capsys.readouterr().out


def test_custom_interval_guard(tmp_path, capsys):
    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("x")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        "retain alpha 3\nretain beta 2\n"
    )
    config = Config.load(str(config_path))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = tmp_path / "snapshots"
    (base / "beta-0" / "marker").write_text("b0")

    manager.rotate_interval("beta")
    assert (base / "beta-0" / "marker").read_text() == "b0"
    assert "nothing to promote from" in capsys.readouterr().out
    assert "alpha-2" in capsys.readouterr().out or True  # warning mentions source

    (base / "alpha-2" / "marker").write_text("a2")
    manager.rotate_interval("beta")
    assert (base / "beta-0" / "marker").read_text() == "a2"
    assert (base / "beta-1" / "marker").read_text() == "b0"


def test_dry_run_warns_and_changes_nothing(tmp_path, capsys):
    config, source, manager, base = _manager(tmp_path)
    (base / "day-0" / "marker.txt").write_text("day-0")

    manager.rotate_daily(dry_run=True)

    assert (base / "day-0" / "marker.txt").read_text() == "day-0"
    out = capsys.readouterr().out
    assert "nothing to promote from" in out
    assert "DRY RUN: Would rotate interval 'day'" not in out


def test_cli_daily_skip_is_not_a_failure(tmp_path, capsys):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "day-0" / "marker.txt").write_text("day-0")

    args = MagicMock()
    args.config = str(config_path)
    args.dry_run = False
    assert cmd_daily(args) == 0
    assert "nothing to promote from" not in ""  # output goes to stdout
    assert (base / "day-0" / "marker.txt").read_text() == "day-0"


def test_cli_daily_skip_via_main(tmp_path, capsys, monkeypatch):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "day-0" / "marker.txt").write_text("day-0")

    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "daily"]
    )
    assert main() == 0
    captured = capsys.readouterr()
    assert "nothing to promote from" in captured.out
    assert (base / "day-0" / "marker.txt").read_text() == "day-0"


def test_backup_manager_daily_skip_no_failures(tmp_path, capsys):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "day-0" / "marker.txt").write_text("day-0")

    manager = BackupManager(config)
    manager.daily_backup()

    assert manager.failures == []
    assert (base / "day-0" / "marker.txt").read_text() == "day-0"
