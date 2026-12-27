"""Disk usage and change reporting for snapshots.

Sizes are reported both as *apparent* size (sum of ``st_size``) and as *disk*
size (``st_blocks * 512``). Hard links are counted once per scope: within a
snapshot, and globally across all snapshots for the "unique" total. That makes
``du`` show the real space a snapshot tree consumes instead of multiplying it by
the number of hard-linked copies.
"""

import os
from pathlib import Path
from typing import Optional

from .config import Config
from .snapshot import SnapshotManager
from .utils import is_internal_snapshot_dir, sort_snapshots_by_age


def human_size(size: Optional[float]) -> str:
    """Format a byte count in human-readable form."""
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "K", "M", "G", "T", "P"):
        if abs(value) < 1024 or unit == "P":
            if unit == "B":
                return f"{int(value)}B"
            return f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}P"


def _file_signature(st: os.stat_result) -> tuple:
    """Return a comparable signature for a file entry."""
    return (st.st_size, st.st_mtime_ns)


def _walk_entries(root: Path):
    """Yield (relative_path, lstat_result) for all non-directory entries."""
    for current_root, dirs, files in os.walk(root, followlinks=False):
        current = Path(current_root)
        # os.walk lists symlinks to directories in `dirs`; yield them as entries
        # and do not descend into them.
        for name in list(dirs):
            path = current / name
            if path.is_symlink():
                dirs.remove(name)
                rel = path.relative_to(root)
                yield rel, os.lstat(path)
        for name in files:
            path = current / name
            rel = path.relative_to(root)
            try:
                yield rel, os.lstat(path)
            except OSError:
                continue


def tree_usage(root: Path) -> dict:
    """Compute unique-inode usage for a directory tree.

    Returns:
        Dict with files, apparent_bytes, disk_bytes, inodes.
    """
    files = 0
    apparent = 0
    disk = 0
    seen_inodes: set = set()

    if not root.exists():
        return {
            "files": 0,
            "apparent_bytes": 0,
            "disk_bytes": 0,
            "inodes": 0,
        }

    for _rel, st in _walk_entries(root):
        files += 1
        key = (st.st_dev, st.st_ino)
        if key in seen_inodes:
            continue
        seen_inodes.add(key)
        apparent += st.st_size
        disk += getattr(st, "st_blocks", 0) * 512

    return {
        "files": files,
        "apparent_bytes": apparent,
        "disk_bytes": disk,
        "inodes": len(seen_inodes),
    }


def snapshot_usage(
    config: Config, dest: Optional[str] = None
) -> dict:
    """Compute usage for every rotation snapshot plus the unique total.

    Args:
        config: Loaded configuration.
        dest: Optional backup point destination to restrict the measurement to.

    Returns:
        Dict with ``base``, ``snapshots`` (list, newest first), ``unique``
        (inodes counted once across all snapshots), and ``sum`` (per-snapshot
        totals added together).
    """
    base = Path(config.target_base)
    manager = SnapshotManager(config)
    names = sort_snapshots_by_age(
        manager.list_snapshots(include_empty=True), config.intervals
    )

    snapshots = []
    global_inodes: set = set()
    unique_apparent = 0
    unique_disk = 0
    sum_apparent = 0
    sum_disk = 0

    for name in names:
        root = base / name
        if dest:
            root = root / dest.strip("/")
        usage = tree_usage(root)

        # Global unique usage: walk again and skip inodes already counted.
        if root.exists():
            for _rel, st in _walk_entries(root):
                key = (st.st_dev, st.st_ino)
                if key in global_inodes:
                    continue
                global_inodes.add(key)
                unique_apparent += st.st_size
                unique_disk += getattr(st, "st_blocks", 0) * 512

        sum_apparent += usage["apparent_bytes"]
        sum_disk += usage["disk_bytes"]
        snapshots.append({"name": name, **usage})

    return {
        "base": str(base),
        "dest": dest.strip("/") if dest else None,
        "snapshots": snapshots,
        "unique": {
            "apparent_bytes": unique_apparent,
            "disk_bytes": unique_disk,
            "inodes": len(global_inodes),
        },
        "sum": {
            "apparent_bytes": sum_apparent,
            "disk_bytes": sum_disk,
        },
    }


def usage_for_snapshot(
    config: Config, snapshot_name: str, dest: Optional[str] = None
) -> dict:
    """Compute usage for one snapshot (optionally broken down per destination)."""
    base = Path(config.target_base)
    snapshot_root = base / snapshot_name
    if dest:
        target = snapshot_root / dest.strip("/")
    else:
        target = snapshot_root

    result = {
        "snapshot": snapshot_name,
        "path": str(target),
        "dest": dest.strip("/") if dest else None,
        **tree_usage(target),
        "destinations": [],
    }

    if dest is None:
        for point in config.iter_sources():
            sub = (
                snapshot_root / point.dest
                if point.dest
                else snapshot_root
            )
            if not sub.exists():
                continue
            result["destinations"].append(
                {
                    "dest": point.dest or "<root>",
                    **tree_usage(sub),
                }
            )
    return result


def compare_snapshot_trees(newer: Path, older: Path) -> dict:
    """Compare two snapshot trees.

    Args:
        newer: Path to the newer snapshot (or subtree).
        older: Path to the older snapshot (or subtree).

    Returns:
        Dict with added/changed/deleted/unchanged file counts and byte deltas.
    """
    new_entries = {rel: st for rel, st in _walk_entries(newer)} if newer.exists() else {}
    old_entries = {rel: st for rel, st in _walk_entries(older)} if older.exists() else {}

    added = sorted(set(new_entries) - set(old_entries))
    deleted = sorted(set(old_entries) - set(new_entries))
    common = set(new_entries) & set(old_entries)

    changed = []
    unchanged = []
    for rel in sorted(common):
        new_st = new_entries[rel]
        old_st = old_entries[rel]
        if (new_st.st_dev, new_st.st_ino) == (old_st.st_dev, old_st.st_ino):
            unchanged.append(rel)
        elif _file_signature(new_st) != _file_signature(old_st):
            changed.append(rel)
        else:
            unchanged.append(rel)

    def total(paths, entries):
        return sum(entries[p].st_size for p in paths)

    return {
        "newer": str(newer),
        "older": str(older),
        "added_files": len(added),
        "changed_files": len(changed),
        "deleted_files": len(deleted),
        "unchanged_files": len(unchanged),
        "added_bytes": total(added, new_entries),
        "changed_bytes": total(changed, new_entries),
        "deleted_bytes": total(deleted, old_entries),
        "added": [str(p) for p in added],
        "changed": [str(p) for p in changed],
        "deleted": [str(p) for p in deleted],
    }


def default_report_pair(config: Config) -> tuple[str, str]:
    """Return the two newest snapshots with data as (newer, older)."""
    manager = SnapshotManager(config)
    names = [
        name
        for name in manager.list_snapshots(include_empty=False)
        if not is_internal_snapshot_dir(name)
    ]
    ordered = sort_snapshots_by_age(names, config.intervals)
    if len(ordered) < 2:
        raise ValueError(
            "Need at least two snapshots with data to report on; specify two snapshots explicitly"
        )
    return ordered[0], ordered[1]


def format_du_report(result: dict) -> list[str]:
    """Format the output of ``snapshot_usage`` as text lines."""
    lines = [f"Snapshot usage in {result['base']}:"]
    if result.get("dest"):
        lines.append(f"  (destination: {result['dest']})")
    lines.append("")
    for entry in result["snapshots"]:
        lines.append(
            f"  {entry['name']:12s} files={entry['files']:<7d} "
            f"apparent={human_size(entry['apparent_bytes']):>8s} "
            f"disk={human_size(entry['disk_bytes']):>8s}"
        )
    lines.append("")
    lines.append(
        f"  Unique (hard links counted once across snapshots): "
        f"apparent={human_size(result['unique']['apparent_bytes'])} "
        f"disk={human_size(result['unique']['disk_bytes'])}"
    )
    lines.append(
        f"  Sum of snapshots (hard links counted per snapshot): "
        f"apparent={human_size(result['sum']['apparent_bytes'])} "
        f"disk={human_size(result['sum']['disk_bytes'])}"
    )
    return lines


def format_single_du(result: dict) -> list[str]:
    """Format the output of ``usage_for_snapshot`` as text lines."""
    lines = [
        f"Snapshot {result['snapshot']}:",
        f"  files={result['files']} "
        f"apparent={human_size(result['apparent_bytes'])} "
        f"disk={human_size(result['disk_bytes'])}",
    ]
    if result["destinations"]:
        lines.append("")
        lines.append("By destination:")
        for entry in result["destinations"]:
            lines.append(
                f"  {entry['dest']:20s} files={entry['files']:<7d} "
                f"apparent={human_size(entry['apparent_bytes']):>8s} "
                f"disk={human_size(entry['disk_bytes']):>8s}"
            )
    return lines


def format_change_report(result: dict) -> list[str]:
    """Format the output of ``compare_snapshot_trees`` as text lines."""
    return [
        f"Comparing {result['newer']} (newer) against {result['older']} (older):",
        f"  added:     {result['added_files']} files, {human_size(result['added_bytes'])}",
        f"  changed:   {result['changed_files']} files, {human_size(result['changed_bytes'])}",
        f"  deleted:   {result['deleted_files']} files, {human_size(result['deleted_bytes'])}",
        f"  unchanged: {result['unchanged_files']} files",
    ]
