"""Tests for rsnapshot-style configuration directives."""

from pathlib import Path

import pytest

from snapback.config import Config


def _sources(tmp_path: Path):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir(exist_ok=True)
    two.mkdir(exist_ok=True)
    return one, two


def _load(tmp_path: Path, text: str) -> Config:
    path = tmp_path / "snapback.conf"
    path.write_text(text)
    return Config.load(str(path))


def test_retain_directives_define_ordered_intervals(tmp_path):
    one, _ = _sources(tmp_path)
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"backup {one} one/\n"
        "retain alpha 6\nretain beta 7\nretain gamma 4\n",
    )
    assert config.intervals == [("alpha", 6), ("beta", 7), ("gamma", 4)]
    assert config.lowest_interval == "alpha"
    assert config.interval_names == ["alpha", "beta", "gamma"]


def test_backup_points_with_destinations_and_options(tmp_path):
    one, two = _sources(tmp_path)
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"backup {one} host-a/one/ exclude=*.tmp,*.log include=*.txt rsync_args='--bwlimit=100'\n"
        f"backup {two} host-b/two\n",
    )
    points = config.iter_sources()
    assert len(points) == 2
    assert points[0].source == str(one)
    assert points[0].dest == "host-a/one"
    assert points[0].excludes == ["*.tmp", "*.log"]
    assert points[0].includes == ["*.txt"]
    assert points[0].rsync_args == ["--bwlimit=100"]
    assert points[1].dest == "host-b/two"
    assert config.dirs == [str(one), str(two)]


def test_global_filters(tmp_path):
    one, _ = _sources(tmp_path)
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{one}'\n"
        "exclude *.pyc\n"
        "exclude node_modules\n"
        "include *.pdf\n"
        "exclude_file /etc/backup.exclude\n",
    )
    args = config.global_filter_args
    assert "--exclude=*.pyc" in args
    assert "--exclude=node_modules" in args
    assert "--include=*.pdf" in args
    assert "--exclude-from=/etc/backup.exclude" in args


def test_duplicate_destinations_are_rejected(tmp_path):
    one, two = _sources(tmp_path)
    with pytest.raises(ValueError, match="Destination collision"):
        _load(
            tmp_path,
            f"TARGETBASE='{tmp_path / 'snaps'}'\n"
            f"backup {one} same\n"
            f"backup {two} same\n",
        )


def test_same_basename_can_be_disambiguated(tmp_path):
    one, two = _sources(tmp_path)
    # same basename sources require explicit destinations
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"backup {one} a/one\n"
        f"backup {two} b/one\n",
    )
    assert [p.dest for p in config.iter_sources()] == ["a/one", "b/one"]


def test_dest_cannot_escape_snapshot_root(tmp_path):
    one, _ = _sources(tmp_path)
    with pytest.raises(ValueError, match="Invalid backup destination"):
        _load(
            tmp_path,
            f"TARGETBASE='{tmp_path / 'snaps'}'\nbackup {one} ../escape\n",
        )
    with pytest.raises(ValueError, match="Invalid backup destination"):
        _load(
            tmp_path,
            f"TARGETBASE='{tmp_path / 'snaps'}'\nbackup {one} /absolute\n",
        )


def test_operational_directives(tmp_path):
    one, _ = _sources(tmp_path)
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{one}'\n"
        "use_lazy_deletes 1\n"
        "stop_on_stale_lockfile 1\n"
        "retries 4\n"
        "retry_wait 2.5\n"
        "lockfile none\n"
        f"logfile {tmp_path / 'snapback.log'}\n"
        "cmd_cp /bin/cp\n"
        "cmd_rsync /usr/bin/rsync\n",
    )
    assert config.use_lazy_deletes is True
    assert config.stop_on_stale_lockfile is True
    assert config.retries == 4
    assert config.retry_wait == 2.5
    assert config.lockfile is None
    assert config.logfile == str(tmp_path / "snapback.log")
    assert config.cmd_cp == "/bin/cp"
    assert config.cmd_rsync == "/usr/bin/rsync"


def test_rsnapshot_retry_aliases(tmp_path):
    one, _ = _sources(tmp_path)
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\n"
        "rsync_numtries 3\nrsync_wait_between_tries 7\n",
    )
    assert config.retries == 3
    assert config.retry_wait == 7


def test_invalid_retain_errors(tmp_path):
    one, _ = _sources(tmp_path)
    with pytest.raises(ValueError, match="invalid interval name"):
        _load(tmp_path, f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\nretain my-tier 3\n")
    with pytest.raises(ValueError, match="at least 1"):
        _load(tmp_path, f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\nretain hour 0\n")
    with pytest.raises(ValueError, match="integer"):
        _load(tmp_path, f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\nretain hour many\n")
    # duplicate retain in the same file: last wins (rsnapshot #330 semantics)
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\nretain hour 2\nretain hour 3\n",
    )
    assert config.intervals == [("hour", 3)]
    assert any("overrides earlier value" in note for note in config.compat_notes)


def test_unknown_directive_is_rejected(tmp_path):
    one, _ = _sources(tmp_path)
    with pytest.raises(ValueError, match="unknown configuration directive"):
        _load(tmp_path, f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\nretyn hour 2\n")


def test_invalid_bool_and_backup_option_errors(tmp_path):
    one, _ = _sources(tmp_path)
    with pytest.raises(ValueError, match="0 or 1"):
        _load(tmp_path, f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\nuse_lazy_deletes maybe\n")
    with pytest.raises(ValueError, match="unknown backup option"):
        _load(
            tmp_path,
            f"TARGETBASE='{tmp_path / 'snaps'}'\nbackup {one} one/ foo=bar\n",
        )


def test_include_conf_merges_files(tmp_path):
    one, _ = _sources(tmp_path)
    included = tmp_path / "extra.conf"
    included.write_text("retain hour 2\nretain day 2\n")
    config = _load(
        tmp_path,
        f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{one}'\ninclude_conf {included}\n",
    )
    assert config.intervals == [("hour", 2), ("day", 2)]
