"""Tests for du and report (disk usage and snapshot change reporting)."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_du, cmd_report, main
from snapback.config import Config
from snapback.report import (
    compare_snapshot_trees,
    default_report_pair,
    format_change_report,
    format_du_report,
    human_size,
    snapshot_usage,
    tree_usage,
    usage_for_snapshot,
)
from snapback.snapshot import SnapshotManager


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file1.txt").write_text("hello")
    (source / "file2.txt").write_text("world!")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"{extra}"
    )
    return config_path, source


def test_human_size():
    assert human_size(0) == "0B"
    assert human_size(512) == "512B"
    assert human_size(1024) == "1.0K"
    assert human_size(1024 * 1024) == "1.0M"
    assert human_size(None) == "?"


def test_tree_usage_counts_hard_links_once(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("1234567890")
    os.link(root / "a.txt", root / "b.txt")  # same inode
    (root / "c.txt").write_text("abc")

    usage = tree_usage(root)
    assert usage["files"] == 3
    # inodes: a/b share one (10 bytes) + c (3 bytes)
    assert usage["apparent_bytes"] == 13
    assert usage["inodes"] == 2


def test_tree_usage_missing_dir(tmp_path):
    usage = tree_usage(tmp_path / "nope")
    assert usage["files"] == 0
    assert usage["apparent_bytes"] == 0


def test_snapshot_usage_unique_across_snapshots(tmp_path, real_rsync):
    config_path, source = _project(tmp_path, "sync_first 1\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    manager.hourly_backup()
    manager.sync()
    manager.hourly_backup()
    manager.sync()
    manager.hourly_backup()

    result = snapshot_usage(config)
    names = [entry["name"] for entry in result["snapshots"]]
    assert names[:3] == ["hour-0", "hour-1", "hour-2"]
    # hard links shared across snapshots: unique size ~ one copy
    single = tree_usage(tmp_path / "snapshots" / "hour-0" / "source")
    assert result["unique"]["apparent_bytes"] == single["apparent_bytes"]
    assert result["sum"]["apparent_bytes"] >= result["unique"]["apparent_bytes"]
    assert result["unique"]["disk_bytes"] > 0


def test_snapshot_usage_dest_filter(tmp_path, real_rsync):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / "a.txt").write_text("a" * 100)
    (two / "b.txt").write_text("b" * 50)
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {one} one/\n"
        f"backup {two} two/\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    result = snapshot_usage(config, dest="one")
    hour0 = next(e for e in result["snapshots"] if e["name"] == "hour-0")
    assert hour0["apparent_bytes"] == 100
    assert hour0["files"] == 1


def test_usage_for_snapshot_breakdown(tmp_path, real_rsync):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / "a.txt").write_text("a" * 100)
    (two / "b.txt").write_text("b" * 50)
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {one} one/\n"
        f"backup {two} two/\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    result = usage_for_snapshot(config, "hour-0")
    assert result["files"] == 2
    dests = {d["dest"]: d["apparent_bytes"] for d in result["destinations"]}
    assert dests == {"one": 100, "two": 50}


def test_du_ignores_internal_dirs_and_defaults_to_rotation_snapshots(tmp_path):
    config_path, source = _project(tmp_path, "retain hour 2\n")
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    base = tmp_path / "snapshots"
    (base / "hour-0" / "source").mkdir(parents=True)
    (base / "hour-0" / "source" / "f.txt").write_text("data")
    (base / "_delete.123.hour-1").mkdir()
    (base / "_delete.123.hour-1" / "junk.txt").write_text("x" * 1000)
    (base / ".sync").mkdir()

    result = snapshot_usage(config)
    names = [e["name"] for e in result["snapshots"]]
    assert names == ["hour-0", "hour-1"] or set(names) == {"hour-0", "hour-1"}
    assert all(not n.startswith("_delete") and n != ".sync" for n in names)


def test_du_custom_interval_names(tmp_path, real_rsync):
    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("x" * 10)
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
        "retain alpha 3\nretain beta 2\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).run_interval("alpha")

    result = snapshot_usage(config)
    names = [e["name"] for e in result["snapshots"]]
    assert names[0] == "alpha-0"


def test_compare_snapshot_trees(tmp_path):
    older = tmp_path / "older"
    newer = tmp_path / "newer"
    older.mkdir()
    newer.mkdir()

    (older / "keep.txt").write_text("same")
    os.link(older / "keep.txt", newer / "keep.txt")  # unchanged hard link
    (older / "change.txt").write_text("old")
    (newer / "change.txt").write_text("new-content-longer")
    (older / "gone.txt").write_text("bye")
    (newer / "added.txt").write_text("hi")

    result = compare_snapshot_trees(newer, older)
    assert result["added_files"] == 1
    assert result["added"] == ["added.txt"]
    assert result["changed_files"] == 1
    assert result["changed"] == ["change.txt"]
    assert result["deleted_files"] == 1
    assert result["deleted"] == ["gone.txt"]
    assert result["unchanged_files"] == 1
    assert result["added_bytes"] == 2
    assert result["deleted_bytes"] == 3


def test_default_report_pair_picks_two_newest(tmp_path, real_rsync):
    config_path, source = _project(tmp_path, "sync_first 1\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    manager.hourly_backup()
    (source / "file1.txt").write_text("changed-later")
    manager.sync()
    manager.hourly_backup()

    newer, older = default_report_pair(config)
    assert (newer, older) == ("hour-0", "hour-1")


def test_default_report_pair_errors_with_one_snapshot(tmp_path, real_rsync):
    config_path, _ = _project(tmp_path)
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()
    with pytest.raises(ValueError, match="at least two snapshots"):
        default_report_pair(config)


def test_cli_du_text_and_json(tmp_path, real_rsync, capsys):
    config_path, _ = _project(tmp_path)
    BackupManager(Config.load(str(config_path))).hourly_backup()
    config = Config.load(str(config_path))

    args = MagicMock()
    args.config = str(config_path)
    args.snapshot = None
    args.dest = None
    args.json = False
    assert cmd_du(args) == 0
    out = capsys.readouterr().out
    assert "Snapshot usage" in out
    assert "Unique" in out
    # du is read-only: it must not create a lockfile
    assert not (tmp_path / "snapshots" / ".snapback.lock").exists()

    args.json = True
    assert cmd_du(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["base"] == str(tmp_path / "snapshots")
    assert any(s["name"] == "hour-0" for s in payload["snapshots"])


def test_cli_du_single_snapshot_and_missing(tmp_path, real_rsync, capsys):
    config_path, _ = _project(tmp_path)
    BackupManager(Config.load(str(config_path))).hourly_backup()

    args = MagicMock()
    args.config = str(config_path)
    args.snapshot = "hour-0"
    args.dest = None
    args.json = False
    assert cmd_du(args) == 0
    out = capsys.readouterr().out
    assert "Snapshot hour-0" in out
    assert "By destination" in out

    args.snapshot = "nope"
    assert cmd_du(args) == 1
    assert "does not exist" in capsys.readouterr().err

    args.snapshot = ".sync"
    assert cmd_du(args) == 1
    assert "not a snapshot" in capsys.readouterr().err


def test_cli_report_text_and_json(tmp_path, real_rsync, capsys):
    config_path, source = _project(tmp_path, "sync_first 1\n")
    config = Config.load(str(config_path))
    manager = BackupManager(config)
    manager.sync()
    manager.hourly_backup()
    (source / "new.txt").write_text("new file")
    (source / "file1.txt").write_text("changed-longer")
    manager.sync()
    manager.hourly_backup()

    args = MagicMock()
    args.config = str(config_path)
    args.snapshots = []
    args.json = False
    assert cmd_report(args) == 0
    out = capsys.readouterr().out
    assert "added:" in out and "changed:" in out

    args.json = True
    assert cmd_report(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["added_files"] == 1
    assert payload["changed_files"] == 1

    args.json = False
    args.snapshots = ["hour-0", "hour-1"]
    assert cmd_report(args) == 0
    assert "hour-0" in capsys.readouterr().out

    args.snapshots = ["hour-0"]
    assert cmd_report(args) == 1
    assert "exactly two" in capsys.readouterr().err

    args.snapshots = ["hour-0", "missing"]
    assert cmd_report(args) == 1
    assert "does not exist" in capsys.readouterr().err


def test_main_du_and_report_commands(tmp_path, real_rsync, capsys, monkeypatch):
    config_path, _ = _project(tmp_path)
    manager = BackupManager(Config.load(str(config_path)))
    manager.hourly_backup()
    manager.hourly_backup()

    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "du"]
    )
    assert main() == 0
    assert "Snapshot usage" in capsys.readouterr().out

    monkeypatch.setattr(
        sys, "argv", ["snapback", "--config", str(config_path), "report", "hour-0", "hour-1"]
    )
    assert main() == 0
    assert "Comparing" in capsys.readouterr().out


def test_formatters_return_lines(tmp_path):
    lines = format_du_report(
        {
            "base": "/snaps",
            "dest": None,
            "snapshots": [
                {"name": "hour-0", "files": 1, "apparent_bytes": 3, "disk_bytes": 4096}
            ],
            "unique": {"apparent_bytes": 3, "disk_bytes": 4096},
            "sum": {"apparent_bytes": 3, "disk_bytes": 4096},
        }
    )
    assert any("hour-0" in line for line in lines)
    change_lines = format_change_report(
        {
            "newer": "/snaps/hour-0",
            "older": "/snaps/hour-1",
            "added_files": 1,
            "changed_files": 0,
            "deleted_files": 0,
            "unchanged_files": 2,
            "added_bytes": 10,
            "changed_bytes": 0,
            "deleted_bytes": 0,
        }
    )
    assert any("added:" in line for line in change_lines)
