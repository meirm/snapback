"""Command-line interface for snapback.

This module provides the main CLI entry points for snapback operations.
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

from snapback import __version__

from .backup import BackupManager
from .config import Config, ConfigError, is_remote_source
from .diff import DiffManager
from .gitignore import ensure_gitignore_entries
from .lock import LockError, LockFile
from .log import configure_logging, log
from .recovery import RecoveryManager
from .report import (
    compare_snapshot_trees,
    default_report_pair,
    format_change_report,
    format_du_report,
    format_single_du,
    snapshot_usage,
    usage_for_snapshot,
)
from .snapshot import SnapshotManager
from .utils import (
    find_file_in_snapshots,
    format_file_listing,
    get_snapshot_age_description,
    is_internal_snapshot_dir,
    probe_filesystem,
    sort_snapshots_by_age,
)


# CLI logging flags parsed in main() and applied when a config is loaded.
_cli_log = {"quiet": False, "verbose": 0, "debug": False}


def create_parser() -> argparse.ArgumentParser:
    """Create the argument parser for snapback.

    Returns:
        Configured ArgumentParser
    """
    parser = argparse.ArgumentParser(
        prog="snapback",
        description="Snapshot-based backup system using rsync and hard links",
        epilog="Run 'snapback <command> --help' for command-specific help",
    )

    # Global options
    parser.add_argument(
        "--version",
        action="version",
        version=f"snapback {__version__}",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Path to configuration file (default: ~/.snapshotrc)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without making changes",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Verbose output (repeat for more detail)",
    )
    parser.add_argument(
        "-V",
        "--extra-verbose",
        action="store_true",
        help="Extra verbose output (equivalent to -vv)",
    )
    parser.add_argument(
        "-D",
        "--debug",
        action="store_true",
        help="Diagnostic output including the rsync command lines",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress informational output (errors are still printed)",
    )

    # Subcommands
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # init command
    parser_init = subparsers.add_parser(
        "init",
        help="Initialize snapshot directory structure",
    )
    parser_init.add_argument(
        "--local",
        action="store_true",
        help="Create project-local configuration (./.snapshotrc and ./.snapshots)",
    )
    parser_init.add_argument(
        "--snapshots-dir",
        metavar="DIR",
        default=None,
        help=(
            "Project-local mode: directory for snapshots, relative to the project "
            "(default: .snapshots). Example: --snapshots-dir .snapback"
        ),
    )
    parser_init.add_argument(
        "--global",
        dest="force_global",
        action="store_true",
        help="Force global configuration even in git repository",
    )

    # sampleconfig command
    parser_sampleconfig = subparsers.add_parser(
        "sampleconfig",
        help="Generate a sample configuration file",
    )
    parser_sampleconfig.add_argument(
        "--local",
        action="store_true",
        help="Generate project-local configuration template",
    )

    # hourly command
    subparsers.add_parser(
        "hourly",
        help="Create hourly snapshot",
    )

    # daily command
    subparsers.add_parser(
        "daily",
        help="Rotate to daily snapshot",
    )

    # weekly command
    subparsers.add_parser(
        "weekly",
        help="Rotate to weekly snapshot",
    )

    # monthly command
    subparsers.add_parser(
        "monthly",
        help="Rotate to monthly snapshot",
    )

    # generic interval command
    parser_run = subparsers.add_parser(
        "run",
        help="Run the backup/rotation for a configured interval (e.g. hour, day, alpha)",
    )
    parser_run.add_argument(
        "interval",
        help="Interval name as configured with 'retain <name> <count>'",
    )

    # sync command
    parser_sync = subparsers.add_parser(
        "sync",
        help="Sync backup points into <TARGETBASE>/.sync without rotating (requires sync_first 1)",
    )
    parser_sync.add_argument(
        "dest",
        nargs="?",
        help="Optional destination path: sync only that backup point",
    )

    # configtest command
    parser_configtest = subparsers.add_parser(
        "configtest",
        help="Validate the configuration and exit",
    )
    parser_configtest.add_argument(
        "--json",
        action="store_true",
        help="Output the configuration summary as JSON",
    )

    # recover command
    parser_recover = subparsers.add_parser(
        "recover",
        help="Recover all files from a snapshot",
    )
    parser_recover.add_argument(
        "snapshot",
        help="Snapshot name to recover from (e.g., hour-1)",
    )
    parser_recover.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Show what would be restored without changing anything",
    )
    parser_recover.add_argument(
        "--keep-existing",
        action="store_true",
        help=(
            "Restore only what is missing; never delete or overwrite. "
            "Use this instead of a full rollback when unsure."
        ),
    )

    # undel command
    parser_undel = subparsers.add_parser(
        "undel",
        help="Recover only deleted files from a snapshot",
    )
    parser_undel.add_argument(
        "snapshot",
        help="Snapshot name to recover from (e.g., hour-1)",
    )
    parser_undel.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Show what would be undeleted without changing anything",
    )

    # tag command
    parser_tag = subparsers.add_parser(
        "tag",
        help="Create a named tag for a snapshot",
    )
    parser_tag.add_argument(
        "snapshot",
        help="Snapshot name to tag (e.g., hour-1)",
    )
    parser_tag.add_argument(
        "tagname",
        help="Custom name for the tagged snapshot",
    )

    # delete command
    parser_delete = subparsers.add_parser(
        "delete",
        help="Delete a path from hour-0 snapshot",
    )
    parser_delete.add_argument(
        "path",
        help="Path to delete from hour-0",
    )

    # list command
    parser_list = subparsers.add_parser(
        "list",
        help="List snapshots or find files in snapshots",
    )
    parser_list.add_argument(
        "filename",
        nargs="?",
        help="Optional: filename to search for in snapshots",
    )
    parser_list.add_argument(
        "--tags",
        action="store_true",
        help="List only tagged snapshots",
    )

    # diff-snapshots command
    parser_diff_snapshots = subparsers.add_parser(
        "diff-snapshots",
        help="Compare two snapshots (or a path inside them)",
    )
    parser_diff_snapshots.add_argument("snapshot_a", help="First snapshot name")
    parser_diff_snapshots.add_argument("snapshot_b", help="Second snapshot name")
    parser_diff_snapshots.add_argument(
        "path",
        nargs="?",
        help="Optional path inside the snapshots to compare",
    )

    # du command
    parser_du = subparsers.add_parser(
        "du",
        help="Show snapshot disk usage (hard links counted once)",
    )
    parser_du.add_argument(
        "snapshot",
        nargs="?",
        help="Optional snapshot name (e.g. day-0) to show instead of all snapshots",
    )
    parser_du.add_argument(
        "--dest",
        help="Restrict to one backup point destination (e.g. host/etc)",
    )
    parser_du.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON",
    )

    # report command
    parser_report = subparsers.add_parser(
        "report",
        help="Report added/changed/deleted files between two snapshots",
    )
    parser_report.add_argument(
        "snapshots",
        nargs="*",
        help="Two snapshot names to compare (newer then older); default: two newest",
    )
    parser_report.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON",
    )

    # diff command
    parser_diff = subparsers.add_parser(
        "diff",
        help="Compare file with previous version",
    )
    parser_diff.add_argument(
        "filename",
        help="File to compare",
    )
    parser_diff.add_argument(
        "periods",
        type=int,
        nargs="?",
        default=1,
        help="Number of periods to go back (default: 1)",
    )
    parser_diff.add_argument(
        "--tool",
        default="vimdiff",
        help="Diff tool to use (default: vimdiff)",
    )
    parser_diff.add_argument(
        "--text",
        action="store_true",
        help="Show text diff instead of launching diff tool",
    )

    return parser


def load_config(config_path: str = None) -> Config:
    """Load configuration with error handling.

    Args:
        config_path: Optional path to config file

    Returns:
        Loaded Config object

    Raises:
        SystemExit: If configuration cannot be loaded
    """
    try:
        config = Config.load(config_path)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        print("\nRun 'snapback sampleconfig' to create a sample configuration file")
        sys.exit(1)
    except ValueError as e:
        print(f"Error in configuration: {e}", file=sys.stderr)
        sys.exit(1)
    except ConfigError as e:
        print(f"Error in configuration: {e}", file=sys.stderr)
        sys.exit(1)

    level = max(0, int(_cli_log.get("verbose", 0)))
    if _cli_log.get("debug"):
        level = max(level, 3)
    if config.verbose:
        if config.verbose >= 5:
            level = max(level, 3)
        elif config.verbose >= 3:
            level = max(level, 2)
        else:
            level = max(level, 1)
    if config.loglevel >= 9:
        level = max(level, 2)
    configure_logging(
        config.logfile,
        quiet=bool(_cli_log.get("quiet", False)),
        level=min(level, 3),
    )
    return config


def lock_for(config: Config) -> LockFile:
    """Build a LockFile for a configuration (a no-op if locking is disabled)."""
    path = Path(config.lockfile) if config.lockfile else None
    return LockFile(path, stop_on_stale_lockfile=config.stop_on_stale_lockfile)


def is_git_repository() -> bool:
    """Check if current directory is a git repository.

    Returns:
        True if .git directory exists
    """
    return (Path(".") / ".git").exists()


def cmd_init(args: argparse.Namespace) -> int:
    """Initialize snapshot directory structure.

    Supports both global mode (~/. snapshotrc + ~/.Snapshots) and
    project-local mode (./. snapshotrc + ./.snapshots).

    Auto-detects git repositories and defaults to local mode unless --global is specified.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    # Determine if we should use local or global mode
    use_local = False

    if args.local:
        # Explicit --local flag
        use_local = True
    elif hasattr(args, 'force_global') and args.force_global:
        # Explicit --global flag
        use_local = False
    elif is_git_repository():
        # Auto-detect: in git repo, default to local mode
        use_local = True
        print("Git repository detected - using project-local mode")
        print("(Use --global to force global mode)")
        print()

    if use_local:
        # Project-local mode
        config_path = Path("./.snapshotrc")
        gitignore_path = Path("./.gitignore")

        # Snapshot directory: configurable, always relative to the project so the
        # snapshots stay inside it and the exclusion can follow the setting.
        requested_dir = getattr(args, "snapshots_dir", None)
        if not isinstance(requested_dir, str) or not requested_dir.strip():
            requested_dir = ".snapshots"
        snapshots_dir = Path(requested_dir)
        if snapshots_dir.is_absolute() or ".." in snapshots_dir.parts or snapshots_dir.name in ("", "."):
            print(
                "Error: --snapshots-dir must be a relative directory inside the project "
                "(for example --snapshots-dir .snapback)",
                file=sys.stderr,
            )
            return 1
        snapshots_dir = Path(".") / snapshots_dir
        snapshots_entry = f"{snapshots_dir.name}/"

        # Create local config if it doesn't exist
        if not config_path.exists():
            print("Creating project-local configuration...")
            config_content = Config.generate_sample_config(local=True)
            if snapshots_dir.name != ".snapshots":
                config_content = config_content.replace(
                    "TARGETBASE='./.snapshots'",
                    f"TARGETBASE='./{snapshots_dir.name}'",
                )
            config_path.write_text(config_content)
            print(f"✓ Created {config_path}")
        else:
            print(f"Configuration already exists: {config_path}")

        # Update .gitignore with the directory actually in use
        print("Updating .gitignore...")
        entries_to_add = [snapshots_entry, ".snapshotrc"]
        added = ensure_gitignore_entries(gitignore_path, entries_to_add)

        if added:
            print(f"✓ Added {', '.join(entries_to_add)} to .gitignore")
        else:
            print("✓ .gitignore already contains snapback entries")

        # Load config and initialize snapshots
        try:
            config = Config.load(str(config_path))
        except Exception as e:
            print(f"Error loading configuration: {e}", file=sys.stderr)
            return 1

        ok, _ = _probe_target_filesystem(config)
        if not ok:
            return 1

        snapshot_manager = SnapshotManager(config)
        print(f"\nInitializing snapshot directory: {config.target_base}")
        snapshot_manager.init_snapshots()

        print("\n✓ Project-local snapback initialized successfully!")
        print("\nNext steps:")
        print(f"  1. Review configuration in {config_path}")
        print("  2. Create your first snapshot: snapback hourly")
        print("  3. Tag important states: snapback tag hour-0 'description'")

    else:
        # Global mode (backward compatible)
        config_path = Path.home() / ".snapshotrc"

        if not config_path.exists():
            print(f"Configuration file not found: {config_path}")
            print("\nRun 'snapback sampleconfig' to create a sample configuration")
            return 1

        try:
            config = load_config(args.config)
        except SystemExit:
            return 1

        ok, _ = _probe_target_filesystem(config)
        if not ok:
            return 1

        snapshot_manager = SnapshotManager(config)

        print(f"Initializing snapshot directory structure in {config.target_base}")
        snapshot_manager.init_snapshots()
        print("Initialization complete")

    return 0


def cmd_sampleconfig(args: argparse.Namespace) -> int:
    """Generate sample configuration file.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    # Check if --local flag is set
    use_local = hasattr(args, 'local') and args.local

    # Generate appropriate config
    sample_config = Config.generate_sample_config(local=use_local)

    # Just print to stdout (user can redirect to file)
    print(sample_config)

    return 0


def cmd_hourly(args: argparse.Namespace) -> int:
    """Create hourly snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    backup_manager = BackupManager(config)

    try:
        with lock_for(config):
            backup_manager.hourly_backup(dry_run=args.dry_run)
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error during hourly backup: {e}", file=sys.stderr)
        return 1

    if backup_manager.failures:
        print(
            f"Error: hourly backup completed with {len(backup_manager.failures)} failure(s)",
            file=sys.stderr,
        )
        return 1
    return 0


def cmd_daily(args: argparse.Namespace) -> int:
    """Rotate to daily snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    backup_manager = BackupManager(config)

    try:
        with lock_for(config):
            backup_manager.daily_backup(dry_run=args.dry_run)
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error during daily rotation: {e}", file=sys.stderr)
        return 1


def cmd_weekly(args: argparse.Namespace) -> int:
    """Rotate to weekly snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    backup_manager = BackupManager(config)

    try:
        with lock_for(config):
            backup_manager.weekly_backup(dry_run=args.dry_run)
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error during weekly rotation: {e}", file=sys.stderr)
        return 1


def cmd_monthly(args: argparse.Namespace) -> int:
    """Rotate to monthly snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    backup_manager = BackupManager(config)

    try:
        with lock_for(config):
            backup_manager.monthly_backup(dry_run=args.dry_run)
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error during monthly rotation: {e}", file=sys.stderr)
        return 1


def cmd_run(args: argparse.Namespace) -> int:
    """Run the backup/rotation for an arbitrary configured interval.

    Args:
        args: Parsed command-line arguments (with ``interval``)

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    backup_manager = BackupManager(config)
    dry_run = getattr(args, "dry_run", False)

    try:
        with lock_for(config):
            backup_manager.run_interval(args.interval, dry_run=dry_run)
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error during {args.interval} run: {e}", file=sys.stderr)
        return 1

    if backup_manager.failures:
        print(
            f"Error: {args.interval} run completed with "
            f"{len(backup_manager.failures)} failure(s)",
            file=sys.stderr,
        )
        return 1
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    """Sync backup points into the .sync staging directory.

    Args:
        args: Parsed command-line arguments (optional ``dest``)

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    backup_manager = BackupManager(config)
    dry_run = getattr(args, "dry_run", False)
    only_dest = getattr(args, "dest", None)

    try:
        with lock_for(config):
            backup_manager.sync(only_dest=only_dest, dry_run=dry_run)
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error during sync: {e}", file=sys.stderr)
        return 1

    if backup_manager.failures:
        print(
            f"Error: sync completed with {len(backup_manager.failures)} failure(s)",
            file=sys.stderr,
        )
        return 1
    return 0


def _cp_copy_mode(config: Config) -> bool:
    """True when ``cmd_cp copy`` explicitly allows full file copies."""
    return str(config.cmd_cp or "").strip().lower() == "copy"


def _cp_cp_binary_check_needed(config: Config) -> bool:
    """True when ``cmd_cp`` names a cp binary that must exist."""
    if not config.cmd_cp:
        return False
    return str(config.cmd_cp).strip().lower() not in (
        "none",
        "no",
        "off",
        "false",
        "copy",
        "",
    )


def _probe_target_filesystem(config: Config) -> tuple[bool, dict]:
    """Probe TARGETBASE's filesystem and report problems.

    Returns:
        (ok, probe dict). ``ok`` is False when the target is unusable.
    """
    probe = probe_filesystem(Path(config.target_base))
    if probe["error"]:
        print(f"Error: {probe['error']}", file=sys.stderr)
        return False, probe

    if probe["hardlinks"] is False:
        message = (
            f"TARGETBASE filesystem does not support hard links: {probe['directory']}"
        )
        if _cp_copy_mode(config):
            print(
                f"Warning: {message}; 'cmd_cp copy' is set so snapshots will use "
                f"full file copies",
                file=sys.stderr,
            )
        else:
            print(
                f"Error: {message}. Use a filesystem that supports hard links, or "
                f"set 'cmd_cp copy' to allow full file copies (no space savings).",
                file=sys.stderr,
            )
            return False, probe

    if probe["case_sensitive"] is False:
        print(
            "Warning: TARGETBASE filesystem is case-insensitive; files differing "
            "only by case share one directory entry",
            file=sys.stderr,
        )
    return True, probe


def cmd_configtest(args: argparse.Namespace) -> int:
    """Validate the configuration file and report problems.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 if the configuration is valid)
    """
    config_path = getattr(args, "config", None)
    try:
        config = Config.load(config_path)
    except (FileNotFoundError, ValueError, ConfigError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    intervals = ", ".join(f"{name}={count}" for name, count in config.intervals)
    as_json = getattr(args, "json", False) is True

    errors: list[str] = []
    warnings: list[str] = []
    missing_sources: list[str] = []

    def fail(message: str) -> None:
        errors.append(message)

    def warn(message: str) -> None:
        warnings.append(message)

    probe = probe_filesystem(Path(config.target_base))
    if probe["error"]:
        fail(probe["error"])
    else:
        if probe["hardlinks"] is False:
            message = (
                f"TARGETBASE filesystem does not support hard links: "
                f"{probe['directory']}"
            )
            if _cp_copy_mode(config):
                warn(
                    f"{message}; 'cmd_cp copy' is set so snapshots will use full copies"
                )
            else:
                fail(
                    f"{message}. Use a filesystem that supports hard links, or set "
                    f"'cmd_cp copy' to allow full file copies (no space savings)."
                )
        if probe["case_sensitive"] is False:
            warn(
                "TARGETBASE filesystem is case-insensitive; files differing only "
                "by case share one directory entry"
            )

    if not shutil.which(config.cmd_rsync):
        fail(f"rsync binary not found: {config.cmd_rsync}")

    if _cp_cp_binary_check_needed(config):
        if not shutil.which(config.cmd_cp):
            fail(f"cp binary not found: {config.cmd_cp}")

    if config.has_remote_points and not shutil.which(config.cmd_ssh):
        fail(f"ssh binary not found: {config.cmd_ssh}")

    if config.link_dest and config.cmd_cp is not None:
        warn(
            "link_dest 1 is set; cmd_cp is ignored for lowest-interval snapshots "
            "(rsync --link-dest builds them)"
        )
    if not config.link_dest:
        warn(
            "link_dest 0 uses cp -al hard-link copies; metadata-only changes "
            "(mode/owner) can propagate into older snapshots"
        )

    for point in config.iter_sources():
        if is_remote_source(point.source):
            continue
        source = Path(point.source).expanduser()
        if not source.exists():
            missing_sources.append(point.source)

    if as_json:
        payload = {
            "ok": not errors,
            "config_path": config.config_path,
            "target_base": config.target_base,
            "intervals": [
                {"name": name, "retain": count} for name, count in config.intervals
            ],
            "sources": [
                {"source": point.source, "dest": point.dest}
                for point in config.iter_sources()
            ],
            "exec_points": [
                {
                    "kind": point.kind,
                    "command": point.command,
                    "dest": point.dest,
                    "importance": point.importance,
                }
                for point in config.exec_points
            ],
            "lockfile": config.lockfile,
            "use_lazy_deletes": config.use_lazy_deletes,
            "sync_first": config.sync_first,
            "link_dest": config.link_dest,
            "filesystem": probe,
            "errors": errors,
            "warnings": warnings,
            "missing_sources": missing_sources,
            "notes": config.compat_notes,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        for message in errors:
            print(f"Error: {message}", file=sys.stderr)
        for message in warnings:
            print(f"Warning: {message}", file=sys.stderr)
        return 0 if not errors else 1

    print(f"Configuration OK: {config.config_path}")
    print(f"  target base: {config.target_base}")
    print(f"  intervals:   {intervals}")
    print(f"  sources:     {len(config.iter_sources())}")
    for point in config.iter_sources():
        dest = point.dest or "<snapshot root>"
        print(f"    {point.source} -> {dest}")
    print(f"  lockfile:    {config.lockfile or 'disabled'}")
    print(f"  lazy delete: {'on' if config.use_lazy_deletes else 'off'}")
    if not probe["error"]:
        print(f"  filesystem:  {probe['directory']}")
        print(
            f"    writable={'yes' if probe['writable'] else 'no'} "
            f"hardlinks={'yes' if probe['hardlinks'] else 'no'} "
            f"case-sensitive={'yes' if probe['case_sensitive'] else 'no'}"
        )
    for note in config.compat_notes:
        print(f"  note:        {note}")

    for message in errors:
        print(f"Error: {message}", file=sys.stderr)
    for message in warnings:
        print(f"Warning: {message}", file=sys.stderr)
    for source in missing_sources:
        print(f"Warning: source directory does not exist yet: {source}")

    return 0 if not errors else 1


def cmd_recover(args: argparse.Namespace) -> int:
    """Recover all files from a snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    recovery_manager = RecoveryManager(config)

    try:
        with lock_for(config):
            recovery_manager.recover(
                args.snapshot,
                dry_run=args.dry_run,
                keep_existing=getattr(args, "keep_existing", False),
            )
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_undel(args: argparse.Namespace) -> int:
    """Recover only deleted files from a snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    recovery_manager = RecoveryManager(config)

    try:
        with lock_for(config):
            recovery_manager.undel(args.snapshot, dry_run=args.dry_run)
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_tag(args: argparse.Namespace) -> int:
    """Create a named tag for a snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    recovery_manager = RecoveryManager(config)

    try:
        with lock_for(config):
            recovery_manager.tag(args.snapshot, args.tagname, dry_run=args.dry_run)
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (FileNotFoundError, FileExistsError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_delete(args: argparse.Namespace) -> int:
    """Delete a path from hour-0 snapshot.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    recovery_manager = RecoveryManager(config)

    try:
        with lock_for(config):
            recovery_manager.delete_path(args.path, dry_run=args.dry_run)
        return 0
    except LockError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_list(args: argparse.Namespace) -> int:
    """List snapshots or find files in snapshots.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)

    if args.tags:
        # List tagged snapshots
        recovery_manager = RecoveryManager(config)
        tags = recovery_manager.list_tagged_snapshots()
        if tags:
            print("Tagged snapshots:")
            for tag in tags:
                print(f"  {tag}")
        else:
            print("No tagged snapshots found")
        return 0

    if args.filename:
        # Search for a file in snapshots (snapls functionality)
        results = find_file_in_snapshots(
            args.filename,
            Path(config.target_base),
            config.iter_sources(),
            intervals=config.intervals,
        )

        if not results:
            print(f"File not found in any snapshot: {args.filename}")
            return 1

        print(f"Found {len(results)} version(s) of '{args.filename}':")
        print()

        formatted = format_file_listing(results, Path(config.target_base))
        for line in formatted:
            print(line)

        return 0

    # List all snapshots
    snapshot_manager = SnapshotManager(config)
    all_snapshots = snapshot_manager.list_snapshots()
    snapshots = snapshot_manager.list_snapshots(include_empty=False)

    if not all_snapshots:
        print("No snapshots found")
        print("Run 'snapback init' to initialize the snapshot directory structure")
        return 0

    # Sort by age
    snapshots = sort_snapshots_by_age(snapshots, config.intervals)

    print(f"Snapshots in {config.target_base}:")
    print()

    for snapshot in snapshots:
        age_desc = get_snapshot_age_description(snapshot)
        print(f"  {snapshot:15s}  ({age_desc})")

    # init pre-creates the rotation skeleton, so listing every directory buries the
    # snapshots that hold data.
    empty = len(all_snapshots) - len(snapshots)
    if empty:
        print()
        print(f"{len(snapshots)} snapshots with data, {empty} empty (placeholders created by init)")

    # Also show tagged snapshots
    recovery_manager = RecoveryManager(config)
    tags = recovery_manager.list_tagged_snapshots()
    if tags:
        print("\nTagged snapshots:")
        for tag in tags:
            print(f"  {tag}")

    return 0


def cmd_diff_snapshots(args: argparse.Namespace) -> int:
    """Compare two snapshots (or a path inside them).

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 when the comparison ran, 1 on error)
    """
    config = load_config(args.config)
    for name in (args.snapshot_a, args.snapshot_b):
        if is_internal_snapshot_dir(name):
            print(f"Error: not a snapshot: {name}", file=sys.stderr)
            return 1

    diff_manager = DiffManager(config)
    try:
        success = diff_manager.compare_snapshots(
            args.snapshot_a, args.snapshot_b, getattr(args, "path", None)
        )
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0 if success else 1


def cmd_du(args: argparse.Namespace) -> int:
    """Show disk usage of snapshots.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    base = Path(config.target_base)
    snapshot = getattr(args, "snapshot", None)
    dest = getattr(args, "dest", None)
    as_json = getattr(args, "json", False) is True

    if snapshot:
        if is_internal_snapshot_dir(snapshot):
            print(f"Error: not a snapshot: {snapshot}", file=sys.stderr)
            return 1
        if not (base / snapshot).exists():
            print(f"Error: snapshot does not exist: {snapshot}", file=sys.stderr)
            return 1
        result = usage_for_snapshot(config, snapshot, dest)
        lines = format_single_du(result)
    else:
        result = snapshot_usage(config, dest)
        lines = format_du_report(result)

    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("\n".join(lines))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Report added/changed/deleted files between two snapshots.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    base = Path(config.target_base)
    names = list(getattr(args, "snapshots", None) or [])
    as_json = getattr(args, "json", False) is True

    try:
        if len(names) == 0:
            newer, older = default_report_pair(config)
        elif len(names) == 2:
            newer, older = names
        else:
            raise ValueError(
                "report takes either no snapshot names (two newest) or exactly two"
            )

        for name in (newer, older):
            if is_internal_snapshot_dir(name):
                raise ValueError(f"Not a snapshot: {name}")
            if not (base / name).exists():
                raise FileNotFoundError(f"Snapshot does not exist: {name}")

        result = compare_snapshot_trees(base / newer, base / older)
    except (ValueError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("\n".join(format_change_report(result)))
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    """Compare file with previous version.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success)
    """
    config = load_config(args.config)
    diff_manager = DiffManager(config)

    try:
        if args.text:
            success = diff_manager.show_file_diff(args.filename, args.periods)
        else:
            success = diff_manager.compare_file_versions(
                args.filename, args.periods, diff_tool=args.tool
            )

        return 0 if success else 1
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def main() -> int:
    """Main entry point for snapback CLI.

    Returns:
        Exit code (0 for success, non-zero for errors)
    """
    parser = create_parser()
    args = parser.parse_args()

    global _cli_log
    _cli_log = {
        "quiet": bool(getattr(args, "quiet", False)),
        "verbose": int(getattr(args, "verbose", 0) or 0)
        + (2 if getattr(args, "extra_verbose", False) else 0),
        "debug": bool(getattr(args, "debug", False)),
    }

    # If no command specified, show help
    if not args.command:
        parser.print_help()
        return 1

    # Dispatch to command handler
    command_map = {
        "init": cmd_init,
        "sampleconfig": cmd_sampleconfig,
        "hourly": cmd_hourly,
        "daily": cmd_daily,
        "weekly": cmd_weekly,
        "monthly": cmd_monthly,
        "run": cmd_run,
        "sync": cmd_sync,
        "configtest": cmd_configtest,
        "recover": cmd_recover,
        "undel": cmd_undel,
        "tag": cmd_tag,
        "delete": cmd_delete,
        "list": cmd_list,
        "diff": cmd_diff,
        "du": cmd_du,
        "report": cmd_report,
        "diff-snapshots": cmd_diff_snapshots,
    }

    handler = command_map.get(args.command)
    if not handler:
        print(f"Unknown command: {args.command}", file=sys.stderr)
        return 1

    try:
        return handler(args)
    finally:
        _cli_log.update({"quiet": False, "verbose": 0, "debug": False})


def snapls_main() -> int:
    """Entry point for snapls command (compatibility).

    This provides backward compatibility with the original snapls.sh script.

    Returns:
        Exit code (0 for success)
    """
    parser = argparse.ArgumentParser(
        prog="snapls",
        description="List all snapshots containing a file",
    )
    parser.add_argument("filename", help="File to search for")
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Path to configuration file (default: ~/.snapshotrc)",
    )

    args = parser.parse_args()

    # Use the list command with filename
    args.command = "list"
    args.tags = False

    return cmd_list(args)


def snapdiff_main() -> int:
    """Entry point for snapdiff command (compatibility).

    This provides backward compatibility with the original snapdiff.sh script.

    Returns:
        Exit code (0 for success)
    """
    parser = argparse.ArgumentParser(
        prog="snapdiff",
        description="Compare file with version N snapshots ago",
    )
    parser.add_argument(
        "periods",
        type=int,
        help="Number of periods to go back",
    )
    parser.add_argument("filename", help="File to compare")
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Path to configuration file (default: ~/.snapshotrc)",
    )
    parser.add_argument(
        "--tool",
        default="vimdiff",
        help="Diff tool to use (default: vimdiff)",
    )

    args = parser.parse_args()

    # Use the diff command
    args.command = "diff"
    args.text = False
    args.dry_run = False

    return cmd_diff(args)


if __name__ == "__main__":
    sys.exit(main())
