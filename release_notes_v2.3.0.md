# Release Notes - snapback v2.3.0

## Overview

Version 2.3.0 completes the rsnapshot triage remediation plan
(`docs/rsnapshot-open-pr-triage.md`): WP5–WP7. It fixes quote handling for
per-point rsync options (#327), adds `include_conf` override semantics and
directory includes (#330/#151), and lands the remaining parity/UX fixes
(`filter_file`, `postexec_after_lazy_delete`, stream logfiles, `TARGETBASE`
normalisation, quoted `ssh_args` regression coverage).

All changes are additive; 2.2.x configurations keep working.

---

## Features & Fixes

### Quote-preserving per-point rsync options (rsnapshot issue #327)
- `backup` option values now keep quoted spaces as a single rsync argument:
  - `rsync_args=--exclude="foo bar"` → `--exclude=foo bar`
  - `+rsync_long_args="--rsync-path=sudo rsync"` → one argument
- Repeated option keys accumulate; comma-separated options split on unquoted
  commas only, so quoted patterns with spaces/commas work:
  `exclude="cache dir",exclude=*.tmp`.
- Quoted source/destination and `exclude_file` paths supported.
- Real-rsync test confirms `--exclude="foo bar"` filters a file named
  `foo bar`.

### `include_conf` overrides and directories (rsnapshot issues #330, PR #151)
- A later `retain <name> <count>` overrides the earlier count for that interval
  while keeping its position — so a shared base config can be included and tuned
  per instance. Overrides are reported as `configtest` notes (last wins within a
  file and across `include_conf`).
- `include_conf <dir>` parses every non-hidden file in the directory in sorted
  order; subdirectories and dotfiles are skipped. Values, backup points,
  intervals and settings are merged in order; empty directories are noted;
  invalid files fail with their path.

### `filter_file` (rsnapshot PR #16)
- New `filter_file <path>` directive passes rsync `--filter=merge <path>`.
  Repeatable and merged through `include_conf`.

### `postexec_after_lazy_delete` (rsnapshot issue #99)
- New `postexec_after_lazy_delete 0|1` (default `0`, rsnapshot-compatible).
- When `1`, `cmd_postexec` runs after lazy-delete cleanup (oldest slot actually
  deleted) in the lowest interval, and after the `.sync` swap in `sync`.

### Logfile standard streams (rsnapshot issue #324)
- `logfile /dev/stdout`, `/dev/stderr` and `-` are accepted in both global and
  local mode. The logger detects same-target streams and skips duplicate,
  timestamped mirroring — each message appears once.

### Path normalisation (rsnapshot issue #333)
- Trailing slashes are stripped from `TARGETBASE` (and `snapshot_root` already
  was), so derived paths (lockfile, snapshot slots) never contain `//`.

### `ssh_args` quoting regression coverage (rsnapshot issue #258)
- The existing quoting behaviour is locked in by a test that runs a real
  backup through a fake `ssh` shim and asserts
  `-o "ProxyCommand=ssh -W %h:%p jump"` arrives at ssh as one argument.

---

## Testing

- **439 tests** (431 unit + 8 integration), all passing.
- New test files: `tests/test_option_quoting.py` (9),
  `tests/test_include_conf.py` (9), `tests/test_small_parity.py` (13), plus a
  new `ssh_args` test in `tests/test_remote.py`.
- CI matrix (3.10–3.12) and real-binary integration job (ubuntu + macos)
  unchanged.

---

## Behaviour changes to note

| Change | Notes |
| --- | --- |
| Duplicate `retain` in one file no longer errors | Last value wins, with a `configtest` note |
| `include_conf` accepts directories | Non-hidden files parsed in sorted order |
| Same-file logfile mirroring skipped | `logfile /dev/stdout` etc. print once with no timestamped duplicate |
| `postexec_after_lazy_delete 1` changes postexec timing | Default remains before cleanup (rsnapshot-compatible) |

---

## Upgrade notes

- No configuration migration required.
- Run `snapback configtest` to see new notes (retain overrides, filesystem
  probe) and confirm `filter_file` paths.
- Remaining rsnapshot open items are tracked as deliberate non-goals (LVM,
  Btrfs subvolumes, `cmd_mkbackupdir`, EPM packaging, `rsnapshot-copy`) in
  `docs/rsnapshot-open-pr-triage.md`.
