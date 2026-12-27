"""Tests for remote/SSH backup points, one_fs and --numeric-ids."""

import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from snapback.backup import BackupManager
from snapback.cli import cmd_configtest
from snapback.config import Config, is_remote_source
from snapback.recovery import RecoveryManager


def _project(tmp_path: Path, extra: str = ""):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "file.txt").write_text("hello")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n{extra}"
    )
    return config_path, source


def _ssh_shim(shim_dir: Path) -> Path:
    """A fake ssh that runs the remote command locally on this machine."""
    shim_dir.mkdir(parents=True, exist_ok=True)
    path = shim_dir / "fakessh"
    path.write_text(
        """#!/bin/sh
# Record each argument on its own line for assertions
for arg in "$@"; do
  printf 'ARG=<%s>\\n' "$arg" >> "$(dirname "$0")/fakessh.log"
done
# Skip options, then the host argument, then exec the remote command locally.
while [ $# -gt 0 ]; do
  case "$1" in
    -p|-i|-l|-o|-F|-J) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
shift
exec "$@"
"""
    )
    path.chmod(0o755)
    return path


def test_remote_source_detection():
    assert is_remote_source("user@host:/path")
    assert is_remote_source("host:/path")
    assert is_remote_source("host:relative/path")
    assert is_remote_source("host::module")
    assert is_remote_source("rsync://example.com/pub/")
    assert not is_remote_source("/local/path")
    assert not is_remote_source("./local:with:colon")
    assert not is_remote_source("../parent/path")
    assert not is_remote_source("relative/path")
    assert not is_remote_source("/abs/path:with:colon")


def test_remote_backup_point_parses_and_builds_ssh_command(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "cmd_ssh /usr/bin/ssh\n"
        "ssh_args -p 2222 -i /root/.ssh/backup\n"
        f"backup root@files.example.com:/etc/ files.example.com/etc/\n"
    )
    config = Config.load(str(config_path))
    points = config.iter_sources()
    assert len(points) == 1
    assert points[0].source == "root@files.example.com:/etc/"
    assert points[0].dest == "files.example.com/etc"
    assert config.has_remote_points

    manager = BackupManager(config)
    cmd = manager.build_rsync_command(points[0].source, tmp_path / "target")
    assert "-e" in cmd
    ssh = cmd[cmd.index("-e") + 1]
    assert ssh.startswith("/usr/bin/ssh")
    assert "-p 2222" in ssh
    assert "-i /root/.ssh/backup" in ssh
    assert "--numeric-ids" in cmd
    assert "root@files.example.com:/etc/" in cmd


def test_local_points_have_no_ssh_and_keep_numeric_ids(tmp_path):
    config_path, source = _project(tmp_path)
    config = Config.load(str(config_path))
    cmd = BackupManager(config).build_rsync_command(str(source), tmp_path / "target")
    assert "-e" not in cmd
    assert "--numeric-ids" in cmd
    assert "-x" not in cmd


def test_one_fs_adds_dash_x(tmp_path):
    config_path, source = _project(tmp_path, "one_fs 1\n")
    config = Config.load(str(config_path))
    cmd = BackupManager(config).build_rsync_command(str(source), tmp_path / "target")
    assert "-x" in cmd


def test_remote_requires_explicit_destination(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "backup host.example.com:/data exclude=*.tmp\n"
    )
    with pytest.raises(ValueError, match="explicit destination"):
        Config.load(str(config_path))


def test_remote_in_dirs_is_rejected(tmp_path):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\nDIRS='host.example.com:/data'\n"
    )
    with pytest.raises(ValueError, match="backup <source> <dest>"):
        Config.load(str(config_path))


def test_remote_rejected_in_local_mode(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".snapshotrc").write_text(
        "TARGETBASE='./.snapshots'\n"
        "backup . project/\n"
        "backup root@host:/etc/ etc/\n"
    )
    monkeypatch.chdir(project)
    with pytest.raises(ValueError, match="not allowed in project-local"):
        Config.load()


def test_remote_backup_end_to_end_with_fake_ssh(tmp_path, real_rsync, monkeypatch):
    source = tmp_path / "remote-source"
    source.mkdir()
    (source / "remote.txt").write_text("remote-data")
    shim_dir = tmp_path / "shims"
    _ssh_shim(shim_dir)
    monkeypatch.setenv("PATH", str(shim_dir) + ":" + "/usr/bin:/bin")

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"cmd_ssh {shim_dir / 'fakessh'}\n"
        f"backup user@localhost:{source} host/etc/\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup()

    assert manager.failures == []
    snap = tmp_path / "snapshots" / "hour-0" / "host" / "etc" / "remote.txt"
    assert snap.read_text() == "remote-data"
    log = shim_dir / "fakessh.log"
    assert log.exists() and "localhost" in log.read_text()


def test_recover_skips_remote_points_with_warning(tmp_path, capsys):
    local = tmp_path / "local"
    local.mkdir()
    (local / "file.txt").write_text("v1")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {local} local/\n"
        "backup root@host:/etc/ remote-etc/\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()
    assert not BackupManager(config).failures

    (local / "file.txt").unlink()
    RecoveryManager(config).recover("hour-0")

    assert (local / "file.txt").read_text() == "v1"
    assert "skipping remote backup point" in capsys.readouterr().out


def test_configtest_checks_ssh_binary(tmp_path, capsys, monkeypatch):
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        "cmd_ssh /nonexistent/ssh\n"
        "backup root@host:/etc/ host/etc/\n"
    )
    args = MagicMock()
    args.config = str(config_path)
    assert cmd_configtest(args) == 1
    assert "ssh binary not found" in capsys.readouterr().err


def test_configtest_accepts_existing_ssh(tmp_path, capsys):
    ssh = shutil.which("ssh") or "/usr/bin/ssh"
    if not Path(ssh).exists():
        pytest.skip("no ssh binary")
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"cmd_ssh {ssh}\n"
        "backup root@host:/etc/ host/etc/\n"
    )
    args = MagicMock()
    args.config = str(config_path)
    assert cmd_configtest(args) == 0


def test_ssh_args_with_spaces_are_preserved(tmp_path, real_rsync, monkeypatch):
    """Regression for rsnapshot #258: quoted ssh_args reach ssh as one argument."""
    source = tmp_path / "remote-source"
    source.mkdir()
    (source / "f.txt").write_text("data")
    shim_dir = tmp_path / "shims"
    _ssh_shim(shim_dir)
    monkeypatch.setenv("PATH", str(shim_dir) + ":/usr/bin:/bin")

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"cmd_ssh {shim_dir / 'fakessh'}\n"
        'ssh_args -p 22 -o "ProxyCommand=ssh -W %h:%p jump"\n'
        f"backup user@localhost:{source} host/src/\n"
    )
    config = Config.load(str(config_path))
    assert config.ssh_args_list == [
        "-p",
        "22",
        "-o",
        "ProxyCommand=ssh -W %h:%p jump",
    ]

    manager = BackupManager(config)
    cmd = manager.build_rsync_command("user@localhost:/data", tmp_path / "target")
    assert "-e" in cmd
    assert "'ProxyCommand=ssh -W %h:%p jump'" in cmd[cmd.index("-e") + 1]

    manager.hourly_backup()
    assert manager.failures == []
    log_text = (shim_dir / "fakessh.log").read_text()
    assert "ARG=<ProxyCommand=ssh -W %h:%p jump>" in log_text
