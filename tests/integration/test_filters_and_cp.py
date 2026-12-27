"""Integration: exclude/include precedence and cp -al vs Python fallback."""

import os
import stat
from pathlib import Path

import pytest

from snapback.backup import BackupManager
from snapback.config import Config
from snapback.snapshot import SnapshotManager

pytestmark = pytest.mark.integration


def test_exclude_include_precedence_with_real_rsync(tmp_path, real_rsync):
    source = tmp_path / "source"
    (source / "sub").mkdir(parents=True)
    (source / "app.txt").write_text("app")
    (source / "keep.log").write_text("keep")
    (source / "drop.log").write_text("drop")
    (source / "sub" / "data.txt").write_text("data")
    (source / "sub" / "skip.log").write_text("skip")

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/ exclude=skip.log\n"
        "include keep.log\n"
        "exclude *.log\n"
    )
    config = Config.load(str(config_path))
    BackupManager(config).hourly_backup()

    snap = tmp_path / "snapshots" / "hour-0" / "source"
    assert (snap / "app.txt").exists()
    assert (snap / "sub" / "data.txt").exists()
    # include precedes exclude, so keep.log survives
    assert (snap / "keep.log").exists()
    # excluded by the global *.log rule or the per-point exclude
    assert not (snap / "drop.log").exists()
    assert not (snap / "sub" / "skip.log").exists()


def _make_tree(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "file.txt").write_text("hello")
    os.chmod(root / "file.txt", 0o640)
    (root / "sub").mkdir()
    (root / "sub" / "nested.txt").write_text("nested")
    os.symlink("../file.txt", root / "sub" / "filelink")
    os.symlink("sub", root / "dirlink")
    os.link(root / "file.txt", root / "hardlink.txt")
    exe = root / "run.sh"
    exe.write_text("#!/bin/sh\necho hi\n")
    os.chmod(exe, 0o755)


def _snapshot_tree(root: Path) -> dict:
    """Describe a tree in a way that exposes symlink/hardlink/mode differences."""
    entries = {}
    inode_groups: dict[int, list[str]] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in list(dirs):
            path = current_path / name
            rel = str(path.relative_to(root))
            if path.is_symlink():
                dirs.remove(name)
                entries[rel] = ("symlink", os.readlink(path))
            else:
                entries[rel] = ("dir", None)
        for name in files:
            path = current_path / name
            rel = str(path.relative_to(root))
            if path.is_symlink():
                entries[rel] = ("symlink", os.readlink(path))
            else:
                st = path.stat()
                entries[rel] = (
                    "file",
                    path.read_text(),
                    stat.S_IMODE(st.st_mode),
                )
                inode_groups.setdefault(st.st_ino, []).append(rel)
    groups = sorted(sorted(group) for group in inode_groups.values())
    return {"entries": entries, "hardlink_groups": groups}


def test_cp_al_and_python_fallback_are_equivalent(tmp_path, real_rsync):
    source = tmp_path / "source"
    _make_tree(source)

    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"TARGETBASE='{tmp_path / 'snapshots'}'\n"
        f"backup {source} source/\n"
    )
    config = Config.load(str(config_path))

    cp_manager = SnapshotManager(config)
    py_manager = SnapshotManager(config)
    py_manager.config.cmd_cp = "none"

    dst_cp = tmp_path / "copy-cp-al"
    dst_py = tmp_path / "copy-python"
    cp_manager.create_hard_link_copy(source, dst_cp)
    py_manager.create_hard_link_copy(source, dst_py)

    tree_cp = _snapshot_tree(dst_cp)
    tree_py = _snapshot_tree(dst_py)
    assert tree_cp["entries"] == tree_py["entries"]
    assert tree_cp["hardlink_groups"] == tree_py["hardlink_groups"]
    # both are hard-link copies of the source files
    assert (dst_cp / "file.txt").stat().st_ino == (source / "file.txt").stat().st_ino
    assert (dst_py / "file.txt").stat().st_ino == (source / "file.txt").stat().st_ino
    # symlinked dirs stay symlinks in both
    assert (dst_cp / "dirlink").is_symlink()
    assert (dst_py / "dirlink").is_symlink()
