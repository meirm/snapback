"""Logging helpers for snapback.

Messages go to stdout (informational/warnings) or stderr (errors). When a
``logfile`` is configured, every message is also appended there with a
timestamp, which lets cron jobs keep a durable record of what happened.
"""

import sys
import time
from pathlib import Path
from typing import Optional


class Logger:
    """Small stdout/stderr logger with optional file mirroring."""

    def __init__(self, log_file: Optional[str] = None, quiet: bool = False):
        """Create a logger.

        Args:
            log_file: Optional path to append timestamped messages to.
            quiet: When True, informational messages are only written to the
                log file, not stdout.
        """
        self.log_file = Path(log_file) if log_file else None
        self.quiet = quiet

    def _write_file(self, message: str) -> None:
        if not self.log_file:
            return
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with self.log_file.open("a") as handle:
                handle.write(f"{stamp} {message}\n")
        except OSError:
            # Logging must never break a backup; fall back to stderr once.
            print(f"Warning: could not write to log file {self.log_file}", file=sys.stderr)

    def _emit(self, message: str, stream, always_stdout: bool = True) -> None:
        if always_stdout or not self.quiet:
            print(message, file=stream)
        self._write_file(message)

    def info(self, message: str) -> None:
        """Log an informational message (stdout + log file)."""
        self._emit(message, sys.stdout, always_stdout=True)

    def warning(self, message: str) -> None:
        """Log a warning (stdout + log file)."""
        self._emit(message, sys.stdout, always_stdout=True)

    def error(self, message: str) -> None:
        """Log an error (stderr + log file)."""
        self._emit(message, sys.stderr, always_stdout=True)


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


def configure_logging(log_file: Optional[str] = None, quiet: bool = False) -> Logger:
    """Replace the active logger.

    Args:
        log_file: Optional path to append messages to.
        quiet: Suppress informational stdout output.

    Returns:
        The newly installed logger.
    """
    global _current_logger
    _current_logger = Logger(log_file=log_file, quiet=quiet)
    return _current_logger


def reset_logging() -> None:
    """Reset the active logger to the default (stdout only)."""
    configure_logging(None)
