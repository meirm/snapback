"""Tests for the generic interval rotation, retention counts and lazy deletes."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from snapback.backup import BackupManager
from snapback.config import Config
from snapback.snapshot import SnapshotManager


def _write_config(tmp_path: Path, extra: str = "") -> Path:
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("data")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\n"
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"{extra}"
    )
    return config_path


def test_custom_intervals_init(tmp_path):
    """Arbitrary interval names from `retain` directives are honored."""
    config = Config.load(str(_write_config(tmp_path, "retain alpha 3\nretain beta 2\n")))
    assert config.intervals == [("alpha", 3), ("beta", 2)]

    manager = SnapshotManager(config)
    manager.init_snapshots()

    base = Path(config.target_base)
    for i in range(3):
        assert (base / f"alpha-{i}").is_dir()
    for i in range(2):
        assert (base / f"beta-{i}").is_dir()
    assert not (base / "hour-0").exists()
    assert not (base / "alpha-3").exists()
    assert set(manager.list_snapshots()) == {
        "alpha-0", "alpha-1", "alpha-2", "beta-0", "beta-1"
    }


def test_custom_interval_chain_rotation(tmp_path):
    """Rotating a lower interval moves its oldest slot into the next interval."""
    config = Config.load(str(_write_config(tmp_path, "retain alpha 3\nretain beta 2\n")))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)

    (base / "alpha-0" / "marker").write_text("a0")
    (base / "alpha-1" / "marker").write_text("a1")
    (base / "alpha-2" / "marker").write_text("a2")

    manager.rotate_interval("alpha")
    assert not (base / "alpha-0").exists()
    assert (base / "alpha-1" / "marker").read_text() == "a0"
    assert (base / "alpha-2" / "marker").read_text() == "a1"  # a2 retired

    manager.rotate_interval("beta")
    assert (base / "beta-0" / "marker").read_text() == "a1"  # promoted from alpha-2
    assert not (base / "alpha-2").exists()


def test_retain_count_limits_rotation(tmp_path):
    """`retain hour 3` keeps exactly hour-0..hour-2."""
    config = Config.load(str(_write_config(tmp_path, "retain hour 3\n")))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)

    assert sorted(manager.list_snapshots()) == ["hour-0", "hour-1", "hour-2"]
    for i in range(3):
        (base / f"hour-{i}" / "marker").write_text(f"h{i}")

    manager.rotate_interval("hour")
    assert not (base / "hour-3").exists()
    assert (base / "hour-1" / "marker").read_text() == "h0"
    assert (base / "hour-2" / "marker").read_text() == "h1"  # h2 was retired
    assert not (base / "hour-0").exists()


def test_daily_does_not_touch_weekly_tier(tmp_path):
    """Promotion happens only in the interval being rotated (rsnapshot model)."""
    config = Config.load(str(_write_config(tmp_path)))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)

    (base / "day-7" / "marker").write_text("old-day")
    (base / "week-0" / "marker").write_text("current-week")
    (base / "hour-23" / "marker").write_text("old-hour")

    manager.rotate_daily()

    assert (base / "day-0" / "marker").read_text() == "old-hour"
    # daily must not promote day-7 into week-0 nor wipe the existing week tier
    assert (base / "week-0" / "marker").read_text() == "current-week"
    # the old day-7 content was retired (day-7 is now the shifted day-6 placeholder)
    assert not (base / "day-7" / "marker").exists()


def test_weekly_promotes_day_7_and_removes_it(tmp_path):
    """Weekly rotation moves day-7 to week-0, leaving no duplicate."""
    config = Config.load(str(_write_config(tmp_path)))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)

    (base / "day-7" / "marker").write_text("day7")
    (base / "week-0" / "marker").write_text("week0")

    manager.rotate_weekly()

    assert (base / "week-0" / "marker").read_text() == "day7"
    assert (base / "week-1" / "marker").read_text() == "week0"
    assert not (base / "day-7").exists()


def test_full_chain_has_no_duplicate_promotions(tmp_path):
    """weekly -> daily -> hourly sequence keeps every tier consistent."""
    config = Config.load(str(_write_config(tmp_path)))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)

    (base / "day-7" / "marker").write_text("week-candidate")
    (base / "hour-23" / "marker").write_text("day-candidate")

    manager.rotate_weekly()
    manager.rotate_daily()
    manager.rotate_hourly()

    assert (base / "week-0" / "marker").read_text() == "week-candidate"
    assert not (base / "day-7" / "marker").exists()
    assert (base / "day-0" / "marker").read_text() == "day-candidate"
    assert not (base / "hour-0").exists()
    assert not list(base.glob("_delete.*"))


def test_lazy_delete_moves_oldest_and_cleans_up_on_success(tmp_path):
    """With use_lazy_deletes the oldest slot is deleted only after a good run."""
    config = Config.load(str(_write_config(tmp_path, "use_lazy_deletes 1\n")))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)
    (base / "hour-23" / "marker").write_text("oldest")

    backup = BackupManager(config)
    with patch.object(backup, "run_rsync") as mock_rsync:
        mock_rsync.return_value = MagicMock(returncode=0, stdout="", stderr="")
        backup.hourly_backup()

    # rotation happened, backup succeeded, deferred delete cleaned up
    assert backup.failures == []
    assert not list(base.glob("_delete.*"))
    assert not (base / "hour-23" / "marker").exists()  # shifted out / deleted
    assert (base / "hour-0").exists()


def test_lazy_delete_preserves_oldest_when_backup_fails(tmp_path):
    """A failed backup must not lose the oldest snapshot moved aside."""
    config = Config.load(str(_write_config(tmp_path, "use_lazy_deletes 1\n")))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)
    (base / "hour-23" / "marker").write_text("irreplaceable")

    backup = BackupManager(config)
    with patch.object(backup, "run_rsync") as mock_rsync:
        mock_rsync.side_effect = subprocess.CalledProcessError(1, "rsync")
        backup.hourly_backup()

    assert backup.failures
    deferred = list(base.glob("_delete.*"))
    assert len(deferred) == 1
    assert (deferred[0] / "marker").read_text() == "irreplaceable"
    # deferred deletes are neither listed as snapshots nor as tags
    assert all(not name.startswith("_delete.") for name in manager.list_snapshots())
    from snapback.recovery import RecoveryManager

    assert RecoveryManager(config).list_tagged_snapshots() == []


def test_stale_deferred_deletes_cleaned_on_successful_run(tmp_path):
    """Leftovers from a crashed lazy-delete run are removed after success."""
    config = Config.load(str(_write_config(tmp_path, "use_lazy_deletes 1\n")))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)
    stale = base / "_delete.999999.hour-23"
    stale.mkdir()
    (stale / "junk").write_text("junk")

    backup = BackupManager(config)
    with patch.object(backup, "run_rsync") as mock_rsync:
        mock_rsync.return_value = MagicMock(returncode=0, stdout="", stderr="")
        backup.hourly_backup()

    assert not stale.exists()


def test_default_rotation_is_immediate_delete(tmp_path):
    """Without use_lazy_deletes the oldest slot is removed during rotation."""
    config = Config.load(str(_write_config(tmp_path)))
    manager = SnapshotManager(config)
    manager.init_snapshots()
    base = Path(config.target_base)
    (base / "hour-23" / "marker").write_text("oldest")

    manager.rotate_hourly()

    assert not (base / "hour-23" / "marker").exists()
    assert not list(base.glob("_delete.*"))


def test_legacy_counts_map_to_intervals(tmp_path):
    """hsnaps/dsnaps/wsnaps/msnaps keep working and map onto retain counts."""
    config = Config.load(
        str(_write_config(tmp_path, "hsnaps=3\ndsnaps=2\nwsnaps=1\nmsnaps=1\n"))
    )
    assert config.intervals == [("hour", 4), ("day", 3), ("week", 2), ("month", 2)]
    assert config.hsnaps == 3


def test_unconfigured_interval_is_rejected(tmp_path):
    """Requesting an interval that is not configured fails clearly."""
    config = Config.load(str(_write_config(tmp_path, "retain alpha 2\n")))
    manager = SnapshotManager(config)
    with pytest.raises(ValueError, match="not configured"):
        manager.rotate_interval("hour")
