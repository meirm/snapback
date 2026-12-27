"""Helpers for building fake executables used by tests.

Shims are small POSIX shell scripts that record their argv to a log file and
exit with a chosen status. They let tests exercise command-building and
process-orchestration paths (hooks, ssh transport, cp fallback, retries) without
depending on real remote hosts or touching system binaries.
"""

import os
from pathlib import Path
from typing import Optional


def make_shim(
    shim_dir: Path,
    name: str,
    *,
    exit_code: int = 0,
    log: Optional[Path] = None,
    stdout: str = "",
    stderr: str = "",
    script_body: str = "",
) -> Path:
    """Create an executable shell shim that logs its argv.

    Args:
        shim_dir: Directory where the shim is written; also the default log dir.
        name: Executable file name.
        exit_code: Exit status returned by the shim.
        log: File to append one argv line to (default: <shim_dir>/<name>.log).
        stdout: Text the shim prints to stdout.
        stderr: Text the shim prints to stderr.
        script_body: Extra shell lines inserted before the exit (useful for
            creating files or emulating a remote command). Has access to "$@"
            and the variable LOG set to the log path.

    Returns:
        Path to the created executable.
    """
    log = log or (shim_dir / f"{name}.log")
    lines = [
        "#!/bin/sh",
        f'LOG="{log}"',
        'printf \'%s\\n\' "$*" >> "$LOG"',
    ]
    if stdout:
        lines.append("cat <<'__SNAPBAK_STDOUT__'")
        lines.append(stdout.rstrip("\n"))
        lines.append("__SNAPBAK_STDOUT__")
    if stderr:
        lines.append("cat >&2 <<'__SNAPBAK_STDERR__'")
        lines.append(stderr.rstrip("\n"))
        lines.append("__SNAPBAK_STDERR__")
    if script_body:
        lines.append(script_body.rstrip("\n"))
    lines.append(f"exit {exit_code}")

    shim_dir.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    path = shim_dir / name
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o755)
    return path


def read_shim_log(shim_dir: Path, name: str) -> list[list[str]]:
    """Read recorded argv lines for a shim.

    Args:
        shim_dir: Directory the shim was created in.
        name: Shim / log base name.

    Returns:
        List of argv lists (one per invocation); empty if the shim never ran.
    """
    log = shim_dir / f"{name}.log"
    if not log.exists():
        return []
    entries = []
    for line in log.read_text().splitlines():
        if line.strip():
            entries.append(line.split())
    return entries


def path_with_shims(shim_dir: Path) -> str:
    """Return a PATH value that looks in shim_dir before the existing entries."""
    return str(shim_dir) + os.pathsep + os.environ.get("PATH", "")
