"""Configuration management for snapback."""

import difflib
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .utils import is_dangerous_targetbase, is_safe_workspace_path

DEFAULT_INTERVALS = [("hour", 24), ("day", 8), ("week", 5), ("month", 13)]
LEGACY_INTERVAL_NAMES = ("hour", "day", "week", "month")
INTERVAL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

# Recognized rsnapshot-style directives (used for validation and typo hints).
KNOWN_DIRECTIVES = (
    "retain", "interval", "backup", "backup_exec", "backup_script",
    "exclude", "include", "exclude_file", "include_file",
    "snapshot_root", "config_version", "include_conf",
    "cmd_cp", "cmd_rsync", "cmd_ssh", "cmd_rm", "cmd_logger", "cmd_du",
    "cmd_rsnapshot_diff", "cmd_preexec", "cmd_postexec",
    "ssh_args", "rsync_short_args", "rsync_long_args",
    "rsync_numtries", "rsync_wait_between_tries", "retries", "retry_wait",
    "lockfile", "stop_on_stale_lockfile", "use_lazy_deletes", "sync_first",
    "link_dest", "one_fs", "verbose", "loglevel", "logfile",
    "no_create_root", "stop_on_postexec_error", "allow_local_hooks",
    "rotate_empty_intervals", "filter_file", "postexec_after_lazy_delete",
)
IGNORED_DIRECTIVES = ("cmd_rm", "cmd_logger", "cmd_du", "cmd_rsnapshot_diff")


class ConfigError(Exception):
    """Raised when configuration is invalid or missing."""

    pass


@dataclass
class BackupPoint:
    """A source directory and where it is stored inside a snapshot.

    Attributes:
        source: Path to the directory that is backed up.
        dest: Path relative to the snapshot directory where the source is
            stored. An empty string stores the source contents directly in the
            snapshot root (used by the project-local ``DIRS='.'`` mode).
        excludes: Extra rsync exclude patterns for this backup point.
        includes: Extra rsync include patterns for this backup point.
        exclude_files: Files with exclude patterns for this backup point.
        rsync_args: Extra rsync arguments for this backup point.
    """

    source: str
    dest: str = ""
    excludes: List[str] = field(default_factory=list)
    includes: List[str] = field(default_factory=list)
    exclude_files: List[str] = field(default_factory=list)
    rsync_args: List[str] = field(default_factory=list)

    def rsync_filter_args(self) -> List[str]:
        """Build rsync arguments for this point's includes/excludes."""
        args: List[str] = []
        for pattern in self.includes:
            args.append(f"--include={pattern}")
        for pattern in self.excludes:
            args.append(f"--exclude={pattern}")
        for path in self.exclude_files:
            args.append(f"--exclude-from={path}")
        args.extend(self.rsync_args)
        return args


@dataclass
class ExecPoint:
    """A hook-like backup point: ``backup_exec`` or ``backup_script``.

    Attributes:
        kind: Either ``"exec"`` (run a shell command) or ``"script"`` (run a
            script that populates a temp directory, which is then rsynced into
            the snapshot).
        command: Shell command (for exec) or script command (for script).
        dest: Snapshot destination for script output; empty for exec points.
        importance: ``"optional"`` (failure is a warning) or ``"required"``
            (failure aborts the backup and makes the run exit non-zero).
    """

    kind: str
    command: str
    dest: str = ""
    importance: str = "optional"

    @property
    def is_required(self) -> bool:
        return self.importance == "required"


def is_remote_source(source: str) -> bool:
    """Return True if a backup source is a remote rsync/ssh source.

    Matches rsync's own heuristic: a colon before any slash is remote
    (``host:/path``, ``user@host:/path``, ``host::module``), and ``rsync://``
    URLs are remote. Local paths that contain a colon must start with ``/``,
    ``./`` or ``../``.
    """
    if source.startswith("rsync://"):
        return True
    if source.startswith(("/", "./", "../")):
        return False
    colon = source.find(":")
    if colon <= 0:
        return False
    slash = source.find("/")
    return slash == -1 or colon < slash


def _default_dest_for(source: str) -> str:
    """Derive the snapshot destination path for a source directory.

    ``.`` (the project-local root) is stored directly at the snapshot root.
    """
    name = Path(source).name
    if name in ("", ".", os.sep):
        return ""
    return name


def _normalize_dest(dest: str, source: str) -> str:
    """Validate and normalize a snapshot destination path."""
    cleaned = dest.replace("\\", "/").strip()
    if cleaned.startswith("/"):
        raise ConfigError(
            f"Invalid backup destination '{dest}': path must stay inside the snapshot "
            f"directory (no absolute paths or '..')"
        )
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    if cleaned in ("", "."):
        return _default_dest_for(source)
    parts = cleaned.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ConfigError(
                f"Invalid backup destination '{dest}': path must stay inside the snapshot "
                f"directory (no absolute paths or '..')"
            )
    return "/".join(parts)


def _split_quoted_tokens(text: str) -> list:
    """Split on unquoted whitespace while preserving quote characters.

    Used for ``backup`` lines where quoted option values must keep their
    grouping (e.g. ``rsync_args=--exclude="foo bar"``).
    """
    tokens: list = []
    current: list = []
    quote = None
    escape = False
    for ch in text:
        if escape:
            current.append(ch)
            escape = False
            continue
        if quote:
            current.append(ch)
            if ch == "\\" and quote == '"':
                escape = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            current.append(ch)
            continue
        if ch.isspace():
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(ch)
    if current:
        tokens.append("".join(current))
    return tokens


def _find_unquoted(text: str, chars: str) -> int:
    """Return the index of the first character in ``chars`` outside quotes."""
    quote = None
    escape = False
    for index, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if quote:
            if ch == "\\" and quote == '"':
                escape = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch in chars:
            return index
    return -1


def _split_unquoted_commas(text: str) -> list:
    """Split on commas that are not inside quotes."""
    parts: list = []
    current: list = []
    quote = None
    escape = False
    for ch in text:
        if escape:
            current.append(ch)
            escape = False
            continue
        if quote:
            current.append(ch)
            if ch == "\\" and quote == '"':
                escape = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            current.append(ch)
            continue
        if ch == ",":
            parts.append("".join(current))
            current = []
            continue
        current.append(ch)
    parts.append("".join(current))
    return parts


def _is_special_logfile(value: str) -> bool:
    """True for logfile values that mean a standard stream (no file mirroring)."""
    return str(value).strip() in ("-", "/dev/stdout", "/dev/stderr")


def _unquote_value(raw: str) -> str:
    """Unquote a single raw token/value, preserving spaces inside quotes."""
    try:
        parts = shlex.split(raw)
    except ValueError:
        return raw.strip().strip("'\"")
    return " ".join(parts)


class Config:
    """
    Configuration for snapback backup system.

    Loads configuration from bash-style config files (e.g., ~/.snapshotrc) and
    also understands rsnapshot-style directives (``retain``, ``backup``,
    ``exclude``, ``lockfile``, ...).
    """

    def __init__(
        self,
        dirs: List[str],
        targetbase: str,
        rsync_params: str = "",
        hsnaps: int = 23,
        dsnaps: int = 7,
        wsnaps: int = 4,
        msnaps: int = 12,
        config_path: Optional[str] = None,
        is_local: bool = False,
        intervals: Optional[List[tuple]] = None,
        sources: Optional[List[BackupPoint]] = None,
        global_excludes: Optional[List[str]] = None,
        global_includes: Optional[List[str]] = None,
        exclude_files: Optional[List[str]] = None,
        include_files: Optional[List[str]] = None,
        use_lazy_deletes: bool = False,
        lockfile: Optional[str] = "",
        stop_on_stale_lockfile: bool = False,
        retries: int = 1,
        retry_wait: float = 0,
        logfile: Optional[str] = None,
        cmd_cp: Optional[str] = None,
        cmd_rsync: str = "rsync",
        points: Optional[List] = None,
        exec_points: Optional[List[ExecPoint]] = None,
        cmd_preexec: Optional[str] = None,
        cmd_postexec: Optional[str] = None,
        stop_on_postexec_error: bool = False,
        allow_local_hooks: bool = False,
        sync_first: bool = False,
        one_fs: bool = False,
        cmd_ssh: Optional[str] = None,
        ssh_args: str = "",
        rotate_empty_intervals: bool = False,
        filter_files: Optional[List[str]] = None,
        postexec_after_lazy_delete: bool = False,
        rsync_short_args: str = "",
        rsync_long_args: str = "",
        verbose: int = 0,
        loglevel: int = 0,
        link_dest: bool = True,
        compat_notes: Optional[List[str]] = None,
    ):
        """
        Initialize configuration.

        Args:
            dirs: List of source directories to backup
            targetbase: Base directory for storing snapshots
            rsync_params: Additional rsync parameters
            hsnaps: Number of hourly snapshots (legacy, default: 23)
            dsnaps: Number of daily snapshots (legacy, default: 7)
            wsnaps: Number of weekly snapshots (legacy, default: 4)
            msnaps: Number of monthly snapshots (legacy, default: 12)
            config_path: Path to the config file that was loaded
            is_local: True if using project-local mode (./.snapshotrc)
            intervals: Ordered list of (name, retain) tuples (most frequent first)
            sources: Explicit backup points (source -> snapshot destination)
            global_excludes: Global rsync exclude patterns
            global_includes: Global rsync include patterns
            exclude_files: Files containing exclude patterns
            include_files: Files containing include patterns
            use_lazy_deletes: Move oldest snapshots aside and delete after success
            lockfile: Path to the lockfile; empty string means the default under
                TARGETBASE, ``None`` disables locking
            stop_on_stale_lockfile: Refuse to start when a stale lockfile exists
            retries: Number of rsync attempts (1 = no retry)
            retry_wait: Seconds to wait between rsync attempts
            logfile: Optional log file path
            cmd_cp: Path to cp for ``cp -al`` (None = auto-detect, ``"none"`` = disabled)
            cmd_rsync: Path/name of the rsync binary
            points: Ordered list of BackupPoint/ExecPoint objects (config order)
            exec_points: ``backup_exec``/``backup_script`` points
            cmd_preexec: Shell command run before the lowest-interval backup
            cmd_postexec: Shell command run after the lowest-interval backup
            stop_on_postexec_error: Treat a failing postexec command as a failure
            allow_local_hooks: Permit hook commands in project-local mode
            sync_first: Sync into <TARGETBASE>/.sync; intervals only rotate
            one_fs: Add -x to rsync (do not cross filesystems)
            cmd_ssh: Path/name of the ssh binary (default: ``ssh``)
            ssh_args: Extra ssh arguments (string, shell-quoted)
            rotate_empty_intervals: Rotate a higher interval even when the
                previous interval's oldest slot is missing (default False:
                skip the rotation so history is not eroded)
            filter_files: rsync merge-filter files (--filter=merge <path>)
            postexec_after_lazy_delete: Run cmd_postexec after lazy-delete
                cleanup (and after the sync swap) instead of before
            rsync_short_args: rsnapshot-compatible short rsync args
            rsync_long_args: rsnapshot-compatible long rsync args
            verbose: rsnapshot verbose level (0-5)
            loglevel: rsnapshot log level (0-9)
            link_dest: Use rsync --link-dest for the lowest interval (default
                True; set False to use cp -al hard-link copies instead)
            compat_notes: Notes about accepted/ignored rsnapshot directives
        """
        expanded_target = os.path.expanduser(targetbase)
        if expanded_target.startswith("/") and not expanded_target.rstrip("/"):
            expanded_target = "/"
        else:
            expanded_target = expanded_target.rstrip("/") or expanded_target
        self.target_base = expanded_target  # normalized (no trailing slash)
        self.rsync_params = rsync_params
        self.config_path = config_path
        self.is_local = is_local

        exec_points = list(exec_points or [])
        if points is not None:
            ordered_points = list(points)
        else:
            ordered_points = list(sources or []) + exec_points

        # Sources: explicit backup points plus any plain dirs added later.
        if sources:
            self.sources = list(sources)
        else:
            self.sources = [p for p in ordered_points if isinstance(p, BackupPoint)]
        self.exec_points = [
            p for p in ordered_points if isinstance(p, ExecPoint)
        ] or exec_points
        self.points = ordered_points

        expanded_dirs = [os.path.expanduser(s.source) for s in self.sources]
        for d in dirs:
            expanded = os.path.expanduser(d)
            if expanded not in expanded_dirs:
                expanded_dirs.append(expanded)
        self.dirs = expanded_dirs

        self.cmd_preexec = cmd_preexec
        self.cmd_postexec = cmd_postexec
        self.stop_on_postexec_error = bool(stop_on_postexec_error)
        self.allow_local_hooks = bool(allow_local_hooks)
        self.sync_first = bool(sync_first)
        self.one_fs = bool(one_fs)
        self.cmd_ssh = cmd_ssh or "ssh"
        self.ssh_args = ssh_args or ""
        self.rotate_empty_intervals = bool(rotate_empty_intervals)
        self.filter_files = list(filter_files or [])
        self.postexec_after_lazy_delete = bool(postexec_after_lazy_delete)
        self.rsync_short_args = rsync_short_args or ""
        self.rsync_long_args = rsync_long_args or ""
        self.verbose = int(verbose or 0)
        self.loglevel = int(loglevel or 0)
        self.link_dest = bool(link_dest)
        self.compat_notes = list(compat_notes or [])

        # Intervals
        if intervals:
            self.intervals = [(str(name), int(count)) for name, count in intervals]
        else:
            self.intervals = [
                ("hour", hsnaps + 1),
                ("day", dsnaps + 1),
                ("week", wsnaps + 1),
                ("month", msnaps + 1),
            ]
        interval_map = dict(self.intervals)
        self.hsnaps = interval_map.get("hour", hsnaps + 1) - 1
        self.dsnaps = interval_map.get("day", dsnaps + 1) - 1
        self.wsnaps = interval_map.get("week", wsnaps + 1) - 1
        self.msnaps = interval_map.get("month", msnaps + 1) - 1

        self.global_excludes = list(global_excludes or [])
        self.global_includes = list(global_includes or [])
        self.exclude_files = list(exclude_files or [])
        self.include_files = list(include_files or [])
        self.use_lazy_deletes = bool(use_lazy_deletes)
        self.stop_on_stale_lockfile = bool(stop_on_stale_lockfile)
        self.retries = max(1, int(retries))
        self.retry_wait = max(0.0, float(retry_wait))
        self.logfile = os.path.expanduser(logfile) if logfile else None
        self.cmd_cp = cmd_cp
        self.cmd_rsync = cmd_rsync or "rsync"

        if lockfile == "":
            # Not configured: default lock under the snapshot tree.
            self.lockfile: Optional[str] = os.path.join(
                self.target_base, ".snapback.lock"
            )
        elif lockfile is None:
            self.lockfile = None
        else:
            value = os.path.expanduser(str(lockfile))
            self.lockfile = None if value.strip().lower() == "none" else value

        self._validate()

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate(self):
        """Validate configuration values."""
        if not self.dirs:
            raise ConfigError("DIRS is required and cannot be empty")
        if not self.target_base:
            raise ConfigError("TARGETBASE is required and cannot be empty")

        # Intervals
        if not self.intervals:
            raise ConfigError("At least one retention interval is required")
        seen_names = set()
        for name, count in self.intervals:
            if not INTERVAL_NAME_RE.match(name):
                raise ConfigError(
                    f"Invalid interval name '{name}': use letters, digits and underscores only"
                )
            if name in seen_names:
                raise ConfigError(f"Duplicate interval name: '{name}'")
            seen_names.add(name)
            if count < 1:
                raise ConfigError(f"Interval '{name}' must retain at least 1 snapshot")

        # Backup points and destination collisions. With rsync --relative
        # (rsnapshot's default) the destination is a prefix and the source path is
        # appended, so several sources may share one destination.
        points = self.iter_sources()
        relative_mode = self.relative_mode
        seen_dests = {}
        for point in points:
            if point.dest == "" and len(points) > 1 and not relative_mode:
                raise ConfigError(
                    "Only one backup point may target the snapshot root (empty destination); "
                    f"check DIRS/backup definitions ({point.source})"
                )
            if point.dest in seen_dests:
                previous_source = seen_dests[point.dest]
                if not relative_mode or previous_source == point.source:
                    raise ConfigError(
                        f"Destination collision: '{point.dest}' is used by both "
                        f"{previous_source} and {point.source}. "
                        f"Use a 'backup <source> <dest>' line to give each source a unique path."
                    )
            else:
                seen_dests[point.dest] = point.source

        # backup_script destinations must not collide with backup points or each other
        for exec_point in self.exec_points:
            if exec_point.kind != "script":
                continue
            if exec_point.dest in seen_dests:
                raise ConfigError(
                    f"Destination collision: '{exec_point.dest}' is used by both "
                    f"{seen_dests[exec_point.dest]} and backup_script '{exec_point.command}'"
                )
            seen_dests[exec_point.dest] = f"backup_script '{exec_point.command}'"

        # Remote sources are not allowed in project-local mode
        if self.is_local:
            for point in points:
                if is_remote_source(point.source):
                    raise ConfigError(
                        f"Remote backup sources are not allowed in project-local mode: "
                        f"{point.source}. Use global mode for remote backups."
                    )

        # Project-local mode: hooks execute arbitrary commands, so they must be
        # explicitly enabled in a cloned repository's ./.snapshotrc.
        hooks_configured = bool(
            self.cmd_preexec or self.cmd_postexec or self.exec_points
        )
        if self.is_local and hooks_configured and not self.allow_local_hooks:
            raise ConfigError(
                "Hooks (cmd_preexec, cmd_postexec, backup_exec, backup_script) are "
                "disabled in project-local mode because ./.snapshotrc can come from a "
                "repository. Add 'allow_local_hooks 1' to the config to enable them."
            )

        # Check for dangerous TARGETBASE in any mode (system directories)
        is_dangerous, reason = is_dangerous_targetbase(self.target_base, is_local=False)
        if is_dangerous and "system directory" in reason:
            raise ConfigError(
                f"TARGETBASE cannot be a system directory: {reason}\n"
                f"Please choose a safe location like '~/.Snapshots' or './.snapshots'"
            )

        # Check if TARGETBASE is home directory root
        if is_dangerous and "home directory root" in reason:
            raise ConfigError(
                f"Invalid TARGETBASE: {reason}\n"
                f"For global mode, use '~/.Snapshots' or another subdirectory"
            )

        # In local mode, perform additional security checks
        if self.is_local:
            # Get workspace root from config path
            if self.config_path:
                workspace_root = Path(self.config_path).parent.resolve()

                # Check for dangerous paths in local mode
                is_dangerous_local, reason_local = is_dangerous_targetbase(
                    self.target_base, is_local=True
                )
                if is_dangerous_local:
                    raise ConfigError(
                        f"Dangerous TARGETBASE in local mode: {reason_local}\n"
                        f"For project-local snapshots, use './.snapshots' within the project directory"
                    )

                # Validate TARGETBASE is within workspace
                target_path = Path(self.target_base)
                if not target_path.is_absolute():
                    # Convert relative path to absolute based on workspace root
                    target_path = (workspace_root / target_path).resolve()

                if not is_safe_workspace_path(target_path, workspace_root):
                    raise ConfigError(
                        f"TARGETBASE must be within workspace in local mode: {self.target_base}\n"
                        f"Workspace root: {workspace_root}\n"
                        f"Use './.snapshots' to store snapshots within the project"
                    )

                # Validate each directory in DIRS is within workspace
                for d in self.dirs:
                    dir_path = Path(d)
                    if not dir_path.is_absolute():
                        # Convert relative path to absolute
                        dir_path = (workspace_root / dir_path).resolve()

                    if not is_safe_workspace_path(dir_path, workspace_root):
                        raise ConfigError(
                            f"Directory must be within workspace in local mode: {d}\n"
                            f"Workspace root: {workspace_root}\n"
                            f"Use '.' to backup the entire project directory"
                        )

                # Lockfile and logfile must stay inside the workspace too
                for label, value in (("lockfile", self.lockfile), ("logfile", self.logfile)):
                    if not value:
                        continue
                    if label == "logfile" and _is_special_logfile(value):
                        continue
                    path = Path(value)
                    if not path.is_absolute():
                        path = (workspace_root / path).resolve()
                    if not is_safe_workspace_path(path, workspace_root):
                        raise ConfigError(
                            f"{label} must be within workspace in local mode: {value}\n"
                            f"Workspace root: {workspace_root}"
                        )
        else:
            # In non-local mode, require absolute local paths; remote sources
            # are validated by their own rules (explicit destination, etc.)
            for d in self.dirs:
                if is_remote_source(d):
                    continue
                if not os.path.isabs(d):
                    raise ConfigError(
                        f"Directory must be absolute path in global mode: {d}"
                    )

            if not os.path.isabs(self.target_base):
                raise ConfigError(
                    f"TARGETBASE must be absolute path in global mode: {self.target_base}"
                )

            if self.lockfile and not os.path.isabs(self.lockfile):
                raise ConfigError(
                    f"lockfile must be a full path in global mode: {self.lockfile}"
                )
            if (
                self.logfile
                and not os.path.isabs(self.logfile)
                and not _is_special_logfile(self.logfile)
            ):
                raise ConfigError(
                    f"logfile must be a full path in global mode: {self.logfile}"
                )

    # ------------------------------------------------------------------
    # Backup point helpers
    # ------------------------------------------------------------------

    def iter_sources(self) -> List[BackupPoint]:
        """Return all rsync backup points, including dirs appended after loading.

        The legacy ``DIRS`` entries and explicit ``backup`` directives are
        merged; entries appended to ``config.dirs`` at runtime (e.g. by tests)
        are picked up as simple backup points.
        """
        points = [
            point for point in self.points if isinstance(point, BackupPoint)
        ] or list(self.sources)
        known = {point.source for point in points}
        for source in self.dirs:
            if source not in known:
                points.append(BackupPoint(source=source, dest=_default_dest_for(source)))
        return points

    def iter_points(self) -> List:
        """Return all backup points in configured order (rsync, exec, script).

        Runtime-appended ``config.dirs`` entries are included as rsync points.
        """
        points = list(self.points)
        if not points:
            points = self.iter_sources()
        known = {
            point.source for point in points if isinstance(point, BackupPoint)
        }
        for source in self.dirs:
            if source not in known:
                points.append(BackupPoint(source=source, dest=_default_dest_for(source)))
        return points

    def dest_for(self, source: str) -> str:
        """Return the snapshot destination path configured for a source."""
        for point in self.iter_sources():
            if point.source == source:
                return point.dest
        return _default_dest_for(source)

    def snapshot_subdir(self, snapshot_path: Path, point: BackupPoint) -> Path:
        """Return the directory inside a snapshot for a backup point."""
        return snapshot_path / point.dest if point.dest else snapshot_path

    # ------------------------------------------------------------------
    # Interval helpers
    # ------------------------------------------------------------------

    @property
    def relative_mode(self) -> bool:
        """True when rsync is configured with --relative (rsnapshot default).

        In that mode a backup destination is a prefix and rsync appends the
        source path, so several sources may share the same destination.
        """
        try:
            tokens = shlex.split(self.rsync_long_args) + shlex.split(
                self.rsync_short_args
            )
        except ValueError:
            tokens = []
        for token in tokens:
            if token == "--relative" or token == "-R":
                return True
            if (
                token.startswith("-")
                and not token.startswith("--")
                and "R" in token[1:]
            ):
                return True
        return False

    @property
    def ssh_args_list(self) -> List[str]:
        """Extra ssh arguments as a list."""
        return shlex.split(self.ssh_args) if self.ssh_args else []

    @property
    def has_remote_points(self) -> bool:
        """True if any configured backup point is remote."""
        return any(is_remote_source(p.source) for p in self.iter_sources())

    @property
    def interval_names(self) -> List[str]:
        """Ordered interval names (most frequent first)."""
        return [name for name, _ in self.intervals]

    @property
    def lowest_interval(self) -> str:
        """Name of the most frequent interval (the one rsync writes into)."""
        return self.intervals[0][0]

    def retain_for(self, interval: str) -> int:
        """Return the retention count for an interval name."""
        for name, count in self.intervals:
            if name == interval:
                return count
        raise KeyError(interval)

    def parse_snapshot(self, snapshot_name: str) -> Optional[tuple]:
        """Parse a snapshot directory name into (interval, index).

        Returns None for tagged snapshots and lazy-delete directories.
        """
        if not snapshot_name or snapshot_name.startswith("_delete."):
            return None
        match = re.match(r"^(.+)-(\d+)$", snapshot_name)
        if not match:
            return None
        interval, number = match.groups()
        if interval in self.interval_names:
            return interval, int(number)
        if interval in LEGACY_INTERVAL_NAMES:
            return interval, int(number)
        return None

    def is_interval_snapshot(self, snapshot_name: str) -> bool:
        """Return True if the name is a rotation-managed snapshot."""
        return self.parse_snapshot(snapshot_name) is not None

    # ------------------------------------------------------------------
    # rsync filter helpers
    # ------------------------------------------------------------------

    def _snapshot_dir_patterns(self) -> list[str]:
        """Patterns that match the snapshot directory as rsync sees it.

        rsync patterns are relative to the transfer root, which is the project in
        project-local mode, so prefer the workspace-relative path and fall back to
        the directory name.
        """
        if not self.target_base:
            return [".snapshots"]

        base = Path(self.target_base)
        patterns: list[str] = []
        if self.config_path:
            root = Path(self.config_path).parent.resolve()
            absolute = base if base.is_absolute() else root / base
            try:
                patterns.append(str(absolute.resolve().relative_to(root)))
            except ValueError:
                pass
        patterns.append(base.name)
        return [p for p in dict.fromkeys(patterns) if p]

    @property
    def local_excludes(self) -> list[str]:
        """rsync arguments that protect non-snapshot content in project-local mode.

        The snapshot base directory is a configuration value, so the exclusion has to
        follow it: a hardcoded ``.snapshots`` exclusion lets a project pointed at any
        other directory snapshot its own snapshots. ``.git``, the local configuration
        file and gitignored paths are excluded too.

        Returns:
            List of rsync arguments (empty outside project-local mode).
        """
        if not self.is_local:
            return []

        patterns = [".git", *self._snapshot_dir_patterns()]
        patterns.append(Path(self.config_path).name if self.config_path else ".snapshotrc")

        args = ["--filter=:- .gitignore"]
        for pattern in dict.fromkeys(patterns):
            args.append(f"--exclude={pattern}")
        return args

    @property
    def global_filter_args(self) -> list[str]:
        """rsync arguments for global include/exclude directives."""
        args: list[str] = []
        for pattern in self.global_includes:
            args.append(f"--include={pattern}")
        for pattern in self.global_excludes:
            args.append(f"--exclude={pattern}")
        for path in self.include_files:
            args.append(f"--include-from={path}")
        for path in self.exclude_files:
            args.append(f"--exclude-from={path}")
        for path in self.filter_files:
            args.append(f"--filter=merge {path}")
        return args

    def recovery_protection(self, snapshot_root: Path) -> list[str]:
        """rsync arguments that stop a recovery from deleting non-snapshot content.

        A recovery runs ``rsync --delete`` from the snapshot back into the project,
        so anything the project has that the snapshot does not — ``.git``, ignored
        files, the snapshot directory itself, the local config — would be removed.
        Merge-rule filters (``--filter=':- .gitignore'``) do not protect against
        ``--delete``; explicit excludes and ``--exclude-from`` do, which is why the
        snapshot's own ``.gitignore`` is read from the snapshot side.

        Args:
            snapshot_root: The snapshot directory being restored from.

        Returns:
            List of rsync arguments (empty outside project-local mode).
        """
        if not self.is_local:
            return []

        patterns = [".git", *self._snapshot_dir_patterns()]
        patterns.append(Path(self.config_path).name if self.config_path else ".snapshotrc")

        args: list[str] = []
        for pattern in dict.fromkeys(patterns):
            args.append(f"--exclude={pattern}")
        gitignore = Path(snapshot_root) / ".gitignore"
        if gitignore.exists():
            args.append(f"--exclude-from={gitignore}")
        return args

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, config_path: Optional[str] = None) -> "Config":
        """
        Load configuration from file.

        Args:
            config_path: Path to config file. If None, uses SNAPSHOTRC env var
                        or ~/.snapshotrc

        Returns:
            Config instance

        Raises:
            FileNotFoundError: If config file not found
            ValueError: If config is invalid
        """
        try:
            return cls.from_file(config_path)
        except ConfigError as e:
            # Convert ConfigError to appropriate exception type
            if "not found" in str(e):
                raise FileNotFoundError(str(e))
            else:
                raise ValueError(str(e))

    @classmethod
    def from_file(cls, config_path: Optional[str] = None) -> "Config":
        """
        Load configuration from file.

        Priority order:
        1. Local ./.snapshotrc (if exists)
        2. Explicit config_path parameter
        3. SNAPSHOTRC environment variable
        4. Global ~/.snapshotrc

        Args:
            config_path: Path to config file. If None, checks local then global

        Returns:
            Config instance

        Raises:
            ConfigError: If config file not found or invalid
        """
        # Priority 1: Check for local .snapshotrc first (project-local mode)
        local_config = Path("./.snapshotrc")
        is_local = False

        if config_path is None and local_config.exists():
            config_path = str(local_config.absolute())
            is_local = True
        # Priority 2-4: Use explicit path, env var, or global
        elif config_path is None:
            config_path = os.environ.get("SNAPSHOTRC", os.path.expanduser("~/.snapshotrc"))

        config_path = os.path.expanduser(config_path)

        # Check if the resolved path is the local config
        if not is_local and Path(config_path).absolute() == local_config.absolute():
            is_local = True

        if not os.path.exists(config_path):
            raise ConfigError(
                f"Configuration file not found: {config_path}\n"
                f"Run 'snapback sampleconfig > {config_path}' to create one."
            )

        parsed = cls._parse_config_file(config_path)

        # Extract required fields
        dirs_str = parsed["values"].get("DIRS", "")
        backup_points = parsed["backup_points"]
        if not dirs_str and not backup_points:
            raise ConfigError(f"DIRS not found in {config_path}")

        # Parse space-separated directories, respecting quotes
        dirs: list[str] = []
        if dirs_str:
            try:
                dirs = shlex.split(dirs_str)
            except ValueError as e:
                raise ConfigError(f"Failed to parse DIRS: {e}")

        # Build the ordered point list: DIRS entries first, then directives in
        # the order they appear in the file (backup, backup_exec, backup_script).
        for d in dirs:
            if is_remote_source(d):
                raise ConfigError(
                    f"Remote source '{d}' must use a 'backup <source> <dest>' line "
                    f"with an explicit destination."
                )
        dirs_points = [
            BackupPoint(source=os.path.expanduser(d), dest=_default_dest_for(d))
            for d in dirs
        ]
        ordered_points = dirs_points + list(parsed["points"])
        sources = [p for p in ordered_points if isinstance(p, BackupPoint)]
        exec_points = [p for p in ordered_points if isinstance(p, ExecPoint)]

        targetbase = parsed["values"].get(
            "TARGETBASE", os.path.expanduser("~/.Snapshots")
        )
        rsync_params = parsed["values"].get(
            "RSYNC_PARAMS", parsed["values"].get("RSYNCPARAMS", "")
        )

        # Retention: rsnapshot-style `retain` directives win over legacy keys.
        if parsed["intervals"]:
            intervals = parsed["intervals"]
            legacy = {}
        else:
            legacy = {}
            for key in ("hsnaps", "dsnaps", "wsnaps", "msnaps"):
                if key in parsed["values"]:
                    legacy[key] = parsed["values"][key]
            intervals = [
                ("hour", cls._int_value("hsnaps", legacy.get("hsnaps", 23)) + 1),
                ("day", cls._int_value("dsnaps", legacy.get("dsnaps", 7)) + 1),
                ("week", cls._int_value("wsnaps", legacy.get("wsnaps", 4)) + 1),
                ("month", cls._int_value("msnaps", legacy.get("msnaps", 12)) + 1),
            ]

        settings = parsed["settings"]
        return cls(
            dirs=dirs,
            targetbase=targetbase,
            rsync_params=rsync_params,
            config_path=config_path,
            is_local=is_local,
            intervals=intervals,
            sources=sources,
            points=ordered_points,
            exec_points=exec_points,
            global_excludes=parsed["excludes"],
            global_includes=parsed["includes"],
            exclude_files=parsed["exclude_files"],
            include_files=parsed["include_files"],
            use_lazy_deletes=settings.get("use_lazy_deletes", False),
            lockfile=settings.get("lockfile", ""),
            stop_on_stale_lockfile=settings.get("stop_on_stale_lockfile", False),
            retries=settings.get("retries", 1),
            retry_wait=settings.get("retry_wait", 0),
            logfile=settings.get("logfile"),
            cmd_cp=settings.get("cmd_cp"),
            cmd_rsync=settings.get("cmd_rsync", "rsync"),
            cmd_preexec=settings.get("cmd_preexec"),
            cmd_postexec=settings.get("cmd_postexec"),
            stop_on_postexec_error=settings.get("stop_on_postexec_error", False),
            allow_local_hooks=settings.get("allow_local_hooks", False),
            sync_first=settings.get("sync_first", False),
            one_fs=settings.get("one_fs", False),
            cmd_ssh=settings.get("cmd_ssh"),
            ssh_args=settings.get("ssh_args", ""),
            rotate_empty_intervals=settings.get("rotate_empty_intervals", False),
            filter_files=parsed["filter_files"],
            postexec_after_lazy_delete=settings.get(
                "postexec_after_lazy_delete", False
            ),
            rsync_short_args=settings.get("rsync_short_args", ""),
            rsync_long_args=settings.get("rsync_long_args", ""),
            verbose=settings.get("verbose", 0),
            loglevel=settings.get("loglevel", 0),
            link_dest=settings.get("link_dest", True),
            compat_notes=parsed["notes"],
        )

    @staticmethod
    def _int_value(name: str, value) -> int:
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            raise ConfigError(f"{name} must be an integer, got: {value!r}")

    @staticmethod
    def _merge_interval(parsed: dict, name: str, count: int) -> None:
        """Add or override a retention interval, keeping the original position.

        Later ``retain`` directives (including from ``include_conf`` files parsed
        after the current one) override earlier counts for the same interval
        (rsnapshot issue #330); the override is noted for ``configtest``.
        """
        for index, (existing_name, existing_count) in enumerate(parsed["intervals"]):
            if existing_name == name:
                if existing_count != count:
                    parsed["notes"].append(
                        f"retain {name}: {count} overrides earlier value {existing_count}"
                    )
                else:
                    parsed["notes"].append(
                        f"duplicate retain {name} {count} ignored"
                    )
                parsed["intervals"][index] = (name, count)
                return
        parsed["intervals"].append((name, count))

    @classmethod
    def _parse_config_file(cls, config_path: str, _depth: int = 0) -> dict:
        """Parse a snapback configuration file.

        Supports both bash-style ``KEY=value`` lines and rsnapshot-style
        whitespace-separated directives. Unknown directives are rejected so
        ``snapback configtest`` catches typos instead of silently ignoring them.
        """
        if _depth > 10:
            raise ConfigError(f"include_conf nesting too deep at {config_path}")

        parsed = {
            "values": {},
            "intervals": [],
            "backup_points": [],
            "points": [],
            "excludes": [],
            "includes": [],
            "exclude_files": [],
            "include_files": [],
            "filter_files": [],
            "settings": {},
            "notes": [],
        }

        value_re = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")

        try:
            with open(config_path, "r") as f:
                raw_lines = f.readlines()
        except OSError as e:
            raise ConfigError(f"Cannot read configuration file {config_path}: {e}")

        # rsnapshot allows continuation lines that start with whitespace; join
        # them to the previous logical line and keep its starting line number.
        logical_lines: list[tuple[int, str]] = []
        for lineno, raw_line in enumerate(raw_lines, start=1):
            if (
                raw_line[:1] in (" ", "\t")
                and logical_lines
                and not logical_lines[-1][1].lstrip().startswith("#")
            ):
                prev_lineno, prev_text = logical_lines[-1]
                logical_lines[-1] = (prev_lineno, prev_text.rstrip("\n") + " " + raw_line.strip())
            else:
                logical_lines.append((lineno, raw_line))

        base_dir = Path(config_path).parent

        for lineno, raw_line in logical_lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            # Bash-style KEY=value assignment
            match = value_re.match(line)
            if match:
                key, value = match.groups()
                value = value.strip()
                if (
                    value.startswith(("'", '"'))
                    and value.endswith(("'", '"'))
                    and len(value) >= 2
                ):
                    value = value[1:-1]
                parsed["values"][key] = value
                continue

            # Strip optional leading `export ` for shell-style lines
            directive_line = line
            if directive_line.startswith("export "):
                directive_line = directive_line[len("export "):]
                match = value_re.match(directive_line)
                if match:
                    key, value = match.groups()
                    value = value.strip()
                    if (
                        value.startswith(("'", '"'))
                        and value.endswith(("'", '"'))
                        and len(value) >= 2
                    ):
                        value = value[1:-1]
                    parsed["values"][key] = value
                    continue

            try:
                tokens = shlex.split(line, comments=False)
            except ValueError as e:
                raise ConfigError(f"{config_path}:{lineno}: cannot parse line: {e}")
            if not tokens:
                continue

            directive = tokens[0].lower()
            args = tokens[1:]

            def err(message: str, _lineno: int = lineno):
                raise ConfigError(f"{config_path}:{_lineno}: {message}")

            if directive == "linux_lvm_snapshotname" or directive.startswith("linux_lvm_"):
                err(
                    f"linux_lvm_* directives are not supported by snapback: '{directive}'. "
                    f"Remove the LVM backup point or use a separate snapshot step."
                )

            if directive in ("retain", "interval"):
                if len(args) != 2:
                    err("retain requires: retain <interval> <count>")
                name, count = args
                if not INTERVAL_NAME_RE.match(name):
                    err(
                        f"invalid interval name '{name}': use letters, digits and underscores only"
                    )
                try:
                    count_int = int(count)
                except ValueError:
                    err(f"retain count must be an integer, got '{count}'")
                if count_int < 1:
                    err(f"retain count must be at least 1, got '{count}'")
                cls._merge_interval(parsed, name, count_int)

            elif directive == "backup":
                raw_tokens = _split_quoted_tokens(line)
                raw_args = raw_tokens[1:]
                if len(raw_args) < 2:
                    err("backup requires: backup <source> <destination> [options]")
                source = _unquote_value(raw_args[0])
                dest_token = raw_args[1]
                options = raw_args[2:]
                point = cls._parse_backup_point(source, dest_token, options, err)
                parsed["backup_points"].append(point)
                parsed["points"].append(point)

            elif directive == "backup_exec":
                if not args:
                    err("backup_exec requires a command")
                tokens = list(args)
                importance = "optional"
                if tokens[-1].lower() in ("optional", "required"):
                    importance = tokens.pop().lower()
                if not tokens:
                    err("backup_exec requires a command")
                command = " ".join(tokens)
                parsed["points"].append(
                    ExecPoint(kind="exec", command=command, importance=importance)
                )

            elif directive == "backup_script":
                if len(args) < 2:
                    err("backup_script requires: backup_script <script> <dest> [optional|required]")
                tokens = list(args)
                importance = "optional"
                if tokens[-1].lower() in ("optional", "required"):
                    importance = tokens.pop().lower()
                if len(tokens) < 2:
                    err("backup_script requires: backup_script <script> <dest> [optional|required]")
                dest_raw = tokens[-1]
                script = " ".join(tokens[:-1])
                dest = _normalize_dest(dest_raw, script.split()[0])
                if not dest:
                    err("backup_script destination cannot be empty")
                parsed["points"].append(
                    ExecPoint(kind="script", command=script, dest=dest, importance=importance)
                )

            elif directive == "cmd_preexec":
                if not args:
                    err("cmd_preexec requires a command")
                parsed["settings"]["cmd_preexec"] = " ".join(args)
            elif directive == "cmd_postexec":
                if not args:
                    err("cmd_postexec requires a command")
                parsed["settings"]["cmd_postexec"] = " ".join(args)
            elif directive == "stop_on_postexec_error":
                parsed["settings"]["stop_on_postexec_error"] = cls._parse_bool(
                    args, err, "stop_on_postexec_error"
                )
            elif directive == "allow_local_hooks":
                parsed["settings"]["allow_local_hooks"] = cls._parse_bool(
                    args, err, "allow_local_hooks"
                )

            elif directive == "exclude":
                if not args:
                    err("exclude requires a pattern")
                parsed["excludes"].extend(args)
            elif directive == "include":
                if not args:
                    err("include requires a pattern")
                parsed["includes"].extend(args)
            elif directive == "exclude_file":
                if not args:
                    err("exclude_file requires a path")
                parsed["exclude_files"].extend(args)
            elif directive == "include_file":
                if not args:
                    err("include_file requires a path")
                parsed["include_files"].extend(args)
            elif directive == "filter_file":
                if not args:
                    err("filter_file requires a path")
                parsed["filter_files"].extend(
                    _unquote_value(token) for token in args
                )
            elif directive == "lockfile":
                if not args:
                    err("lockfile requires a path or 'none'")
                parsed["settings"]["lockfile"] = args[0]
            elif directive == "use_lazy_deletes":
                parsed["settings"]["use_lazy_deletes"] = cls._parse_bool(
                    args, err, "use_lazy_deletes"
                )
            elif directive == "sync_first":
                parsed["settings"]["sync_first"] = cls._parse_bool(
                    args, err, "sync_first"
                )
            elif directive == "one_fs":
                parsed["settings"]["one_fs"] = cls._parse_bool(args, err, "one_fs")
            elif directive == "snapshot_root":
                if not args:
                    err("snapshot_root requires a path")
                # rsnapshot strips trailing slashes from snapshot_root
                root = args[0]
                parsed["values"]["TARGETBASE"] = root.rstrip("/") or "/"
            elif directive == "config_version":
                if not args:
                    err("config_version requires a version")
                parsed["notes"].append(f"config_version {args[0]} accepted")
            elif directive in IGNORED_DIRECTIVES:
                parsed["notes"].append(
                    f"'{directive}' is not used by snapback and was ignored"
                )
            elif directive == "no_create_root":
                value = cls._parse_bool(args, err, "no_create_root")
                parsed["settings"]["no_create_root"] = value
                if value:
                    parsed["notes"].append(
                        "no_create_root is ignored: snapback always creates TARGETBASE"
                    )
            elif directive == "rsync_short_args":
                if not args:
                    err("rsync_short_args requires arguments")
                parsed["settings"]["rsync_short_args"] = shlex.join(args)
            elif directive == "rsync_long_args":
                if not args:
                    err("rsync_long_args requires arguments")
                parsed["settings"]["rsync_long_args"] = shlex.join(args)
            elif directive in ("verbose", "loglevel"):
                if not args:
                    err(f"{directive} requires a level")
                try:
                    level = int(args[0])
                except ValueError:
                    err(f"{directive} must be an integer, got '{args[0]}'")
                if level < 0:
                    err(f"{directive} cannot be negative")
                parsed["settings"][directive] = level
            elif directive == "link_dest":
                parsed["settings"]["link_dest"] = cls._parse_bool(
                    args, err, "link_dest"
                )
            elif directive == "rotate_empty_intervals":
                parsed["settings"]["rotate_empty_intervals"] = cls._parse_bool(
                    args, err, "rotate_empty_intervals"
                )
            elif directive == "postexec_after_lazy_delete":
                parsed["settings"]["postexec_after_lazy_delete"] = cls._parse_bool(
                    args, err, "postexec_after_lazy_delete"
                )
            elif directive == "cmd_ssh":
                if not args:
                    err("cmd_ssh requires a path")
                parsed["settings"]["cmd_ssh"] = args[0]
            elif directive == "ssh_args":
                if not args:
                    err("ssh_args requires at least one argument")
                parsed["settings"]["ssh_args"] = shlex.join(args)
            elif directive == "stop_on_stale_lockfile":
                parsed["settings"]["stop_on_stale_lockfile"] = cls._parse_bool(
                    args, err, "stop_on_stale_lockfile"
                )
            elif directive in ("retries", "rsync_numtries"):
                if not args:
                    err(f"{directive} requires a number")
                try:
                    value = int(args[0])
                except ValueError:
                    err(f"{directive} must be an integer, got '{args[0]}'")
                if value < 1:
                    err(f"{directive} must be at least 1")
                parsed["settings"]["retries"] = value
            elif directive in ("retry_wait", "rsync_wait_between_tries"):
                if not args:
                    err(f"{directive} requires a number of seconds")
                try:
                    value = float(args[0])
                except ValueError:
                    err(f"{directive} must be a number, got '{args[0]}'")
                if value < 0:
                    err(f"{directive} cannot be negative")
                parsed["settings"]["retry_wait"] = value
            elif directive == "logfile":
                if not args:
                    err("logfile requires a path")
                parsed["settings"]["logfile"] = args[0]
            elif directive == "cmd_cp":
                if not args:
                    err("cmd_cp requires a path or 'none'")
                parsed["settings"]["cmd_cp"] = args[0]
            elif directive == "cmd_rsync":
                if not args:
                    err("cmd_rsync requires a path")
                parsed["settings"]["cmd_rsync"] = args[0]
            elif directive == "include_conf":
                if not args:
                    err("include_conf requires a path")
                include_path = Path(os.path.expanduser(args[0]))
                if not include_path.is_absolute():
                    include_path = (base_dir / include_path).resolve()
                if not include_path.exists():
                    err(f"included configuration path does not exist: {include_path}")

                if include_path.is_dir():
                    include_files = sorted(
                        path
                        for path in include_path.iterdir()
                        if path.is_file() and not path.name.startswith(".")
                    )
                    if not include_files:
                        parsed["notes"].append(
                            f"include_conf directory {include_path} contained no files"
                        )
                else:
                    include_files = [include_path]

                for included_file in include_files:
                    sub = cls._parse_config_file(str(included_file), _depth + 1)
                    parsed["values"].update(sub["values"])
                    for name, count in sub["intervals"]:
                        cls._merge_interval(parsed, name, count)
                    parsed["backup_points"].extend(sub["backup_points"])
                    parsed["points"].extend(sub["points"])
                    parsed["excludes"].extend(sub["excludes"])
                    parsed["includes"].extend(sub["includes"])
                    parsed["exclude_files"].extend(sub["exclude_files"])
                    parsed["include_files"].extend(sub["include_files"])
                    parsed["filter_files"].extend(sub["filter_files"])
                    parsed["settings"].update(sub["settings"])
                    parsed["notes"].extend(sub["notes"])
            else:
                suggestions = difflib.get_close_matches(
                    directive, KNOWN_DIRECTIVES, n=1, cutoff=0.6
                )
                hint = f" (did you mean '{suggestions[0]}'?)" if suggestions else ""
                err(f"unknown configuration directive: '{tokens[0]}'{hint}")

        return parsed

    @staticmethod
    def _parse_bool(args: list, err, name: str) -> bool:
        if not args:
            err(f"{name} requires 0 or 1")
        value = args[0]
        if value in ("1", "yes", "true", "on"):
            return True
        if value in ("0", "no", "false", "off"):
            return False
        err(f"{name} must be 0 or 1, got '{value}'")

    @staticmethod
    def _split_backup_options(option_tokens: list) -> list:
        """Split rsnapshot-style comma-separated options.

        rsnapshot writes per-point options as comma-separated key=value pairs,
        e.g. ``exclude=mtab,exclude=core``; a comma inside a quoted value or a
        value fragment without ``=`` stays part of that value.
        """
        keys = {
            "exclude",
            "include",
            "exclude_file",
            "include_file",
            "rsync_args",
            "rsync_long_args",
            "rsync_short_args",
            "one_fs",
        }
        expanded: list = []
        for token in option_tokens:
            parts = _split_unquoted_commas(token)
            current = parts[0]
            for part in parts[1:]:
                eq_index = _find_unquoted(part, "=")
                candidate_key = (
                    part[:eq_index].lstrip("+") if eq_index != -1 else ""
                )
                if eq_index != -1 and candidate_key in keys:
                    expanded.append(current)
                    current = part
                else:
                    current = f"{current},{part}"
            expanded.append(current)
        return expanded

    @classmethod
    def _parse_backup_point(cls, source: str, dest_token: str, options: list, err) -> BackupPoint:
        point = BackupPoint(source=source)

        option_keys = {
            "exclude",
            "include",
            "exclude_file",
            "include_file",
            "rsync_args",
            "rsync_long_args",
            "rsync_short_args",
            "one_fs",
        }
        option_tokens: list = []
        eq_index = _find_unquoted(dest_token, "=")
        if (
            eq_index != -1
            and dest_token[:eq_index].lstrip("+") in option_keys
        ):
            # No explicit destination; destination defaults to source basename.
            option_tokens = [dest_token, *options]
            dest_raw = ""
        else:
            dest_raw = _unquote_value(dest_token)
            option_tokens = options

        if is_remote_source(source) and not dest_raw.strip("/ "):
            err(
                "remote backup sources require an explicit destination: "
                "backup <user@host:/path> <dest>"
            )

        point.dest = _normalize_dest(dest_raw, source)

        for token in cls._split_backup_options(option_tokens):
            eq_index = _find_unquoted(token, "=")
            if eq_index == -1:
                err(f"invalid backup option '{token}' (expected key=value)")
            key = token[:eq_index].lstrip("+")
            raw_value = token[eq_index + 1 :]
            if key in ("exclude", "include"):
                patterns = []
                for raw_pattern in _split_unquoted_commas(raw_value):
                    pattern = _unquote_value(raw_pattern)
                    if pattern:
                        patterns.append(pattern)
                if key == "exclude":
                    point.excludes.extend(patterns)
                else:
                    point.includes.extend(patterns)
            elif key == "exclude_file":
                value = _unquote_value(raw_value)
                if value:
                    point.exclude_files.append(value)
            elif key == "include_file":
                value = _unquote_value(raw_value)
                if value:
                    point.rsync_args.append(f"--include-from={value}")
            elif key in ("rsync_args", "rsync_long_args", "rsync_short_args"):
                try:
                    point.rsync_args.extend(shlex.split(raw_value))
                except ValueError as e:
                    err(f"invalid quoting in backup option '{key}': {e}")
            elif key == "one_fs":
                if _unquote_value(raw_value).strip().lower() in (
                    "1",
                    "yes",
                    "true",
                    "on",
                ):
                    point.rsync_args.append("-x")
            else:
                err(f"unknown backup option '{key}'")
        return point

    # ------------------------------------------------------------------
    # Sample config
    # ------------------------------------------------------------------

    @staticmethod
    def generate_sample_config(local: bool = False) -> str:
        """
        Generate a sample configuration file content.

        Args:
            local: If True, generate project-local config. If False, global config.

        Returns:
            Sample configuration as string
        """
        if local:
            # Project-local configuration (for agentic development)
            return """# snapback project-local configuration
#
# This config backs up the current project directory.
# The .gitignore file will be respected automatically.

# Directory to backup (. = current directory)
DIRS='.'

# Base directory for snapshots (local to project)
TARGETBASE='./.snapshots'

# Optional: Additional rsync parameters
# Note: .git/ and .snapshots/ are automatically excluded
# Examples:
#   --max-size=10m         # Skip files larger than 10MB
#   --exclude=*.pyc        # Exclude Python bytecode
#   --exclude=build/       # Exclude build directories
RSYNC_PARAMS=''
"""
        else:
            # Global configuration (traditional mode)
            home = os.path.expanduser("~")
            return f"""# snapback configuration file
#
# Space-separated list of directories to backup
# For paths with spaces, use nested quotes:  DIRS='{home}/Documents "{home}/My Files"'
DIRS='{home}/Documents {home}/Projects'

# Base directory for snapshots
TARGETBASE='{home}/.Snapshots'

# Optional: Additional rsync parameters
# Examples:
#   --max-size=1.5m        # Skip files larger than 1.5MB
#   --exclude=node_modules # Exclude node_modules directories
#   --exclude=*.tmp        # Exclude .tmp files
RSYNC_PARAMS='--max-size=1.5m'

# Retention (snapshot counts per tier). Defaults shown:
#retain hour 24
#retain day 8
#retain week 5
#retain month 13

# Optional rsnapshot-style backup points with explicit snapshot destinations.
# Use these instead of DIRS when two sources share a directory name:
#backup /home/{os.path.basename(home)}/Documents documents/
#backup /srv/data/data srv-data/

# Protection against overlapping runs
#lockfile {home}/.Snapshots/.snapback.lock
#use_lazy_deletes 1
# Run cmd_postexec after lazy-delete cleanup / sync swap so it sees freed space
#postexec_after_lazy_delete 1
# Higher intervals skip rotation when the previous interval has nothing to
# promote (prevents history erosion if e.g. daily runs without hourly).
#rotate_empty_intervals 0
#retries 3
#retry_wait 5
#logfile {home}/.Snapshots/snapback.log
# Special stream values are accepted (no duplicate/timestamped mirroring):
#logfile /dev/stdout

# Extra rsync merge-filter file (passed as --filter=merge <path>)
#filter_file /etc/snapback.filter

# Hooks and command backup points (run around the lowest-interval backup).
# In project-local mode these are disabled unless 'allow_local_hooks 1' is set.
#cmd_preexec /usr/local/bin/pre-backup.sh
#cmd_postexec /usr/local/bin/post-backup.sh
#stop_on_postexec_error 1
#backup_exec /usr/bin/logger "snapback backup starting"
#backup_script /usr/local/bin/backup_pgsql.sh postgres/

# Decouple rsync from rotation: `snapback sync` fills <TARGETBASE>/.sync,
# `snapback hourly` only rotates and promotes .sync to hour-0.
#sync_first 1

# link_dest is enabled by default: the lowest interval is built with
# rsync --link-dest, which keeps unchanged files hard-linked and avoids
# metadata changes leaking into older snapshots. Set to 0 to use cp -al
# hard-link copies instead (metadata-only changes can then propagate).
#link_dest 1

# Remote (ssh) backup points. Remote sources require an explicit destination
# and are rejected in project-local mode.
#cmd_ssh /usr/bin/ssh
#ssh_args -p 22 -i /root/.ssh/backup
#one_fs 1
#backup root@files.example.com:/etc/ files.example.com/etc/
"""
