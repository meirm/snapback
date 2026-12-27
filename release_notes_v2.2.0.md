# Release Notes - snapback v2.2.0

## Overview

Version 2.2.0 closes the feature gap with **rsnapshot** while keeping snapback's
own strengths (restore/undel/tag/delete commands, project-local mode and
guardrails, gitignore awareness, Python packaging). Every change is additive:
existing `DIRS`/`TARGETBASE`/`RSYNC_PARAMS` configurations keep working, and most
`rsnapshot.conf` files can be read as-is (`snapback --config /etc/rsnapshot.conf
configtest`).

---

## Highlights

### Configurable retention intervals
- Ordered interval list via `retain <name> <count>`; defaults remain
  hour=24 / day=8 / week=5 / month=13 (50 slots).
- Custom names are supported and get their own command:
  `snapback run alpha`.
- Rotation rewritten around the interval list: oldest slot retired, slots shift
  by move, and only the previous interval's oldest slot is promoted into slot 0
  (no duplicate promotions, no cross-tier side effects).
- `snapback init` creates the slots for the configured intervals; re-run it
  after changing `retain`.

### Locking and safe deletion
- PID lockfile with stale detection (`lockfile`, `stop_on_stale_lockfile`),
  held by all backup, rotation and recovery commands.
- `use_lazy_deletes 1`: the oldest slot is moved aside (`_delete.<pid>.<name>-<n>`)
  and deleted only after a successful backup; failures preserve it and the next
  successful run sweeps leftovers.
- Non-zero exit codes when rsync, a backup point or a required hook fails.

### Hooks and command backup points
- `cmd_preexec` / `cmd_postexec` (with `stop_on_postexec_error`) around the
  lowest-interval backup.
- `backup_exec <command> [optional|required]` runs arbitrary commands in
  configured order among backup points.
- `backup_script <script> <dest> [optional|required]` runs a script in
  `<TARGETBASE>/tmp` and rsyncs its output into `<slot>/<dest>`.
- **Local mode safety:** hooks are disabled in project-local mode unless
  `allow_local_hooks 1` is set (a cloned `./.snapshotrc` cannot execute commands
  silently).

### `sync_first` and `snapback sync [dest]`
- `sync_first 1` decouples rsync from rotation: `snapback sync` fills
  `<TARGETBASE>/.sync` (seeding from the current snapshot with hard links when
  missing), and the lowest interval command only rotates and moves `.sync` to
  slot 0.
- Optional `dest` argument syncs a single backup point.
- A failed sync keeps the previous `.sync` content and exits non-zero.

### Remote (SSH) backup points
- `backup user@host:/path host/path/` (and `host:/path`, `host::module`,
  `rsync://…`), with `cmd_ssh` and `ssh_args`.
- Remote points require an explicit destination and are rejected in
  project-local mode and in `DIRS`.
- `one_fs 1` adds `-x`; every rsync run now passes `--numeric-ids`.
- `recover`/`undel` remain local-only and skip remote points with a warning.

### `link_dest 1`
- Uses rsync `--link-dest` instead of `cp -al` for the lowest interval; with
  `sync_first` the staging directory is built as `.sync.new` and swapped
  atomically on success.
- `configtest` warns when both `link_dest 1` and an explicit `cmd_cp` are set.

### rsnapshot configuration compatibility
- Recognized directives/aliases: `snapshot_root`, `config_version`, `retain`/
  `interval`, `backup` (including comma-separated `exclude=a,exclude=b` and
  `+rsync_long_args=…` / `+rsync_short_args=…` / `one_fs=1`), `backup_script`,
  `backup_exec`, `exclude`/`include`/`exclude_file`/`include_file`,
  `cmd_cp`/`cmd_rsync`/`cmd_ssh`/`ssh_args`, `rsync_short_args`,
  `rsync_long_args`, `rsync_numtries`/`rsync_wait_between_tries`,
  `lockfile`/`stop_on_stale_lockfile`, `use_lazy_deletes`, `sync_first`,
  `link_dest`, `one_fs`, `verbose`/`loglevel`/`logfile`, `include_conf`,
  `no_create_root`.
- `cmd_rm`/`cmd_logger`/`cmd_du`/`cmd_rsnapshot_diff` are accepted and ignored
  (reported by `configtest`); `linux_lvm_*` is rejected with a clear message.
- Line continuations, tab or space separators, and unknown-directive typo
  suggestions are supported.
- `--relative` (rsnapshot's default) is honored, allowing multiple backup points
  to share a destination prefix.

### Operations and CLI
- `snapback configtest [--json]` validates configuration, intervals, backup
  points, destination collisions, binaries and notes about migrated directives.
- `logfile` writes timestamped logs while still printing to stdout/stderr.
- `retries` / `retry_wait` retry failing rsync runs.
- `snapback du [snapshot] [--dest] [--json]` reports inode-aware apparent and
  disk usage; `snapback report [a b] [--json]` reports added/changed/deleted
  files.
- `snapback diff-snapshots <a> <b> [path]` exposes snapshot-to-snapshot diffs.
- Global `-v`/`-V`/`-D`/`-q` flags; `verbose`/`loglevel` config directives map
  onto the same levels.
- `cmd_cp none` forces the built-in Python hard-link copy, which now preserves
  symlinks (symlinked directories are no longer turned into empty directories).

---

## Behavior Changes to Note

| Change | Impact |
| --- | --- |
| `--numeric-ids` is always passed to rsync | Ownership is preserved by uid/gid rather than name lookup (correct for root/remote backups). Override with `RSYNC_PARAMS` or per-point `rsync_args` if needed. |
| Lockfile enabled by default (`<TARGETBASE>/.snapback.lock`) | A second concurrent run exits non-zero with a clear message. Use `lockfile none` to disable. |
| Hooks disabled in project-local mode by default | Add `allow_local_hooks 1` to `./.snapshotrc` to enable `cmd_preexec`/`cmd_postexec`/`backup_exec`/`backup_script` in local mode. |
| `backup_exec` is a plain command (no destination) | Matches rsnapshot; use `backup_script` (or a shell redirect in the command) to write files into the snapshot. |
| `backup_script` executes with cwd = `<TARGETBASE>/tmp` | The script writes into its working directory; snapback rsyncs that into `<slot>/<dest>`. |
| Weekly/daily promotion order | Daily retires `day-7`; weekly promotes it. Run `weekly` before `daily` (the documented crontab already does). |
| Unknown config directives are errors | Typos are caught; `configtest` suggests the nearest known directive. |
| Destination collisions rejected | Give same-named sources distinct destinations (`backup <src> <dest>`); with `--relative` shared prefixes are allowed. |

---

## Testing

- **376 tests** (368 unit + 8 integration), all passing.
- New integration lane (`pytest -m integration tests/integration`, `make
  test-integration`) runs the real `rsync`/`cp` binaries and covers:
  `link_dest` with a single existing snapshot, unreachable remote host keeping
  the previous snapshot + deferred delete, `sync_first` ordering with failure
  injection, lazy-delete ordering, exclude/include precedence, and `cp -al` vs
  Python fallback equivalence.
- CI adds an `integration` job on `ubuntu-latest` and `macos-latest`
  (Python 3.12) alongside the existing 3.10/3.11/3.12 unit matrix.
- New test files: `test_rotation_intervals.py`, `test_hardlink_copy.py`,
  `test_lock.py`, `test_config_directives.py`, `test_hooks.py`,
  `test_sync_first.py`, `test_remote.py`, `test_rsnapshot_compat.py`,
  `test_link_dest.py`, `test_report.py`, `test_cli_flags.py`, `test_fakebin.py`,
  `tests/integration/*`.

---

## Upgrade Notes

- No configuration migration is required for existing snapback configs.
- Existing rsnapshot configs: run `snapback --config /path/to/rsnapshot.conf
  configtest` first; review the reported notes (ignored `cmd_*` directives,
  `no_create_root`) and confirm the `--relative` layout matches your expectation.
- After changing `retain` counts/names, run `snapback init` to create the new
  slots.
- If you script backups with cron, consider `use_lazy_deletes 1` and
  `logfile`; both are optional.
