"""Tests for the rsnapshot configuration compatibility shim."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_configtest
from snapback.config import BackupPoint, Config


def _rsnapshot_conf(tmp_path: Path, extra: str = "") -> Path:
    snapshots = tmp_path / "snapshots"
    logfile = tmp_path / "snapback.log"
    lockfile = tmp_path / "snapback.lock"
    excludes = tmp_path / "excludes.txt"
    config_path = tmp_path / "rsnapshot.conf"
    config_path.write_text(
        "config_version\t1.2\n"
        f"snapshot_root\t{snapshots}/\n"
        "\n"
        "cmd_cp\t/bin/cp\n"
        "cmd_rsync\t/usr/bin/rsync\n"
        "cmd_ssh\t/usr/bin/ssh\n"
        "cmd_rm\t/bin/rm\n"
        "cmd_logger\t/usr/bin/logger\n"
        "cmd_du\t/usr/bin/du\n"
        "cmd_rsnapshot_diff\t/usr/local/bin/rsnapshot-diff\n"
        "\n"
        "retain\talpha\t6\n"
        "retain\tbeta\t7\n"
        "retain\tgamma\t4\n"
        "\n"
        "verbose\t2\n"
        "loglevel\t3\n"
        f"logfile\t{logfile}\n"
        f"lockfile\t{lockfile}\n"
        f"exclude_file\t{excludes}\n"
        "rsync_short_args\t-a\n"
        "rsync_long_args\t--numeric-ids --relative\n"
        "ssh_args\t-p 22\n"
        "use_lazy_deletes\t1\n"
        "link_dest\t0\n"
        "sync_first\t0\n"
        "no_create_root\t1\n"
        "\n"
        "backup\t/etc/\tlocalhost/\n"
        "backup\t/home/\tlocalhost/\texclude=cache,exclude=*.tmp\n"
        "backup\troot@example.com:/etc/\texample.com/etc/\t+rsync_long_args=--bwlimit=16\n"
        "backup_script\t/usr/local/bin/backup_mysql.sh\tmysql_backup/\trequired\n"
        "backup_exec\t/bin/true\toptional\n"
        f"{extra}"
    )
    return config_path


def test_rsnapshot_config_loads(tmp_path):
    config_path = _rsnapshot_conf(tmp_path)
    config = Config.load(str(config_path))

    assert config.target_base == str(tmp_path / "snapshots")
    assert config.intervals == [("alpha", 6), ("beta", 7), ("gamma", 4)]
    assert config.cmd_cp == "/bin/cp"
    assert config.cmd_rsync == "/usr/bin/rsync"
    assert config.cmd_ssh == "/usr/bin/ssh"
    assert config.ssh_args == "-p 22"
    assert config.verbose == 2
    assert config.loglevel == 3
    assert config.logfile == str(tmp_path / "snapback.log")
    assert config.lockfile == str(tmp_path / "snapback.lock")
    assert config.exclude_files == [str(tmp_path / "excludes.txt")]
    assert config.rsync_short_args == "-a"
    assert config.rsync_long_args == "--numeric-ids --relative"
    assert config.relative_mode is True
    assert config.use_lazy_deletes is True
    assert config.link_dest is False
    assert config.sync_first is False

    points = config.iter_sources()
    assert [p.source for p in points] == [
        "/etc/",
        "/home/",
        "root@example.com:/etc/",
    ]
    # rsnapshot's --relative layout allows several sources to share a destination
    assert points[0].dest == "localhost"
    assert points[1].dest == "localhost"
    assert points[1].excludes == ["cache", "*.tmp"]
    assert "--bwlimit=16" in points[2].rsync_args
    assert config.has_remote_points

    scripts = config.exec_points
    assert len(scripts) == 2
    assert scripts[0].kind == "script"
    assert scripts[0].dest == "mysql_backup"
    assert scripts[0].is_required
    assert scripts[1].kind == "exec"
    assert scripts[1].importance == "optional"

    notes = "\n".join(config.compat_notes)
    assert "config_version 1.2" in notes
    assert "cmd_rm" in notes
    assert "cmd_logger" in notes
    assert "cmd_du" in notes
    assert "no_create_root" in notes


def test_rsnapshot_configtest_succeeds_and_reports_notes(tmp_path, capsys):
    config_path = _rsnapshot_conf(tmp_path)
    args = MagicMock()
    args.config = str(config_path)

    assert cmd_configtest(args) == 0
    out = capsys.readouterr().out
    assert "Configuration OK" in out
    assert "note:" in out
    assert "cmd_rm" in out


def test_rsync_args_directives_reach_command(tmp_path):
    config_path = _rsnapshot_conf(tmp_path)
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    cmd = manager.build_rsync_command("/etc/", tmp_path / "target")
    assert "-a" in cmd
    assert "--relative" in cmd
    assert "--numeric-ids" in cmd
    # remote point gets -e ssh
    remote_cmd = manager.build_rsync_command(
        "root@example.com:/etc/", tmp_path / "target"
    )
    assert "-e" in remote_cmd


def test_continuation_lines(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "DIRS='/tmp'\n"
        "rsync_long_args --numeric-ids\n"
        "    --relative --delete-excluded\n"
    )
    config = Config.load(str(config_path))
    assert config.rsync_long_args == "--numeric-ids --relative --delete-excluded"
    assert config.relative_mode is True


def test_comma_option_parsing(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} dest/ exclude=a,b exclude=c,exclude=d,include=keep.txt\n"
    )
    config = Config.load(str(config_path))
    point = config.iter_sources()[0]
    assert point.excludes == ["a", "b", "c", "d"]
    assert point.includes == ["keep.txt"]

    # rsnapshot form with repeated keys
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} dest/ exclude=mtab,exclude=core\n"
    )
    config = Config.load(str(config_path))
    assert config.iter_sources()[0].excludes == ["mtab", "core"]


def test_per_point_rsync_option_syntax(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} dest/ +rsync_long_args=--bwlimit=16 +rsync_short_args=-v one_fs=1\n"
    )
    config = Config.load(str(config_path))
    point = config.iter_sources()[0]
    assert "--bwlimit=16" in point.rsync_args
    assert "-v" in point.rsync_args
    assert "-x" in point.rsync_args


def test_relative_mode_allows_shared_destination(tmp_path):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "rsync_long_args --relative --numeric-ids\n"
        f"backup {one} host/\n"
        f"backup {two} host/\n"
    )
    config = Config.load(str(config_path))
    assert [p.dest for p in config.iter_sources()] == ["host", "host"]

    # Without --relative the same destinations still collide
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {one} host/\n"
        f"backup {two} host/\n"
    )
    with pytest.raises(ValueError, match="Destination collision"):
        Config.load(str(config_path))


def test_lvm_directives_rejected_with_clear_message(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "DIRS=/tmp\n"
        "linux_lvm_snapshotsize 2G\n"
    )
    with pytest.raises(ValueError, match="linux_lvm_\\* directives are not supported"):
        Config.load(str(config_path))


def test_unknown_directive_suggests_nearest(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "DIRS=/tmp\n"
        "retyn hour 3\n"
    )
    with pytest.raises(ValueError, match="did you mean 'retain'"):
        Config.load(str(config_path))


def test_include_conf_merges_notes(tmp_path):
    included = tmp_path / "extra.conf"
    included.write_text("config_version 1.2\nretain hour 2\n")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "DIRS=/tmp\n"
        f"include_conf {included}\n"
    )
    config = Config.load(str(config_path))
    assert config.intervals == [("hour", 2)]
    assert any("config_version" in note for note in config.compat_notes)


def test_snapshot_root_alias(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"snapshot_root {tmp_path / 'snaps'}\n"
        "DIRS=/tmp\n"
        "retain hour 2\n"
    )
    config = Config.load(str(config_path))
    assert config.target_base == str(tmp_path / "snaps")


def test_verbose_loglevel_validation(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\nDIRS=/tmp\nverbose high\n"
    )
    with pytest.raises(ValueError, match="must be an integer"):
        Config.load(str(config_path))
