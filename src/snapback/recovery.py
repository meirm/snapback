"""Recovery operations for snapback.

This module handles file recovery, snapshot tagging, and deletion operations.
"""

import subprocess
from pathlib import Path
from typing import Optional

from .config import Config, is_remote_source
from .log import log
from .snapshot import SnapshotManager
from .utils import (
    command_error_details,
    is_internal_snapshot_dir,
    run_command,
    safe_rmtree,
    validate_workspace_path,
)


class RecoveryManager:
    """Manages recovery and snapshot manipulation operations."""

    def __init__(self, config: Config):
        """Initialize the recovery manager.

        Args:
            config: Configuration object with snapshot settings
        """
        self.config = config
        self.snapshot_manager = SnapshotManager(config)
        self.base_dir = Path(config.target_base)

    @property
    def workspace_root(self) -> Optional[Path]:
        """Get workspace root in local mode.

        Returns:
            Workspace root path if in local mode, None otherwise
        """
        if self.config.is_local and self.config.config_path:
            return Path(self.config.config_path).parent.resolve()
        return None

    def recover(
        self,
        snapshot_name: str,
        dry_run: bool = False,
        keep_existing: bool = False,
    ) -> None:
        """Perform a full recovery from a snapshot.

        This operation restores all backed-up directories from the specified
        snapshot, overwriting current files. Paths that snapshots never contain —
        ``.git``, gitignored files and directories, the snapshot base directory and
        the local configuration file — are protected from deletion, so a recovery
        cannot destroy the repository or the project's own settings.

        Args:
            snapshot_name: Name of the snapshot to recover from (e.g., 'hour-1')
            dry_run: If True, only print what would be done
            keep_existing: If True, restore only files missing from the project
                (never delete or overwrite anything)

        Raises:
            FileNotFoundError: If the snapshot doesn't exist
            RuntimeError: If rsync fails part-way through the restore
        """
        if is_internal_snapshot_dir(snapshot_name):
            raise ValueError(f"Not a snapshot: {snapshot_name}")

        snapshot_path = self.snapshot_manager.get_snapshot_path(snapshot_name)

        if not snapshot_path.exists():
            raise FileNotFoundError(f"Snapshot does not exist: {snapshot_name}")

        # Validate snapshot path is within workspace in local mode
        # Only validate if we have a valid workspace_root (config has config_path set)
        if self.workspace_root and self.config.config_path:
            validate_workspace_path(snapshot_path, self.workspace_root, "recover")

        if dry_run:
            log.info(f"DRY RUN: Would recover from {snapshot_path}")

        # Recover each backed-up directory
        for point in self.config.iter_sources():
            if is_remote_source(point.source):
                log.warning(
                    "Warning: skipping remote backup point (restore over ssh is "
                    f"not supported): {point.source}"
                )
                continue

            source_path = Path(point.source).expanduser()
            snapshot_subdir = (
                snapshot_path / point.dest if point.dest else snapshot_path
            )

            if not snapshot_subdir.exists():
                log.warning(f"Warning: Snapshot subdirectory not found: {snapshot_subdir}")
                continue

            if dry_run:
                log.info(f"DRY RUN: Would rsync {snapshot_subdir} to {source_path}")
                continue

            # Ensure target directory exists
            source_path.parent.mkdir(parents=True, exist_ok=True)

            # Run rsync to restore files. The exclusion set keeps paths that are
            # never in a snapshot (.git, gitignored content, the snapshot base
            # directory, the local config) from being deleted by --delete.
            try:
                cmd = [self.config.cmd_rsync, "-a", "-v"]
                cmd.extend(self.config.recovery_protection(snapshot_path))
                if keep_existing:
                    cmd.append("--ignore-existing")
                else:
                    cmd.append("--delete")  # Delete files not in snapshot
                cmd.extend([f"{snapshot_subdir}/", str(source_path)])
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
                log.info(f"Recovered {source_path} from {snapshot_name}")
            except (subprocess.CalledProcessError, OSError) as e:
                details = command_error_details(e)
                detail_text = f" rsync reported: {details}" if details else ""
                raise RuntimeError(
                    f"Recovery failed for {point.source} (rsync error: {e})."
                    f"{detail_text} "
                    f"The project may be partially restored; protected paths "
                    f"(.git, ignored files, the snapshot directory, the config) were left intact."
                ) from e

    def undel(self, snapshot_name: str, dry_run: bool = False) -> None:
        """Recover only deleted files from a snapshot.

        This operation restores files that exist in the snapshot but not in
        the current directories. Existing files are not overwritten.

        Args:
            snapshot_name: Name of the snapshot to recover from (e.g., 'hour-1')
            dry_run: If True, only print what would be done

        Raises:
            FileNotFoundError: If the snapshot doesn't exist
        """
        if is_internal_snapshot_dir(snapshot_name):
            raise ValueError(f"Not a snapshot: {snapshot_name}")

        snapshot_path = self.snapshot_manager.get_snapshot_path(snapshot_name)

        if not snapshot_path.exists():
            raise FileNotFoundError(f"Snapshot does not exist: {snapshot_name}")

        # Validate snapshot path is within workspace in local mode
        # Only validate if we have a valid workspace_root (config has config_path set)
        if self.workspace_root and self.config.config_path:
            validate_workspace_path(snapshot_path, self.workspace_root, "undel")

        if dry_run:
            log.info(f"DRY RUN: Would undelete from {snapshot_path}")

        # Recover each backed-up directory
        for point in self.config.iter_sources():
            if is_remote_source(point.source):
                log.warning(
                    "Warning: skipping remote backup point (restore over ssh is "
                    f"not supported): {point.source}"
                )
                continue

            source_path = Path(point.source).expanduser()
            snapshot_subdir = (
                snapshot_path / point.dest if point.dest else snapshot_path
            )

            if not snapshot_subdir.exists():
                log.warning(f"Warning: Snapshot subdirectory not found: {snapshot_subdir}")
                continue

            if dry_run:
                log.info(
                    f"DRY RUN: Would rsync (ignore-existing) {snapshot_subdir} to {source_path}"
                )
                continue

            # Ensure target directory exists
            source_path.parent.mkdir(parents=True, exist_ok=True)

            # Run rsync with --ignore-existing to only restore deleted files
            try:
                cmd = [self.config.cmd_rsync, "-a", "-v"]
                cmd.extend(self.config.recovery_protection(snapshot_path))
                cmd.append("--ignore-existing")  # Skip files that already exist
                cmd.extend([f"{snapshot_subdir}/", str(source_path)])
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
                log.info(f"Undeleted files to {source_path} from {snapshot_name}")
            except (subprocess.CalledProcessError, OSError) as e:
                details = command_error_details(e)
                suffix = f" — {details}" if details else ""
                log.error(f"Error undeleting {point.source}: {e}{suffix}")

    def tag(self, snapshot_name: str, tag_name: str, dry_run: bool = False) -> None:
        """Create a named tag for a snapshot.

        This creates a copy of the snapshot with a custom name for preservation.

        Args:
            snapshot_name: Name of the snapshot to tag (e.g., 'hour-1')
            tag_name: Custom name for the tagged snapshot
            dry_run: If True, only print what would be done

        Raises:
            FileNotFoundError: If the snapshot doesn't exist
            FileExistsError: If the tag name already exists
        """
        if is_internal_snapshot_dir(snapshot_name):
            raise ValueError(f"Not a snapshot: {snapshot_name}")

        snapshot_path = self.snapshot_manager.get_snapshot_path(snapshot_name)
        tag_path = self.base_dir / tag_name

        if not snapshot_path.exists():
            raise FileNotFoundError(f"Snapshot does not exist: {snapshot_name}")

        if tag_path.exists():
            raise FileExistsError(f"Tag already exists: {tag_name}")

        if dry_run:
            log.info(f"DRY RUN: Would create tag {tag_name} from {snapshot_name}")
            return

        # Create hard-link copy with the tag name
        self.snapshot_manager.create_hard_link_copy(snapshot_path, tag_path)
        log.info(f"Created tag '{tag_name}' from {snapshot_name}")

    def delete_path(self, path: str, dry_run: bool = False) -> None:
        """Delete a specific path from the hour-0 snapshot.

        This is useful for removing files from backups that shouldn't be backed up.

        Args:
            path: Path to delete from hour-0 (relative or absolute)
            dry_run: If True, only print what would be done

        Raises:
            FileNotFoundError: If hour-0 doesn't exist
        """
        hour_0 = self.base_dir / "hour-0"

        if not hour_0.exists():
            raise FileNotFoundError("hour-0 snapshot does not exist")

        # Convert path to Path object and resolve
        target_path = Path(path).expanduser()

        # Find the corresponding path in hour-0
        # The path in hour-0 is: hour-0/<dest>/<relative_path>
        deleted = False
        for point in self.config.iter_sources():
            if is_remote_source(point.source):
                continue
            source_path = Path(point.source).expanduser()

            # Check if the target path is under this source directory
            try:
                rel_path = target_path.relative_to(source_path)
            except ValueError:
                # Not under this source directory
                continue

            # Find the file in hour-0
            base = hour_0 / point.dest if point.dest else hour_0
            hour_0_path = base / rel_path

            if not hour_0_path.exists():
                log.warning(f"Warning: Path not found in hour-0: {hour_0_path}")
                continue

            if dry_run:
                log.info(f"DRY RUN: Would delete {hour_0_path}")
                continue

            # Validate path is within workspace in local mode
            # Only validate if we have a valid workspace_root (config has config_path set)
            if self.workspace_root and self.config.config_path:
                validate_workspace_path(hour_0_path, self.workspace_root, "delete")

            # Delete the path
            if hour_0_path.is_dir():
                safe_rmtree(hour_0_path, self.workspace_root)
            else:
                hour_0_path.unlink()

            log.info(f"Deleted from hour-0: {hour_0_path}")
            deleted = True
            break

        if not deleted and not dry_run:
            log.warning(f"Warning: Could not find {path} in any backed-up directory")

    def list_tagged_snapshots(self) -> list[str]:
        """List all tagged snapshots.

        Returns:
            List of tag names (snapshot names that are not rotation snapshots)
        """
        if not self.base_dir.exists():
            return []

        tags = []
        for item in self.base_dir.iterdir():
            if not item.is_dir() or is_internal_snapshot_dir(item.name):
                continue
            if not self.config.is_interval_snapshot(item.name):
                tags.append(item.name)

        return sorted(tags)

    def delete_tag(self, tag_name: str, dry_run: bool = False) -> None:
        """Delete a tagged snapshot.

        Args:
            tag_name: Name of the tag to delete
            dry_run: If True, only print what would be done

        Raises:
            FileNotFoundError: If the tag doesn't exist
        """
        tag_path = self.base_dir / tag_name

        if not tag_path.exists():
            raise FileNotFoundError(f"Tag does not exist: {tag_name}")

        # Don't allow deleting standard snapshots
        if self.config.is_interval_snapshot(tag_name):
            raise ValueError(
                f"Cannot delete standard snapshot: {tag_name}. Use rotation commands instead."
            )
        if is_internal_snapshot_dir(tag_name):
            raise ValueError(f"Cannot delete internal directory: {tag_name}")

        if dry_run:
            log.info(f"DRY RUN: Would delete tag {tag_name}")
            return

        # Validate tag path is within workspace in local mode
        # Only validate if we have a valid workspace_root (config has config_path set)
        if self.workspace_root and self.config.config_path:
            validate_workspace_path(tag_path, self.workspace_root, "delete tag")

        safe_rmtree(tag_path, self.workspace_root)
        log.info(f"Deleted tag: {tag_name}")
