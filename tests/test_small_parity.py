"""Tests for small parity/UX fixes: TARGETBASE slashes, logfile streams,
filter_file and postexec_after_lazy_delete (#333/#324/#16/#99)."""

import stat
from pathlib import Path

import pytest

from snapback.backup import BackupManager
from snapback.config import Config
from snapback.log import Logger, configure_logging, reset_logging
from snapback.snapshot import SnapshotManager


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# ----------------------------------------------------------------------
# TARGETBASE trailing slash normalisation (#333)
# ----------------------------------------------------------------------


def test_targetbase_trailing_slashes_are_stripped(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    snaps = tmp_path / "snapshots"
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{snaps}///'\nDIRS='{source}'\n"
    )
    config = Config.load(str(config_path))
    assert config.target_base == str(snaps)
    assert config.lockfile == str(snaps / ".snapback.lock")


def test_targetbase_relative_trailing_slash_local(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".snapshotrc").write_text(
        "DIRS='.'\nTARGETBASE='./.snapshots/'\n"
    )
    monkeypatch.chdir(project)
    config = Config.load()
    assert config.target_base == "./.snapshots"


# ----------------------------------------------------------------------
# logfile special streams (#324)
# ----------------------------------------------------------------------


def test_logfile_special_streams_validate_in_global_and_local_mode(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    for value in ("-", "/dev/stdout", "/dev/stderr"):
        config_path = tmp_path / "snapback.conf"
        config_path.write_text(
            f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{source}'\nlogfile {value}\n"
        )
        config = Config.load(str(config_path))
        assert config.logfile == value

    project = tmp_path / "proj"
    project.mkdir()
    (project / ".snapshotrc").write_text(
        "DIRS='.'\nTARGETBASE='./.snapshots'\nlogfile -\n"
    )
    monkeypatch.chdir(project)
    assert Config.load().logfile == "-"


def test_logfile_dev_stdout_does_not_duplicate_lines(capsys):
    configure_logging("/dev/stdout")
    try:
        from snapback.log import log

        log.info("hello once")
    finally:
        reset_logging()
    out = capsys.readouterr().out
    assert out == "hello once\n"


def test_logfile_dash_does_not_duplicate_lines(capsys):
    configure_logging("-")
    try:
        from snapback.log import log

        log.info("dash line")
    finally:
        reset_logging()
    assert capsys.readouterr().out == "dash line\n"


def test_logger_skips_file_write_when_logfile_is_stream_target(tmp_path):
    log_path = tmp_path / "same.log"
    log_path.write_text("existing\n")
    logger = Logger(log_file=str(log_path))
    with log_path.open("a") as stream:
        logger._write_file("should skip", stream)
    assert log_path.read_text() == "existing\n"


# ----------------------------------------------------------------------
# filter_file (#16)
# ----------------------------------------------------------------------


def test_filter_file_command_and_merge(tmp_path, real_rsync):
    source = tmp_path / "source"
    source.mkdir()
    (source / "keep.log").write_text("keep")
    (source / "drop.log").write_text("drop")
    (source / "app.txt").write_text("app")

    filter_file = tmp_path / "snapback.filter"
    filter_file.write_text("+ keep.log\n- *.log\n")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"DIRS='{source}'\n"
        f"filter_file {filter_file}\n"
    )
    config = Config.load(str(config_path))
    assert config.filter_files == [str(filter_file)]

    cmd = BackupManager(config).build_rsync_command(str(source), tmp_path / "target")
    assert f"--filter=merge {filter_file}" in cmd

    BackupManager(config).hourly_backup()
    snap = tmp_path / "snapshots" / "hour-0" / "source"
    assert (snap / "keep.log").exists()
    assert (snap / "app.txt").exists()
    assert not (snap / "drop.log").exists()


def test_filter_file_multiple_and_include_conf(tmp_path):
    f1 = tmp_path / "one.filter"
    f2 = tmp_path / "two.filter"
    source = tmp_path / "source"
    source.mkdir()
    base = tmp_path / "base.conf"
    base.write_text(f"filter_file {f2}\n")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\n"
        f"DIRS='{source}'\n"
        f"filter_file {f1}\n"
        f"include_conf {base}\n"
    )
    config = Config.load(str(config_path))
    assert config.filter_files == [str(f1), str(f2)]


# ----------------------------------------------------------------------
# postexec_after_lazy_delete (#99)
# ----------------------------------------------------------------------


def _delete_probe_script(tmp_path: Path, base: Path, out: Path) -> Path:
    return _script(
        tmp_path / "post.sh",
        f'if ls "{base}"/_delete.* >/dev/null 2>&1; then echo yes > "{out}"; '
        f'else echo no > "{out}"; fi\n',
    )


def _run_lazy_case(tmp_path: Path, flag: str) -> str:
    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("data")
    base = tmp_path / "snapshots"
    out = tmp_path / "probe.out"
    post = _delete_probe_script(tmp_path, base, out)
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{base}'\n"
        "use_lazy_deletes 1\nretain hour 2\nretain day 2\n"
        f"cmd_postexec {post}\n{flag}"
    )
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    (base / "hour-1" / "marker").write_text("oldest")
    BackupManager(config).hourly_backup()
    return out.read_text().strip()


def test_postexec_runs_before_lazy_delete_by_default(tmp_path):
    assert _run_lazy_case(tmp_path, "") == "yes"


def test_postexec_after_lazy_delete_flag(tmp_path):
    assert _run_lazy_case(tmp_path, "postexec_after_lazy_delete 1\n") == "no"


def test_postexec_after_lazy_delete_config_default_false(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snaps'}'\nDIRS='{source}'\n"
    )
    assert Config.load(str(config_path)).postexec_after_lazy_delete is False


def test_sync_postexec_ordering_with_flag(tmp_path, real_rsync):
    def _run(flag: str) -> str:
        case = tmp_path / ("case-" + ("flag" if flag else "default"))
        case.mkdir()
        source = case / "source"
        source.mkdir()
        (source / "f.txt").write_text("x")
        out = case / "probe.out"
        base = case / "snapshots"
        post = _script(
            case / "post.sh",
            f'if [ -f "{base}/.sync/source/f.txt" ]; then echo yes > "{out}"; '
            f'else echo no > "{out}"; fi\n',
        )
        config_path = case / "snapback.conf"
        config_path.write_text(
            f"DIRS='{source}'\nTARGETBASE='{base}'\nsync_first 1\n"
            f"cmd_postexec {post}\n{flag}"
        )
        BackupManager(Config.load(str(config_path))).sync()
        return out.read_text().strip()

    assert _run("") == "no"  # default: postexec before swap, .sync not yet there
    assert _run("postexec_after_lazy_delete 1\n") == "yes"  # after swap
