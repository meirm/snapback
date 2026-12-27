"""Backup operations for snapback.

This module handles rsync-based backup operations to create snapshots.
"""

import shlex
import subprocess
from pathlib import Path
from typing import List, Optional

from .config import BackupPoint, Config, ExecPoint, is_remote_source
from .log import log
from .snapshot import SnapshotManager
from .utils import command_error_details, run_command, safe_rmtree, validate_workspace_path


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
        link_dest: Optional[Path] = None,
    ) -> list[str]:
        """Build the rsync command line for a backup.

        Args:
            source: Source directory path
            target: Target directory path
            dry_run: Add --dry-run
            delete: Add --delete
            ignore_existing: Add --ignore-existing
            extra_args: Additional rsync arguments (e.g. per-source excludes)
            link_dest: Optional previous snapshot tree to hard-link unchanged
                files from (adds ``--link-dest=<path>``).

        Returns:
            Argument list ready for subprocess.
        """
        cmd = [self.config.cmd_rsync, "-a", "-v", "--numeric-ids"]

        if self.config.one_fs:
            cmd.append("-x")

        # rsnapshot-compatible rsync argument directives
        if self.config.rsync_short_args:
            cmd.extend(shlex.split(self.config.rsync_short_args))
        if self.config.rsync_long_args:
            cmd.extend(shlex.split(self.config.rsync_long_args))

        if is_remote_source(source):
            ssh_cmd = self.config.cmd_ssh
            ssh_extra = self.config.ssh_args_list
            if ssh_extra:
                ssh_cmd = " ".join([ssh_cmd, *[shlex.quote(a) for a in ssh_extra]])
            cmd.extend(["-e", ssh_cmd])

        if dry_run:
            cmd.append("--dry-run")
        if delete:
            cmd.append("--delete")
        if ignore_existing:
            cmd.append("--ignore-existing")
        if link_dest is not None:
            cmd.append(f"--link-dest={link_dest}")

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
        link_dest: Optional[Path] = None,
    ) -> subprocess.CompletedProcess:
        """Run rsync to backup a directory, retrying on failure.

        Args:
            source: Source directory path
            target: Target directory path
            dry_run: If True, run rsync with --dry-run flag
            delete: If True, delete files in target that don't exist in source
            ignore_existing: If True, skip files that already exist in target
            extra_args: Additional rsync arguments (per-source excludes etc.)
            link_dest: Optional previous snapshot tree for --link-dest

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
            link_dest=link_dest,
        )

        log.debug(f"rsync command: {' '.join(cmd)}", 2)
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

        log.debug(
            f"Resolved interval {interval!r} -> {name!r} "
            f"(retain={self.config.retain_for(name)}, "
            f"sync_first={self.config.sync_first}, "
            f"link_dest={self.config.link_dest})",
            1,
        )
        self.failures = []

        if is_lowest:
            self._run_lowest_interval(name, dry_run=dry_run)
        else:
            self.snapshot_manager.rotate_interval(name, dry_run=dry_run)
            if not dry_run:
                self.snapshot_manager.cleanup_deleted()
                log.info(f"{name} rotation completed")

    # ------------------------------------------------------------------
    # Hooks and script/exec backup points
    # ------------------------------------------------------------------

    def _run_hook_command(self, command: str, dry_run: bool, label: str) -> bool:
        """Run a shell hook command.

        Args:
            command: Shell command to execute via ``/bin/sh -c``.
            dry_run: If True, only log the command.
            label: Friendly name for log messages (e.g. ``cmd_preexec``).

        Returns:
            True if the command succeeded (or was skipped in dry-run mode).
        """
        if dry_run:
            log.info(f"DRY RUN: Would run {label}: {command}")
            return True

        log.info(f"Running {label}: {command}")
        try:
            result = subprocess.run(
                ["/bin/sh", "-c", command], capture_output=True, text=True
            )
        except OSError as e:
            log.error(f"Error running {label}: {e}")
            return False

        if result.stdout:
            log.info(result.stdout.rstrip("\n"))
        if result.stderr:
            log.info(result.stderr.rstrip("\n"))
        if result.returncode != 0:
            log.error(
                f"{label} failed with exit code {result.returncode}: {command}"
            )
            return False
        return True

    def _run_exec_point(
        self,
        point: ExecPoint,
        slot: Path,
        dry_run: bool,
        link_dest: Optional[Path] = None,
    ) -> str:
        """Run a ``backup_exec`` or ``backup_script`` point.

        ``backup_exec`` runs the command as-is. ``backup_script`` runs the script
        with the working directory set to a temporary directory (the script is
        expected to create its output there), then rsyncs that directory into
        ``<slot>/<dest>`` and removes the temporary directory.

        Returns:
            Empty string on success, otherwise an error message.
        """
        if point.kind == "exec":
            if dry_run:
                log.info(f"DRY RUN: Would run backup_exec: {point.command}")
                return ""
            ok = self._run_hook_command(point.command, dry_run=False, label="backup_exec")
            return "" if ok else f"backup_exec failed: {point.command}"

        target = slot / point.dest if point.dest else slot
        if dry_run:
            log.info(f"DRY RUN: Would run backup_script {point.command} -> {target}")
            return ""

        tmpdir = self.base_dir / "tmp"
        if tmpdir.exists():
            safe_rmtree(tmpdir, self.workspace_root)
        tmpdir.mkdir(parents=True, exist_ok=True)

        log.info(f"Running backup_script: {point.command} (in {tmpdir})")
        try:
            try:
                result = subprocess.run(
                    ["/bin/sh", "-c", point.command],
                    cwd=tmpdir,
                    capture_output=True,
                    text=True,
                )
            except OSError as e:
                return f"backup_script could not start ({point.command}): {e}"

            if result.stdout:
                log.info(result.stdout.rstrip("\n"))
            if result.stderr:
                log.info(result.stderr.rstrip("\n"))
            if result.returncode != 0:
                return (
                    f"backup_script failed with exit code {result.returncode}: "
                    f"{point.command}"
                )

            target.mkdir(parents=True, exist_ok=True)
            try:
                self.run_rsync(
                    source=str(tmpdir),
                    target=target,
                    delete=True,
                    link_dest=link_dest,
                )
            except (subprocess.CalledProcessError, OSError) as e:
                details = command_error_details(e)
                message = f"backup_script rsync failed for {point.command}: {e}"
                if details:
                    message += f" — {details}"
                return message
            return ""
        finally:
            if tmpdir.exists():
                safe_rmtree(tmpdir, self.workspace_root)

    def _select_points(self, only_dest: Optional[str] = None) -> list:
        """Select backup points, optionally restricted to one destination.

        ``backup_exec`` points have no destination and are only included when no
        destination filter is given.
        """
        points = self.config.iter_points()
        if only_dest is None:
            return points

        wanted = str(only_dest).strip("/")
        selected = []
        for point in points:
            if isinstance(point, BackupPoint):
                dest = point.dest
            elif point.kind == "script":
                dest = point.dest
            else:
                continue
            if dest.strip("/") == wanted:
                selected.append(point)
        if not selected:
            raise ValueError(f'No matches found for destination "{only_dest}"')
        return selected

    def _run_preexec(self, dry_run: bool) -> bool:
        """Run cmd_preexec if configured. Returns False when it fails."""
        if not self.config.cmd_preexec:
            return True
        if self._run_hook_command(
            self.config.cmd_preexec, dry_run=dry_run, label="cmd_preexec"
        ):
            return True
        message = f"cmd_preexec failed: {self.config.cmd_preexec}"
        self.failures.append(message)
        log.error(f"Error: {message}")
        return False

    def _run_postexec(self) -> None:
        """Run cmd_postexec if configured, applying stop_on_postexec_error."""
        if not self.config.cmd_postexec:
            return
        if not self._run_hook_command(
            self.config.cmd_postexec, dry_run=False, label="cmd_postexec"
        ):
            message = f"cmd_postexec failed: {self.config.cmd_postexec}"
            if self.config.stop_on_postexec_error:
                self.failures.append(message)
            else:
                log.warning(f"Warning: {message}")

    def _run_points(
        self,
        points: list,
        target_dir: Path,
        dry_run: bool,
        link_base: Optional[Path] = None,
    ) -> bool:
        """Run backup points into ``target_dir``.

        Args:
            points: BackupPoint/ExecPoint list in configured order.
            target_dir: Snapshot slot (or .sync) receiving the data.
            dry_run: Only log what would run.
            link_base: Optional previous tree used for ``--link-dest`` per point.

        Returns:
            True if a required point failed and remaining points were aborted.
        """
        if link_base is not None and not link_base.is_dir():
            link_base = None

        def link_dest_for(point) -> Optional[Path]:
            if link_base is None:
                return None
            dest = point.dest if hasattr(point, "dest") else ""
            candidate = link_base / dest if dest else link_base
            return candidate if candidate.is_dir() else None

        if dry_run:
            for point in points:
                if isinstance(point, BackupPoint):
                    target = target_dir / point.dest if point.dest else target_dir
                    ld = link_dest_for(point)
                    suffix = f" (--link-dest={ld})" if ld else ""
                    log.info(f"DRY RUN: Would rsync {point.source} to {target}{suffix}")
                else:
                    self._run_exec_point(point, target_dir, dry_run=True)
            return False

        for point in points:
            if isinstance(point, ExecPoint):
                error = self._run_exec_point(
                    point, target_dir, dry_run=False, link_dest=link_dest_for(point)
                )
                if error:
                    if point.is_required:
                        log.error(f"Error: {error}; aborting backup points")
                        self.failures.append(error)
                        return True
                    log.warning(f"Warning: {error}")
                continue

            source_path = Path(point.source).expanduser()
            if not is_remote_source(point.source) and not source_path.exists():
                message = f"Warning: Source directory does not exist: {point.source}"
                log.warning(message)
                self.failures.append(message)
                continue

            # Validate source directory is within workspace in local mode
            # Only validate if we have a valid workspace_root (config has config_path set)
            if (
                not is_remote_source(point.source)
                and self.workspace_root
                and self.config.config_path
            ):
                try:
                    validate_workspace_path(
                        source_path, self.workspace_root, "backup source directory"
                    )
                except ValueError as e:
                    log.error(f"Error: {e}")
                    self.failures.append(str(e))
                    continue

            target_subdir = target_dir / point.dest if point.dest else target_dir
            target_subdir.mkdir(parents=True, exist_ok=True)

            try:
                self.run_rsync(
                    source=str(source_path),
                    target=target_subdir,
                    dry_run=False,
                    delete=True,  # Delete files in target that don't exist in source
                    extra_args=point.rsync_filter_args(),
                    link_dest=link_dest_for(point),
                )
            except (subprocess.CalledProcessError, OSError) as e:
                details = command_error_details(e)
                message = f"Error backing up {point.source}: {e}"
                if details:
                    message += f" — {details}"
                log.error(message)
                self.failures.append(message)
                continue
        return False

    def _promote_sync_interval(self, name: str, dry_run: bool = False) -> None:
        """Rotate the lowest interval and promote ``.sync`` into slot 0."""
        sync_dir = self.base_dir / ".sync"
        slot_0 = self.base_dir / f"{name}-0"

        if not sync_dir.is_dir():
            message = (
                "sync_first is enabled but the .sync directory does not exist. "
                "Run 'snapback sync' first."
            )
            log.error(f"Error: {message}")
            self.failures.append(message)
            return

        if dry_run:
            log.info(f"DRY RUN: {name} rotation with sync_first")
            self.snapshot_manager.rotate_interval(name, dry_run=True)
            log.info(f"DRY RUN: Would move {sync_dir} -> {slot_0}")
            return

        self.snapshot_manager.rotate_interval(name)
        if slot_0.exists():
            # Slot 0 should have been shifted to slot 1 (or retired). Whatever is
            # left is empty placeholders; clear it so .sync can be moved in.
            safe_rmtree(slot_0, self.workspace_root)
        sync_dir.rename(slot_0)

        if self.failures:
            self.snapshot_manager.pending_deletes.clear()
            log.error(
                f"{name} promotion completed with {len(self.failures)} error(s)"
            )
        else:
            self.snapshot_manager.cleanup_deleted()
            self.snapshot_manager.cleanup_stale_deletes()
            log.info(f"{name} backup completed to {slot_0} (from .sync)")

    def sync(self, only_dest: Optional[str] = None, dry_run: bool = False) -> None:
        """Sync backup points into ``<TARGETBASE>/.sync`` without rotating.

        Requires ``sync_first 1``. The lowest interval command then only rotates
        and promotes ``.sync`` into slot 0.
        """
        if not self.config.sync_first:
            raise ValueError("'sync_first' must be enabled for 'sync' to work")

        self.failures = []
        points = self._select_points(only_dest)
        sync_dir = self.base_dir / ".sync"

        if dry_run:
            log.info(f"DRY RUN: Would sync backup points into {sync_dir}")

        if not self._run_preexec(dry_run):
            return

        if dry_run:
            self._run_points(points, sync_dir, dry_run=True)
            if self.config.cmd_postexec:
                self._run_hook_command(
                    self.config.cmd_postexec, dry_run=True, label="cmd_postexec"
                )
            return

        self._sync_staged(points, sync_dir)

        if self.failures:
            log.error(f"sync completed with {len(self.failures)} error(s)")
        else:
            log.info(f"sync completed to {sync_dir}")

    def _sync_staged(self, points: list, sync_dir: Path) -> None:
        """Build the synced content in ``.sync.new`` and swap it in on success.

        A failed sync discards the staging directory, so ``.sync`` always holds
        the last fully successful sync (rsnapshot issue #42).

        - With ``link_dest``: rsync builds ``.sync.new`` using ``--link-dest``
          from ``.sync`` (or the lowest snapshot when ``.sync`` is absent).
        - Without ``link_dest``: ``.sync.new`` is seeded as a hard-link copy of
          ``.sync`` (or the lowest snapshot), then rsynced in place.
        """
        staging = self.base_dir / ".sync.new"
        if staging.exists():
            safe_rmtree(staging, self.workspace_root)

        source_snapshot = self.base_dir / f"{self.config.lowest_interval}-0"
        link_base: Optional[Path] = None

        try:
            if self.config.link_dest:
                if sync_dir.is_dir():
                    link_base = sync_dir
                elif source_snapshot.is_dir():
                    link_base = source_snapshot
                staging.mkdir(parents=True, exist_ok=True)
            else:
                seed = None
                if sync_dir.is_dir() and any(sync_dir.iterdir()):
                    seed = sync_dir
                elif source_snapshot.is_dir() and any(source_snapshot.iterdir()):
                    seed = source_snapshot
                if seed is not None:
                    log.info(f"Seeding {staging} from {seed}")
                    self.snapshot_manager.create_hard_link_copy(seed, staging)
                else:
                    staging.mkdir(parents=True, exist_ok=True)
        except (OSError, subprocess.CalledProcessError) as e:
            message = f"Error preparing sync staging directory {staging}: {e}"
            log.error(message)
            self.failures.append(message)
            if staging.exists():
                safe_rmtree(staging, self.workspace_root)
            return

        failures_before = len(self.failures)
        aborted = self._run_points(
            points, staging, dry_run=False, link_base=link_base
        )
        points_failed = aborted or len(self.failures) > failures_before
        defer_postexec = self.config.postexec_after_lazy_delete and not aborted
        if not aborted and not defer_postexec:
            self._run_postexec()

        # Swap only when the backup points themselves succeeded. A failing
        # postexec still affects the exit code but must not throw away synced data.
        if points_failed:
            if staging.exists():
                safe_rmtree(staging, self.workspace_root)
            if defer_postexec:
                self._run_postexec()
            return

        old = self.base_dir / ".sync.old"
        try:
            if old.exists():
                safe_rmtree(old, self.workspace_root)
            if sync_dir.exists():
                sync_dir.rename(old)
            staging.rename(sync_dir)
            if old.exists():
                safe_rmtree(old, self.workspace_root)
        except OSError as e:
            message = f"Error swapping sync staging into place: {e}"
            log.error(message)
            self.failures.append(message)
            if old.exists() and not sync_dir.exists():
                try:
                    old.rename(sync_dir)
                except OSError:
                    pass
            if staging.exists():
                safe_rmtree(staging, self.workspace_root)
        if defer_postexec:
            self._run_postexec()

    def _run_lowest_interval(self, name: str, dry_run: bool = False) -> None:
        """Perform rotation + rsync for the most frequent interval."""
        if self.config.sync_first:
            self._promote_sync_interval(name, dry_run=dry_run)
            return

        slot_0 = self.base_dir / f"{name}-0"
        slot_1 = self.base_dir / f"{name}-1"

        if dry_run:
            log.info(f"DRY RUN: {name} backup")

        # cmd_preexec runs before rotation so a failed pre-hook changes nothing
        if not self._run_preexec(dry_run):
            return

        self.snapshot_manager.rotate_interval(name, dry_run=dry_run)

        if dry_run:
            if self.config.link_dest:
                log.info(
                    f"DRY RUN: Would create {slot_0} and rsync with "
                    f"--link-dest={slot_1}"
                )
            else:
                log.info(f"DRY RUN: Would create hard-link copy: {slot_1} -> {slot_0}")
            link_base = slot_1 if self.config.link_dest and slot_1.is_dir() else None
            self._run_points(
                self.config.iter_points(), slot_0, dry_run=True, link_base=link_base
            )
            if self.config.cmd_postexec:
                self._run_hook_command(
                    self.config.cmd_postexec, dry_run=True, label="cmd_postexec"
                )
            return

        # Create slot 0: with link_dest rsync builds it; otherwise hard-link copy
        link_base = None
        try:
            if self.config.link_dest:
                slot_0.mkdir(parents=True, exist_ok=True)
                if slot_1.is_dir():
                    link_base = slot_1
            elif slot_1.exists():
                self.snapshot_manager.create_hard_link_copy(slot_1, slot_0)
            else:
                slot_0.mkdir(parents=True, exist_ok=True)
        except (OSError, subprocess.CalledProcessError) as e:
            message = f"Error creating snapshot {slot_0}: {e}"
            log.error(message)
            self.failures.append(message)
            if slot_0.exists():
                safe_rmtree(slot_0, self.workspace_root)
            # Keep deferred deletes so the oldest snapshot is not lost
            self.snapshot_manager.pending_deletes.clear()
            return

        aborted = self._run_points(
            self.config.iter_points(), slot_0, dry_run=False, link_base=link_base
        )
        defer_postexec = self.config.postexec_after_lazy_delete and not aborted
        if not aborted and not defer_postexec:
            self._run_postexec()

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

        if defer_postexec:
            self._run_postexec()
            if self.failures:
                log.error(
                    f"{name} backup completed with {len(self.failures)} error(s) "
                    f"(cmd_postexec)"
                )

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
