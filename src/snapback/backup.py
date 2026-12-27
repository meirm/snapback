"""Backup operations for snapback.

This module handles rsync-based backup operations to create snapshots.
"""

import shlex
import subprocess
from pathlib import Path
from typing import List, Optional

from .config import Config
from .log import log
from .snapshot import SnapshotManager
from .utils import run_command, validate_workspace_path


class BackupManager:
    """Manages backup operations using rsync."""

    def __init__(self, config: Config):
        """Initialize the backup manager.

        Args:
            config: Configuration object with backup settings
        """
        self.config = config
        self.snapshot_manager = SnapshotManager(config)
        self.base_dir = Path(config.target_base)
        self.failures: List[str] = []

    @property
    def workspace_root(self) -> Optional[Path]:
        """Get workspace root in local mode.

        Returns:
            Workspace root path if in local mode, None otherwise
        """
        if self.config.is_local and self.config.config_path:
            return Path(self.config.config_path).parent.resolve()
        return None

    def build_rsync_command(
        self,
        source: str,
        target: Path,
        dry_run: bool = False,
        delete: bool = False,
        ignore_existing: bool = False,
        extra_args: Optional[list[str]] = None,
    ) -> list[str]:
        """Build the rsync command line for a backup.

        Args:
            source: Source directory path
            target: Target directory path
            dry_run: Add --dry-run
            delete: Add --delete
            ignore_existing: Add --ignore-existing
            extra_args: Additional rsync arguments (e.g. per-source excludes)

        Returns:
            Argument list ready for subprocess.
        """
        cmd = [self.config.cmd_rsync, "-a", "-v"]

        if dry_run:
            cmd.append("--dry-run")
        if delete:
            cmd.append("--delete")
        if ignore_existing:
            cmd.append("--ignore-existing")

        # In project-local mode, add gitignore filtering and default exclusions.
        # The exclusion set follows the configured snapshot directory, so pointing
        # the project at a different directory never snapshots the snapshots.
        if self.config.is_local:
            cmd.extend(self.config.local_excludes)

        # Global include/exclude directives
        cmd.extend(self.config.global_filter_args)

        # Per-source filters and arguments
        if extra_args:
            cmd.extend(extra_args)

        # Add custom rsync parameters from config (quote-aware)
        if self.config.rsync_params:
            cmd.extend(shlex.split(self.config.rsync_params))

        # Add source and target
        # Ensure source ends with / to sync contents, not the directory itself
        if not source.endswith("/"):
            source = f"{source}/"

        cmd.extend([source, str(target)])
        return cmd

    def run_rsync(
        self,
        source: str,
        target: Path,
        dry_run: bool = False,
        delete: bool = False,
        ignore_existing: bool = False,
        extra_args: Optional[list[str]] = None,
    ) -> subprocess.CompletedProcess:
        """Run rsync to backup a directory, retrying on failure.

        Args:
            source: Source directory path
            target: Target directory path
            dry_run: If True, run rsync with --dry-run flag
            delete: If True, delete files in target that don't exist in source
            ignore_existing: If True, skip files that already exist in target
            extra_args: Additional rsync arguments (per-source excludes etc.)

        Returns:
            CompletedProcess object from subprocess.run

        Raises:
            subprocess.CalledProcessError: If rsync fails after all retries
        """
        # Validate source and target are within workspace in local mode
        # Only validate if we have a valid workspace_root (config has config_path set)
        if self.workspace_root and self.config.config_path:
            validate_workspace_path(Path(source), self.workspace_root, "backup source")
            validate_workspace_path(target, self.workspace_root, "backup target")

        cmd = self.build_rsync_command(
            source,
            target,
            dry_run=dry_run,
            delete=delete,
            ignore_existing=ignore_existing,
            extra_args=extra_args,
        )

        log.info(f"Running: {' '.join(cmd)}")
        result = run_command(
            cmd,
            retries=self.config.retries,
            retry_wait=self.config.retry_wait,
            capture_output=True,
            text=True,
        )

        if result.stdout:
            log.info(result.stdout.rstrip("\n"))
        if result.stderr:
            log.info(result.stderr.rstrip("\n"))

        return result

    # ------------------------------------------------------------------
    # Interval operations
    # ------------------------------------------------------------------

    def run_interval(self, interval: str, dry_run: bool = False) -> None:
        """Run the backup operation for an interval.

        For the most frequent interval this rotates the interval, hard-link
        copies slot 1 to slot 0 and rsyncs every backup point into slot 0.
        For less frequent intervals it only rotates the interval and promotes
        the oldest snapshot of the previous interval.

        Args:
            interval: Interval name (e.g. ``hour``, ``day``, or a custom name)
            dry_run: If True, only print what would be done
        """
        name = self.snapshot_manager.resolve_interval(interval)
        names = self.config.interval_names
        is_lowest = names.index(name) == 0

        self.failures = []

        if is_lowest:
            self._run_lowest_interval(name, dry_run=dry_run)
        else:
            self.snapshot_manager.rotate_interval(name, dry_run=dry_run)
            if not dry_run:
                self.snapshot_manager.cleanup_deleted()
                log.info(f"{name} rotation completed")

    def _run_lowest_interval(self, name: str, dry_run: bool = False) -> None:
        """Perform rotation + rsync for the most frequent interval."""
        slot_0 = self.base_dir / f"{name}-0"
        slot_1 = self.base_dir / f"{name}-1"

        if dry_run:
            log.info(f"DRY RUN: {name} backup")

        self.snapshot_manager.rotate_interval(name, dry_run=dry_run)

        if dry_run:
            log.info(f"DRY RUN: Would create hard-link copy: {slot_1} -> {slot_0}")
            for point in self.config.iter_sources():
                target = slot_0 / point.dest if point.dest else slot_0
                log.info(f"DRY RUN: Would rsync {point.source} to {target}")
            return

        # Create slot 0 as a hard-link copy of slot 1 (or empty on first run)
        if slot_1.exists():
            self.snapshot_manager.create_hard_link_copy(slot_1, slot_0)
        else:
            slot_0.mkdir(parents=True, exist_ok=True)

        # Run rsync for each backup point
        for point in self.config.iter_sources():
            source_path = Path(point.source).expanduser()
            if not source_path.exists():
                message = f"Warning: Source directory does not exist: {point.source}"
                log.warning(message)
                self.failures.append(message)
                continue

            # Validate source directory is within workspace in local mode
            # Only validate if we have a valid workspace_root (config has config_path set)
            if self.workspace_root and self.config.config_path:
                try:
                    validate_workspace_path(
                        source_path, self.workspace_root, "backup source directory"
                    )
                except ValueError as e:
                    log.error(f"Error: {e}")
                    self.failures.append(str(e))
                    continue

            target_subdir = slot_0 / point.dest if point.dest else slot_0
            target_subdir.mkdir(parents=True, exist_ok=True)

            try:
                self.run_rsync(
                    source=str(source_path),
                    target=target_subdir,
                    dry_run=False,
                    delete=True,  # Delete files in target that don't exist in source
                    extra_args=point.rsync_filter_args(),
                )
            except subprocess.CalledProcessError as e:
                message = f"Error backing up {point.source}: {e}"
                log.error(message)
                self.failures.append(message)
                continue

        if self.failures:
            log.error(
                f"{name} backup completed with {len(self.failures)} error(s); "
                f"oldest snapshots were not deleted"
            )
            # Keep deferred deletes so the oldest snapshot is not lost when the
            # backup failed.
            self.snapshot_manager.pending_deletes.clear()
        else:
            self.snapshot_manager.cleanup_deleted()
            self.snapshot_manager.cleanup_stale_deletes()
            log.info(f"{name} backup completed to {slot_0}")

    # Backwards-compatible entry points
    def hourly_backup(self, dry_run: bool = False) -> None:
        """Perform an hourly backup (rotate + hard-link + rsync)."""
        self.run_interval("hour", dry_run=dry_run)

    def daily_backup(self, dry_run: bool = False) -> None:
        """Rotate to daily snapshot."""
        self.run_interval("day", dry_run=dry_run)

    def weekly_backup(self, dry_run: bool = False) -> None:
        """Rotate to weekly snapshot."""
        self.run_interval("week", dry_run=dry_run)

    def monthly_backup(self, dry_run: bool = False) -> None:
        """Rotate to monthly snapshot."""
        self.run_interval("month", dry_run=dry_run)
