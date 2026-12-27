"""Integration: remote host unavailable keeps the previous snapshot."""

from pathlib import Path

import pytest

from snapback.backup import BackupManager
from snapback.config import Config
from snapback.snapshot import SnapshotManager

pytestmark = pytest.mark.integration


def _ssh_shim(shim_dir: Path, fail: bool = False) -> Path:
    shim_dir.mkdir(parents=True, exist_ok=True)
    path = shim_dir / "fakessh"
    if fail:
        path.write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$(dirname "$0")/fakessh.log"\n'
            'echo "ssh: connect to host localhost port 22: Connection refused" >&2\n'
            "exit 255\n"
        )
    else:
        path.write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$(dirname "$0")/fakessh.log"\n'
            "while [ $# -gt 0 ]; do\n"
            "  case \"$1\" in\n"
            "    -p|-i|-l|-o|-F|-J) shift 2 ;;\n"
            "    -*) shift ;;\n"
            "    *) break ;;\n"
            "  esac\n"
            "done\n"
            "shift\n"
            "exec \"$@\"\n"
        )
    path.chmod(0o755)
    return path


def test_unavailable_remote_keeps_previous_snapshot_and_lazy_delete(
    tmp_path, real_rsync, monkeypatch
):
    remote_src = tmp_path / "remote-src"
    remote_src.mkdir()
    (remote_src / "data.txt").write_text("v1-original")

    shim_dir = tmp_path / "shims"
    _ssh_shim(shim_dir, fail=False)
    monkeypatch.setenv("PATH", str(shim_dir) + ":/usr/bin:/bin")

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"cmd_ssh {shim_dir / 'fakessh'}\n"
        f"backup user@localhost:{remote_src} host/data/\n"
        "retain hour 3\nretain day 2\n"
        "use_lazy_deletes 1\n"
    )
    config = Config.load(str(config_path))
    SnapshotManager(config).init_snapshots()
    manager = BackupManager(config)
    base = tmp_path / "snapshots"

    manager.hourly_backup()
    assert manager.failures == []
    assert (base / "hour-0" / "host" / "data" / "data.txt").read_text() == "v1-original"

    # Remote goes down and the source changes (if it were reachable)
    _ssh_shim(shim_dir, fail=True)
    (remote_src / "data.txt").write_text("v2-never-copied")
    manager.hourly_backup()

    assert manager.failures, "failed remote sync must be reported"
    # previous snapshot is preserved (rotated to hour-1)
    assert (base / "hour-1" / "host" / "data" / "data.txt").read_text() == "v1-original"
    # link_dest (default): the failed point is absent from the new slot; the
    # next successful run re-syncs it from scratch (documented link_dest caveat)
    assert not (base / "hour-0" / "host" / "data" / "data.txt").exists()
    # lazy-deleted oldest slot is kept because the run failed
    assert list(base.glob("_delete.*"))

    # Host recovers: next successful run cleans up deferred deletes
    _ssh_shim(shim_dir, fail=False)
    manager.hourly_backup()
    assert manager.failures == []
    assert (base / "hour-0" / "host" / "data" / "data.txt").read_text() == "v2-never-copied"
    assert not list(base.glob("_delete.*"))
