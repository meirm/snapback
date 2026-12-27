"""Lockfile handling for snapback.

Prevents two snapback instances from rotating/backing up the same snapshot
tree at once (cron overlap, manual run during a scheduled run). A lockfile whose
PID is no longer alive is considered stale and is taken over unless
``stop_on_stale_lockfile`` is enabled.
"""

import os
import time
from pathlib import Path
from typing import Optional

from .log import log


class LockError(RuntimeError):
    """Raised when the lockfile cannot be acquired."""


def _pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists but belongs to another user: it is alive.
        return True
    except OSError:
        return False
    return True


class LockFile:
    """PID lockfile with stale detection.

    Usage::

        with LockFile(path):
            ...
    """

    def __init__(
        self,
        path: Optional[Path],
        stop_on_stale_lockfile: bool = False,
        logger=None,
    ):
        """Create a lockfile handle.

        Args:
            path: Path to the lockfile. ``None`` disables locking (no-op).
            stop_on_stale_lockfile: When True, refuse to start if the lockfile
                exists even if its PID is dead.
            logger: Optional logger override (defaults to the module logger).
        """
        self.path = Path(path) if path else None
        self.stop_on_stale_lockfile = stop_on_stale_lockfile
        self.log = logger or log
        self._acquired = False
        self._pid = os.getpid()

    def acquire(self) -> None:
        """Acquire the lock or raise LockError."""
        if self.path is None or self._acquired:
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)

        for attempt in (1, 2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                stale = self._handle_existing_lock()
                if stale and attempt == 1:
                    continue
                if stale:
                    raise LockError(
                        f"Could not acquire lock {self.path}: another process raced for it"
                    )
                return
            try:
                with os.fdopen(fd, "w") as handle:
                    handle.write(f"{self._pid}\n")
                    handle.write(f"{int(time.time())}\n")
            except OSError:
                try:
                    self.path.unlink()
                except OSError:
                    pass
                raise
            self._acquired = True
            return

    def _handle_existing_lock(self) -> bool:
        """Handle an existing lockfile.

        Returns:
            True if the stale lockfile was removed and acquisition should be
            retried, False if the lock is held by a live process.

        Raises:
            LockError: If the lock is held or a stale lock may not be replaced.
        """
        pid = self._read_pid()
        if pid is not None and _pid_alive(pid):
            raise LockError(
                f"Another snapback instance is already running (pid {pid}, lock {self.path})"
            )

        if self.stop_on_stale_lockfile:
            raise LockError(
                f"Stale lockfile {self.path} exists and stop_on_stale_lockfile is enabled"
            )

        self.log.warning(
            f"Warning: removing stale lockfile {self.path} "
            f"({'pid ' + str(pid) if pid is not None else 'unknown pid'})"
        )
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            raise LockError(f"Could not remove stale lockfile {self.path}: {e}") from e
        return True

    def _read_pid(self) -> Optional[int]:
        try:
            content = self.path.read_text()
        except OSError:
            return None
        first = content.strip().split("\n")[0].strip()
        try:
            return int(first)
        except (ValueError, IndexError):
            return None

    def release(self) -> None:
        """Release the lock if it is held by this process."""
        if not self._acquired or self.path is None:
            return
        try:
            pid = self._read_pid()
            if pid == self._pid:
                self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            self.log.warning(f"Warning: could not remove lockfile {self.path}: {e}")
        finally:
            self._acquired = False

    def __enter__(self) -> "LockFile":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
