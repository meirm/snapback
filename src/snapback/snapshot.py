"""Snapshot management for snapback.

This module handles the creation, rotation, and initialization of snapshots.

Rotation follows rsnapshot's model: intervals are an ordered list from most
frequent to least frequent (see ``Config.intervals``). Every interval keeps
``retain`` numbered slots (``hour-0`` .. ``hour-23``). Rotating an interval:

1. removes (or, with ``use_lazy_deletes``, moves aside) the oldest slot,
2. shifts the remaining slots up by one,
3. for intervals other than the most frequent one, moves the oldest slot of the
   previous interval into slot 0 — this is the only cross-tier promotion.

The most frequent interval's slot 0 is (re)created from slot 1 with hard links
by the backup operation, then updated with rsync.
"""

import errno
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from .config import Config
from .log import log
from .utils import safe_rmtree

# CLI command names map onto the default interval names.
BUILTIN_INTERVAL_ALIASES = {
    "hourly": "hour",
    "daily": "day",
    "weekly": "week",
    "monthly": "month",
}


class SnapshotManager:
    """Manages snapshot operations including rotation and initialization."""

    def __init__(self, config: Config):
        """Initialize the snapshot manager.

        Args:
            config: Configuration object with snapshot settings
        """
        self.config = config
        self.base_dir = Path(config.target_base)
        self.pending_deletes: list[Path] = []

    @property
    def workspace_root(self) -> Optional[Path]:
        """Get workspace root in local mode.

        Returns:
            Workspace root path if in local mode, None otherwise
        """
        if self.config.is_local and self.config.config_path:
            return Path(self.config.config_path).parent.resolve()
        return None

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    def init_snapshots(self) -> None:
        """Initialize the complete snapshot directory structure.

        Creates ``<interval>-0`` through ``<interval>-(retain-1)`` for every
        configured interval. Default intervals are hour (24), day (8),
        week (5), month (13).
        """
        self.base_dir.mkdir(parents=True, exist_ok=True)

        for name, retain in self.config.intervals:
            for index in range(retain):
                (self.base_dir / f"{name}-{index}").mkdir(exist_ok=True)

    # ------------------------------------------------------------------
    # Hard-link copies
    # ------------------------------------------------------------------

    def _copy_fallback_allowed(self) -> bool:
        """True when ``cmd_cp copy`` explicitly allows full file copies."""
        return str(self.config.cmd_cp or "").strip().lower() == "copy"

    def _cp_al_argv(self, src: Path, dst: Path) -> Optional[list[str]]:
        """Return the ``cp -al`` command if it is enabled and available."""
        if self.config.cmd_cp is not None:
            cmd_cp = self.config.cmd_cp
            if str(cmd_cp).lower() in ("none", "no", "off", "false", "", "copy"):
                return None
            cp_path = cmd_cp
        else:
            cp_path = shutil.which("cp")
            if not cp_path:
                return None
        return [cp_path, "-a", "-l", str(src), str(dst)]

    def create_hard_link_copy(self, src: Path, dst: Path) -> None:
        """Create a hard-link copy of a directory tree.

        Equivalent to ``cp -al src dst``. Uses the system ``cp`` when available
        (it handles symlinks, sparse files and special files correctly) and
        falls back to a Python implementation that preserves symlinks as
        symlinks.

        Args:
            src: Source directory path
            dst: Destination directory path

        Raises:
            FileNotFoundError: If the source directory does not exist
        """
        if not src.exists():
            raise FileNotFoundError(f"Source directory does not exist: {src}")

        # Prepare destination: an empty placeholder (from init) is removed so
        # that `cp -al src dst` creates dst as a copy of src.
        if dst.exists():
            if dst.is_dir() and not any(dst.iterdir()):
                dst.rmdir()
            else:
                log.warning(f"Warning: replacing existing destination: {dst}")
                if dst.is_dir():
                    safe_rmtree(dst, self.workspace_root)
                else:
                    dst.unlink()

        dst.parent.mkdir(parents=True, exist_ok=True)

        argv = self._cp_al_argv(src, dst)
        if argv:
            try:
                result = subprocess.run(argv, capture_output=True, text=True)
                failure = (
                    result.stderr.strip() or f"exit code {result.returncode}"
                ) if result.returncode != 0 else ""
            except OSError as e:
                result = None
                failure = str(e)
            if result is not None and result.returncode == 0 and dst.exists():
                return
            log.warning(
                f"Warning: cp -al failed for {src}, falling back to built-in copy: {failure}"
            )
            if dst.exists():
                # Remove a partial copy before falling back
                if dst.is_dir():
                    safe_rmtree(dst, self.workspace_root)
                else:
                    dst.unlink()

        self._hardlink_copy_python(src, dst)

    def _hardlink_copy_python(self, src: Path, dst: Path) -> None:
        """Hard-link copy that preserves symlinks and directory metadata."""
        dst.mkdir(parents=True, exist_ok=True)
        dirs_to_fix: list[tuple[Path, Path]] = [(src, dst)]

        for root, dirs, files in os.walk(src, followlinks=False):
            src_root = Path(root)
            rel_path = src_root.relative_to(src)
            dst_root = dst / rel_path if str(rel_path) != "." else dst

            # Symlinked directories are listed in `dirs` but not descended into:
            # recreate them as symlinks instead of empty directories.
            for dir_name in list(dirs):
                src_dir = src_root / dir_name
                dst_dir = dst_root / dir_name
                if src_dir.is_symlink():
                    link_target = os.readlink(src_dir)
                    if dst_dir.is_symlink() or dst_dir.exists():
                        dst_dir.unlink()
                    os.symlink(link_target, dst_dir)
                    dirs.remove(dir_name)
                    continue
                dst_dir.mkdir(exist_ok=True)
                dirs_to_fix.append((src_dir, dst_dir))

            for file_name in files:
                src_file = src_root / file_name
                dst_file = dst_root / file_name
                self._copy_entry(src_file, dst_file)

        # Directory metadata (mode/times) is applied last, deepest first.
        for src_dir, dst_dir in reversed(dirs_to_fix):
            try:
                if not src_dir.is_symlink():
                    shutil.copystat(src_dir, dst_dir, follow_symlinks=False)
            except OSError:
                pass

    def _copy_entry(self, src_file: Path, dst_file: Path) -> None:
        """Recreate a single entry: symlink as symlink, everything else hard-linked."""
        if dst_file.is_symlink() or dst_file.exists():
            dst_file.unlink()

        if src_file.is_symlink():
            os.symlink(os.readlink(src_file), dst_file)
            try:
                shutil.copystat(src_file, dst_file, follow_symlinks=False)
            except OSError:
                pass
            return

        try:
            os.link(src_file, dst_file, follow_symlinks=False)
        except OSError as e:
            link_impossible = e.errno in (
                errno.EPERM,
                errno.ENOTSUP,
                errno.EOPNOTSUPP,
                errno.EXDEV,
                errno.EMLINK,
            )
            if link_impossible and not self._copy_fallback_allowed():
                raise OSError(
                    e.errno,
                    f"cannot hard link {src_file} -> {dst_file}: {e.strerror}. "
                    f"The snapshot filesystem must support hard links; move TARGETBASE "
                    f"to such a filesystem, or set 'cmd_cp copy' to allow full file "
                    f"copies (no space savings).",
                ) from e
            log.warning(f"Warning: Could not hard link {src_file}, copying instead: {e}")
            shutil.copy2(src_file, dst_file, follow_symlinks=False)

    # ------------------------------------------------------------------
    # Rotation
    # ------------------------------------------------------------------

    def resolve_interval(self, interval: str) -> str:
        """Resolve an interval name or CLI alias to a configured interval name.

        Raises:
            ValueError: If the interval is not configured.
        """
        names = self.config.interval_names
        if interval in names:
            return interval
        alias = BUILTIN_INTERVAL_ALIASES.get(interval)
        if alias and alias in names:
            return alias
        raise ValueError(
            f"Interval '{interval}' is not configured. Configured intervals: "
            f"{', '.join(names)} (use 'retain <name> <count>' in the config file)"
        )

    def _slot(self, interval: str, index: int) -> Path:
        return self.base_dir / f"{interval}-{index}"

    def _retire_oldest(self, interval: str, index: int, dry_run: bool) -> None:
        """Delete (or move aside for lazy deletion) the oldest snapshot slot."""
        oldest = self._slot(interval, index)
        if not oldest.exists():
            return

        if dry_run:
            if self.config.use_lazy_deletes:
                log.info(f"DRY RUN: Would move aside {oldest} for lazy deletion")
            else:
                log.info(f"DRY RUN: Would delete {oldest}")
            return

        if self.config.use_lazy_deletes:
            aside = self.base_dir / f"_delete.{os.getpid()}.{interval}-{index}"
            if aside.exists():
                safe_rmtree(aside, self.workspace_root)
            oldest.rename(aside)
            self.pending_deletes.append(aside)
            log.info(f"Moved aside for deferred deletion: {aside}")
        else:
            safe_rmtree(oldest, self.workspace_root)

    def rotate_interval(self, interval: str, dry_run: bool = False) -> None:
        """Rotate a single interval.

        Removes the oldest slot, shifts every remaining slot up by one, and — for
        intervals that are not the most frequent — promotes the oldest slot of
        the previous interval into slot 0.

        Args:
            interval: Interval name (e.g. ``hour``, ``day`` or a custom name).
            dry_run: If True, only print what would be done.

        Raises:
            ValueError: If the interval is not configured.
        """
        name = self.resolve_interval(interval)
        names = self.config.interval_names
        index = names.index(name)
        retain = self.config.retain_for(name)
        max_index = retain - 1

        # Higher intervals promote the oldest slot of the previous interval. If
        # that slot is missing (e.g. `daily` run twice without a new `hourly`),
        # rotating would retire the oldest slot here and leave slot 0 empty —
        # eroding history without adding data (rsnapshot issue #141).
        if index > 0:
            prev_name = names[index - 1]
            prev_retain = self.config.retain_for(prev_name)
            promote_from = self._slot(prev_name, prev_retain - 1)
            # ``init`` pre-creates empty placeholder slots, so "missing" means
            # absent or empty, not just a missing directory.
            has_source = promote_from.is_dir() and any(promote_from.iterdir())
            if not has_source and not self.config.rotate_empty_intervals:
                reason = (
                    f"nothing to promote from {promote_from} (missing or empty); "
                    f"skipping rotation of '{name}' (run the '{prev_name}' interval "
                    f"first). Set 'rotate_empty_intervals 1' to rotate anyway."
                )
                if dry_run:
                    log.info(f"DRY RUN: Would skip rotation: {reason}")
                else:
                    log.warning(f"Warning: {reason}")
                return

        if dry_run:
            log.info(f"DRY RUN: Would rotate interval '{name}' ({retain} slots)")

        # 1. Oldest slot: delete or move aside
        self._retire_oldest(name, max_index, dry_run)

        # 2. Shift slots up: max-1 -> max, ..., 0 -> 1
        if max_index > 0:
            for slot in range(max_index - 1, -1, -1):
                src = self._slot(name, slot)
                dst = self._slot(name, slot + 1)
                if not src.exists():
                    continue
                if dry_run:
                    log.info(f"  {src} -> {dst}")
                    continue
                if dst.exists():
                    if dst.is_dir() and not any(dst.iterdir()):
                        dst.rmdir()
                    else:
                        safe_rmtree(dst, self.workspace_root)
                src.rename(dst)

        # 3. Promote the oldest slot of the previous (more frequent) interval
        if index > 0:
            prev_name = names[index - 1]
            prev_retain = self.config.retain_for(prev_name)
            promote_from = self._slot(prev_name, prev_retain - 1)
            promote_to = self._slot(name, 0)
            if promote_from.exists():
                if dry_run:
                    log.info(f"  {promote_from} -> {promote_to}")
                else:
                    if promote_to.exists():
                        if promote_to.is_dir() and not any(promote_to.iterdir()):
                            promote_to.rmdir()
                        else:
                            safe_rmtree(promote_to, self.workspace_root)
                    promote_from.rename(promote_to)

    def rotate(self, interval: str, dry_run: bool = False) -> None:
        """Alias for :meth:`rotate_interval`."""
        self.rotate_interval(interval, dry_run=dry_run)

    def cleanup_deleted(self, dry_run: bool = False) -> None:
        """Remove snapshots that were moved aside by lazy deletion."""
        pending = list(self.pending_deletes)
        self.pending_deletes.clear()
        for path in pending:
            if not path.exists():
                continue
            if dry_run:
                log.info(f"DRY RUN: Would delete {path}")
                continue
            log.info(f"Deleting deferred snapshot: {path}")
            safe_rmtree(path, self.workspace_root)

    def cleanup_stale_deletes(self, dry_run: bool = False) -> list[Path]:
        """Remove leftover ``_delete.*`` directories from earlier runs.

        Only call this after a successful backup, otherwise a failed run's
        preserved oldest snapshot would be destroyed.
        """
        removed: list[Path] = []
        if not self.base_dir.exists():
            return removed
        for item in self.base_dir.iterdir():
            if item.is_dir() and (
                item.name.startswith("_delete.") or item.name in (".sync.new", ".sync.old")
            ):
                removed.append(item)
                if dry_run:
                    log.info(f"DRY RUN: Would delete stale deferred snapshot {item}")
                else:
                    log.info(f"Deleting stale deferred snapshot: {item}")
                    safe_rmtree(item, self.workspace_root)
        return removed

    # Backwards-compatible tier wrappers
    def rotate_hourly(self, dry_run: bool = False) -> None:
        """Rotate the hourly snapshots."""
        self.rotate_interval("hour", dry_run=dry_run)

    def rotate_daily(self, dry_run: bool = False) -> None:
        """Rotate the daily snapshots and promote the oldest hourly one."""
        self.rotate_interval("day", dry_run=dry_run)

    def rotate_weekly(self, dry_run: bool = False) -> None:
        """Rotate the weekly snapshots and promote the oldest daily one."""
        self.rotate_interval("week", dry_run=dry_run)

    def rotate_monthly(self, dry_run: bool = False) -> None:
        """Rotate the monthly snapshots and promote the oldest weekly one."""
        self.rotate_interval("month", dry_run=dry_run)

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    def snapshot_exists(self, snapshot_name: str) -> bool:
        """Check if a snapshot exists."""
        return (self.base_dir / snapshot_name).exists()

    def get_snapshot_path(self, snapshot_name: str) -> Path:
        """Get the full path to a snapshot."""
        return self.base_dir / snapshot_name

    @staticmethod
    def _has_content(snapshot_path: Path) -> bool:
        """Return True if the snapshot directory holds at least one file.

        ``init`` pre-creates the whole rotation skeleton, so most directories are
        empty placeholders. Checking for content has to look inside subdirectories,
        but stops at the first file found.
        """
        try:
            return any(item.is_file() for item in snapshot_path.rglob("*"))
        except OSError:
            return False

    def list_snapshots(self, include_empty: bool = True) -> list[str]:
        """List available rotation snapshots.

        Args:
            include_empty: When False, skip the empty placeholder directories that
                ``init`` creates, leaving only snapshots that hold data.

        Returns:
            List of snapshot names (e.g., ['hour-0', 'hour-1', ...])
        """
        if not self.base_dir.exists():
            return []

        snapshots = []
        for item in self.base_dir.iterdir():
            if item.is_dir() and self.config.is_interval_snapshot(item.name):
                if not include_empty and not self._has_content(item):
                    continue
                snapshots.append(item.name)

        return sorted(snapshots)

    def list_deferred_deletes(self) -> list[Path]:
        """List leftover lazy-delete directories."""
        if not self.base_dir.exists():
            return []
        return sorted(
            item
            for item in self.base_dir.iterdir()
            if item.is_dir() and item.name.startswith("_delete.")
        )
