"""Tests for quote-preserving per-point rsync options (rsnapshot issue #327)."""

from pathlib import Path

import pytest

from snapback.backup import BackupManager
from snapback.config import Config


def _load(tmp_path: Path, line: str) -> Config:
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"{line.format(src=source)}\n"
    )
    return Config.load(str(config_path))


def test_rsync_args_preserve_quoted_value(tmp_path):
    config = _load(
        tmp_path, 'backup {src} dest/ rsync_args=--exclude="foo bar"'
    )
    point = config.iter_sources()[0]
    assert point.rsync_args == ["--exclude=foo bar"]

    cmd = BackupManager(config).build_rsync_command(
        str(tmp_path / "source"),
        tmp_path / "target",
        extra_args=point.rsync_filter_args(),
    )
    assert "--exclude=foo bar" in cmd


def test_rsync_long_args_quoted_whole_value(tmp_path):
    config = _load(
        tmp_path,
        'backup {src} dest/ +rsync_long_args="--rsync-path=sudo rsync"',
    )
    point = config.iter_sources()[0]
    assert point.rsync_args == ["--rsync-path=sudo rsync"]


def test_repeated_option_keys_accumulate_quoted_arguments(tmp_path):
    config = _load(
        tmp_path,
        'backup {src} dest/ rsync_args=--bwlimit=16 rsync_args="--exclude=a b"',
    )
    point = config.iter_sources()[0]
    assert point.rsync_args == ["--bwlimit=16", "--exclude=a b"]


def test_unquoted_and_mixed_rsync_args(tmp_path):
    config = _load(
        tmp_path,
        "backup {src} dest/ +rsync_long_args=--bwlimit=16 "
        '+rsync_long_args="--rsync-path=sudo rsync"',
    )
    point = config.iter_sources()[0]
    assert point.rsync_args == ["--bwlimit=16", "--rsync-path=sudo rsync"]


def test_comma_separated_rsync_args_with_quotes(tmp_path):
    config = _load(
        tmp_path,
        'backup {src} dest/ +rsync_long_args=--bwlimit=16,'
        '+rsync_long_args="--rsync-path=sudo rsync"',
    )
    point = config.iter_sources()[0]
    assert point.rsync_args == ["--bwlimit=16", "--rsync-path=sudo rsync"]


def test_quoted_exclude_patterns_and_comma_splitting(tmp_path):
    config = _load(
        tmp_path,
        'backup {src} dest/ exclude="a b",exclude=c include=*.txt',
    )
    point = config.iter_sources()[0]
    assert point.excludes == ["a b", "c"]
    assert point.includes == ["*.txt"]


def test_quoted_paths_for_source_dest_and_exclude_file(tmp_path):
    source_dir = tmp_path / "source dir"
    source_dir.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f'backup "{source_dir}" "dest dir/" exclude_file="/etc/a b/excl"\n'
    )
    config = Config.load(str(config_path))
    point = config.iter_sources()[0]
    assert point.source == str(source_dir)
    assert point.dest == "dest dir"
    assert point.exclude_files == ["/etc/a b/excl"]


def test_quoted_spaces_actually_filter_with_real_rsync(tmp_path, real_rsync):
    source = tmp_path / "source"
    source.mkdir()
    (source / "foo bar").write_text("excluded")
    (source / "keep.txt").write_text("kept")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/ rsync_args=--exclude=\"foo bar\"\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    snap = tmp_path / "snapshots" / "hour-0" / "source"
    assert (snap / "keep.txt").read_text() == "kept"
    assert not (snap / "foo bar").exists()


def test_invalid_quoting_reports_config_error(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f'backup {source} dest/ rsync_args=--exclude="unterminated\n'
    )
    with pytest.raises(ValueError):
        Config.load(str(config_path))
