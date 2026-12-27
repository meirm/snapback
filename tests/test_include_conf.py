"""Tests for include_conf overrides and directory includes (rsnapshot #330/#151)."""

from pathlib import Path

import pytest

from snapback.config import Config


def _source(tmp_path: Path, name: str = "source") -> Path:
    source = tmp_path / name
    source.mkdir(exist_ok=True)
    return source


def test_include_conf_retain_override_matches_issue_330(tmp_path):
    """Base config defaults, instance overrides selected retain counts."""
    base = tmp_path / "base.conf"
    base.write_text(
        "logfile /tmp/base.log\n"
        "retain daily 7\n"
        "retain weekly 4\n"
        "retain monthly 12\n"
    )
    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"include_conf {base}\n"
        "logfile /tmp/instance.log\n"
        "retain daily 30\n"
        "retain monthly 24\n"
    )

    config = Config.load(str(instance))

    assert config.intervals == [("daily", 30), ("weekly", 4), ("monthly", 24)]
    assert config.logfile == "/tmp/instance.log"
    notes = "\n".join(config.compat_notes)
    assert "retain daily: 30 overrides earlier value 7" in notes
    assert "retain monthly: 24 overrides earlier value 12" in notes


def test_override_before_include_lets_included_value_win(tmp_path):
    base = tmp_path / "base.conf"
    base.write_text("retain daily 7\n")
    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        "retain daily 30\n"
        f"include_conf {base}\n"
    )
    config = Config.load(str(instance))
    assert config.intervals == [("daily", 7)]


def test_include_conf_preserves_new_interval_order(tmp_path):
    base = tmp_path / "base.conf"
    base.write_text("retain hour 24\nretain day 8\n")
    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"include_conf {base}\n"
        "retain week 5\n"
    )
    config = Config.load(str(instance))
    assert config.intervals == [("hour", 24), ("day", 8), ("week", 5)]


def test_include_conf_directory_loads_files_in_sorted_order(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    (conf_dir / "10-base.conf").write_text(
        "retain hour 2\n"
        "retain day 2\n"
        "logfile /tmp/from-base.log\n"
    )
    (conf_dir / "20-extra.conf").write_text(
        "retain hour 5\n"
        "retries 4\n"
    )
    # hidden files and subdirectories are skipped
    (conf_dir / ".hidden.conf").write_text("this is not a valid directive at all\n")
    (conf_dir / "nested").mkdir()

    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"include_conf {conf_dir}\n"
    )

    config = Config.load(str(instance))

    # sorted order: 10-base sets hour=2/day=2, 20-extra overrides hour=5
    assert config.intervals == [("hour", 5), ("day", 2)]
    assert config.logfile == "/tmp/from-base.log"
    assert config.retries == 4


def test_include_conf_directory_merges_backup_points(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    one = _source(tmp_path, "one")
    two = _source(tmp_path, "two")
    (conf_dir / "10-one.conf").write_text(f"backup {one} one/\n")
    (conf_dir / "20-two.conf").write_text(f"backup {two} two/\n")
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"include_conf {conf_dir}\n"
    )
    config = Config.load(str(instance))
    assert [p.dest for p in config.iter_sources()] == ["one", "two"]


def test_include_conf_empty_directory_notes_it(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"include_conf {conf_dir}\n"
    )
    config = Config.load(str(instance))
    assert any("contained no files" in note for note in config.compat_notes)


def test_include_conf_directory_with_invalid_file_fails(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    (conf_dir / "10-good.conf").write_text("retain hour 2\n")
    (conf_dir / "20-bad.conf").write_text("not_a_directive value\n")
    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"include_conf {conf_dir}\n"
    )
    with pytest.raises(ValueError, match="unknown configuration directive"):
        Config.load(str(instance))


def test_include_conf_missing_path_fails(tmp_path):
    source = _source(tmp_path)
    instance = tmp_path / "instance.conf"
    instance.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"include_conf {tmp_path / 'missing.conf'}\n"
    )
    with pytest.raises(ValueError, match="included configuration path does not exist"):
        Config.load(str(instance))


def test_duplicate_retain_same_file_last_wins_with_note(tmp_path):
    source = _source(tmp_path)
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        "retain hour 4\n"
        "retain hour 2\n"
    )
    config = Config.load(str(config_path))
    assert config.intervals == [("hour", 2)]
    assert any("overrides earlier value" in note for note in config.compat_notes)
