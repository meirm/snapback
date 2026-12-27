"""Integration: metadata-only source changes must not alter older snapshots.

Covers rsnapshot issue #344: with cp -al hard links, a GNU rsync -a run updates
mode/owner in place on the shared inode, corrupting previous snapshots. The
default link_dest mode avoids this because rsync copies instead of linking when
attributes differ.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from snapback.backup import BackupManager
from snapback.config import Config

pytestmark = pytest.mark.integration


def _is_gnu_rsync(rsync_bin: str) -> bool:
    out = subprocess.run([rsync_bin, "--version"], capture_output=True, text=True)
    text = (out.stdout or "") + (out.stderr or "")
    return "openrsync" not in text.lower()


def test_link_dest_default_preserves_old_snapshot_metadata(tmp_path, real_rsync):
    source = tmp_path / "source"
    source.mkdir()
    target = source / "file.txt"
    target.write_text("same-content")
    os.chmod(target, 0o640)

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n"
    )
    config = Config.load(str(config_path))
    manager = BackupManager(config)

    manager.hourly_backup()
    base = tmp_path / "snapshots"
    old_snapshot = base / "hour-0" / "source" / "file.txt"
    old_ino = old_snapshot.stat().st_ino

    # Change only the mode (content and mtime stay the same)
    os.chmod(target, 0o755)
    manager.hourly_backup()

    hour_0 = base / "hour-0" / "source" / "file.txt"
    hour_1 = base / "hour-1" / "source" / "file.txt"
    assert manager.failures == []

    # The older snapshot must keep its original permissions in every case
    assert stat.S_IMODE(hour_1.stat().st_mode) == 0o640

    if _is_gnu_rsync(real_rsync):
        # GNU rsync propagates the new mode to the new snapshot and uses a
        # separate inode (link_dest refuses to link when attributes differ)
        assert stat.S_IMODE(hour_0.stat().st_mode) == 0o755
        assert hour_0.stat().st_ino != old_ino
    else:
        # openrsync only syncs permissions on content changes; the key
        # guarantee (older snapshot untouched) still holds
        assert hour_1.stat().st_ino == old_ino
