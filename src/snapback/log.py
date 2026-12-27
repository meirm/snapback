"""Logging helpers for snapback.

Messages go to stdout (informational/warnings) or stderr (errors). When a
``logfile`` is configured, every message is also appended there with a
timestamp, which lets cron jobs keep a durable record of what happened.
"""

import os
import sys
import time
from pathlib import Path
from typing import Optional


class Logger:
    """Small stdout/stderr logger with optional file mirroring.

    Levels:
        0 - normal output
        1 - verbose (``-v``)
        2 - extra verbose (``-V``)
        3 - debug (``-D``)

    ``quiet`` (``-q``) suppresses informational/warning stdout output; errors
    still go to stderr and everything still goes to the log file.
    """

    def __init__(
        self,
        log_file: Optional[str] = None,
        quiet: bool = False,
        level: int = 0,
    ):
        """Create a logger.

        Args:
            log_file: Optional path to append timestamped messages to.
            quiet: When True, informational/warning messages are only written to
                the log file, not stdout.
            level: Verbosity level (0..3).
        """
        self.log_file = Path(log_file) if log_file else None
        self.quiet = quiet
        self.level = int(level or 0)

    def _same_as_stream(self, stream) -> bool:
        """True if the log file is the same target as ``stream``."""
        if not self.log_file:
            return False
        name = str(self.log_file).strip()
        if name in ("-", "/dev/stdout", "/dev/stderr"):
            return True
        try:
            file_stat = os.stat(self.log_file)
            stream_stat = os.fstat(stream.fileno())
        except (OSError, ValueError, AttributeError):
            return False
        return (file_stat.st_dev, file_stat.st_ino) == (
            stream_stat.st_dev,
            stream_stat.st_ino,
        )

    def _write_file(self, message: str, stream=None) -> None:
        if not self.log_file:
            return
        if stream is not None and self._same_as_stream(stream):
            return
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with self.log_file.open("a") as handle:
                handle.write(f"{stamp} {message}\n")
        except OSError:
            # Logging must never break a backup; fall back to stderr once.
            print(f"Warning: could not write to log file {self.log_file}", file=sys.stderr)

    def _emit(self, message: str, stream, quietable: bool = True) -> None:
        if quietable and self.quiet and stream is not sys.stderr:
            self._write_file(message, stream)
            return
        print(message, file=stream)
        self._write_file(message, stream)

    def info(self, message: str) -> None:
        """Log an informational message (stdout + log file)."""
        self._emit(message, sys.stdout, quietable=True)

    def warning(self, message: str) -> None:
        """Log a warning (stdout + log file)."""
        self._emit(message, sys.stdout, quietable=True)

    def error(self, message: str) -> None:
        """Log an error (stderr + log file; never suppressed by quiet)."""
        self._emit(message, sys.stderr, quietable=False)

    def debug(self, message: str, level: int = 1) -> None:
        """Log a debug line only when the verbosity level is high enough."""
        if self.level < level:
            return
        self._emit(message, sys.stdout, quietable=True)


class _LoggerProxy:
    """Delegates to the current logger singleton.

    Modules import ``log`` at import time; reconfiguring the logger between
    commands (e.g. after loading a config with a ``logfile``) must affect them
    without re-importing.
    """

    def __getattr__(self, name):
        return getattr(_current_logger, name)


_logger_instance = Logger()
_current_logger = _logger_instance
log = _LoggerProxy()


def get_logger() -> Logger:
    """Return the active logger."""
    return _current_logger


def configure_logging(
    log_file: Optional[str] = None,
    quiet: bool = False,
    level: int = 0,
) -> Logger:
    """Replace the active logger.

    Args:
        log_file: Optional path to append messages to.
        quiet: Suppress informational stdout output.
        level: Verbosity level (0 normal, 1 -v, 2 -V, 3 -D).

    Returns:
        The newly installed logger.
    """
    global _current_logger
    _current_logger = Logger(log_file=log_file, quiet=quiet, level=level)
    return _current_logger


def reset_logging() -> None:
    """Reset the active logger to the default (stdout only)."""
    configure_logging(None)
