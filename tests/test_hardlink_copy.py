"""Tests for hard-link copies: symlink handling and cp -al usage."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from snapback.config import Config
from snapback.snapshot import SnapshotManager


@pytest.fixture
def custom_config(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "snapback.conf"
    config_path.write_text(
        f"DIRS='{source}'\nTARGETBASE='{tmp_path / 'snapshots'}'\n"
    )
    return Config.load(str(config_path))


def _make_tree(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "file.txt").write_text("hello")
    (root / "sub").mkdir()
    (root / "sub" / "nested.txt").write_text("nested")
    # symlink to a file and symlink to a directory
    os.symlink("../file.txt", root / "sub" / "filelink")
    os.symlink("sub", root / "dirlink")
    # hard-linked pair inside the tree
    os.link(root / "file.txt", root / "file-hardlink.txt")


def _assert_tree_preserved(src: Path, dst: Path) -> None:
    assert (dst / "file.txt").read_text() == "hello"
    assert (dst / "sub" / "nested.txt").read_text() == "nested"

    # symlinks stay symlinks with the same target
    assert (dst / "sub" / "filelink").is_symlink()
    assert os.readlink(dst / "sub" / "filelink") == os.readlink(src / "sub" / "filelink")
    assert (dst / "dirlink").is_symlink()
    assert os.readlink(dst / "dirlink") == "sub"

    # regular files are hard-linked to the source inode
    assert (dst / "file.txt").stat().st_ino == (src / "file.txt").stat().st_ino
    # intra-tree hard links are preserved
    assert (
        (dst / "file.txt").stat().st_ino
        == (dst / "file-hardlink.txt").stat().st_ino
    )


def test_python_fallback_preserves_symlinks(custom_config, tmp_path):
    """The built-in copy must not turn symlinked dirs into empty directories."""
    custom_config.cmd_cp = "none"
    manager = SnapshotManager(custom_config)
    src = tmp_path / "src-tree"
    dst = tmp_path / "dst-tree"
    _make_tree(src)

    manager.create_hard_link_copy(src, dst)

    _assert_tree_preserved(src, dst)
    assert (dst / "dirlink").is_dir()  # resolves through symlink
    assert list((dst / "dirlink").iterdir())


def test_cp_al_preserves_symlinks(custom_config, tmp_path):
    """Auto mode (cp -al) preserves symlinks and hard links."""
    manager = SnapshotManager(custom_config)
    src = tmp_path / "src-tree"
    dst = tmp_path / "dst-tree"
    _make_tree(src)

    manager.create_hard_link_copy(src, dst)

    _assert_tree_preserved(src, dst)


def test_cp_al_is_invoked_when_enabled(custom_config, tmp_path, monkeypatch):
    """The system cp is preferred when available; verify its argv."""
    custom_config.cmd_cp = "/bin/cp"
    manager = SnapshotManager(custom_config)
    src = tmp_path / "src-tree"
    dst = tmp_path / "dst-tree"
    _make_tree(src)

    calls = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):
        calls.append(list(argv))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr("snapback.snapshot.subprocess.run", recording_run)

    manager.create_hard_link_copy(src, dst)

    assert any("-a" in c and "-l" in c for c in calls)
    _assert_tree_preserved(src, dst)


def test_cp_failure_falls_back_to_python_copy(custom_config, tmp_path):
    """A failing cp does not leave a partial copy; the fallback completes it."""
    custom_config.cmd_cp = shutil.which("false") or "/usr/bin/false"
    manager = SnapshotManager(custom_config)
    src = tmp_path / "src-tree"
    dst = tmp_path / "dst-tree"
    _make_tree(src)

    manager.create_hard_link_copy(src, dst)

    _assert_tree_preserved(src, dst)


def test_existing_destination_is_replaced(custom_config, tmp_path):
    """Reusing a destination must not keep stale files from the old tree."""
    custom_config.cmd_cp = "none"
    manager = SnapshotManager(custom_config)
    src = tmp_path / "src-tree"
    dst = tmp_path / "dst-tree"
    _make_tree(src)

    dst.mkdir()
    (dst / "stale.txt").write_text("stale")

    manager.create_hard_link_copy(src, dst)

    assert not (dst / "stale.txt").exists()
    _assert_tree_preserved(src, dst)


def test_empty_placeholder_destination_is_reused(custom_config, tmp_path):
    """init-created empty placeholder slots are replaced cleanly."""
    custom_config.cmd_cp = "none"
    manager = SnapshotManager(custom_config)
    src = tmp_path / "src-tree"
    _make_tree(src)
    dst = tmp_path / "placeholder"
    dst.mkdir()

    manager.create_hard_link_copy(src, dst)

    _assert_tree_preserved(src, dst)


def test_missing_source_raises(custom_config, tmp_path):
    manager = SnapshotManager(custom_config)
    with pytest.raises(FileNotFoundError):
        manager.create_hard_link_copy(tmp_path / "nope", tmp_path / "dst")
