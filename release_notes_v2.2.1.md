# Release Notes - snapback v2.2.1

## Overview

Version 2.2.1 is a data-safety and diagnostics release. It fixes the shared
failure modes identified in the rsnapshot triage (`docs/rsnapshot-open-pr-triage.md`):
metadata corruption through default `cp -al` hard links (#344), partially-written
`.sync` staging promoted to a snapshot (#42), history erosion from repeated
higher-interval rotations (#141), silent rsync failures and hard-link errors
(#377/#350/#316), and missing filesystem capability checks.

All changes are backwards compatible with 2.2.0 configurations except:
**`link_dest` is now enabled by default** (set `link_dest 0` to keep `cp -al`).

---

## Fixes

### 1. `link_dest` is the safe default (rsnapshot issue #344)
- `link_dest` now defaults to `1`; the lowest interval is built with rsync
  `--link-dest` instead of a `cp -al` hard-link copy.
- Why: `cp -al` shares inodes between consecutive snapshots, so a GNU rsync `-a`
  run that only changes mode/owner updates the shared inode in place and alters
  older snapshots. With `--link-dest`, rsync copies the file instead of linking
  it when attributes differ.
- `link_dest 0` restores the previous `cp -al` behaviour; `configtest` prints a
  warning about the metadata caveat in that mode.
- New integration test (Linux/GNU-rsync) verifies older snapshot metadata is
  preserved after a `chmod`-only change.

### 2. Atomic staging for every `snapback sync` mode (rsnapshot issue #42)
- `snapback sync` now always builds the new content in `.sync.new` and swaps it
  into `.sync` only after every backup point succeeds.
  - `link_dest` mode: rsync `--link-dest` from `.sync` (or the lowest snapshot).
  - `link_dest 0`: `.sync.new` is seeded as a hard-link copy first.
- A failed sync discards `.sync.new` and leaves the previous `.sync`
  byte-identical; `hourly` can only promote a fully successful sync. If `.sync`
  does not exist yet (first run), `hourly` refuses to rotate until a sync
  succeeds.
- A `cmd_postexec` failure still sets a non-zero exit code but no longer throws
  away a successfully synced staging directory.
- Staging preparation errors (hard-link copy failure) are recorded as failures
  and keep the previous `.sync`.

### 3. Rotation guard for higher intervals (rsnapshot issue #141)
- A higher interval (`daily`, `weekly`, `monthly`, custom) now rotates only when
  the previous interval's oldest slot exists and is non-empty (init-created
  empty placeholders count as empty).
- If there is nothing to promote, the rotation is skipped with a warning and exit
  code 0, preserving all existing slots. Running `snapback daily` twice without a
  new `hourly` no longer retires `day-7` and leaves `day-0` empty.
- New directive `rotate_empty_intervals 1` forces the old unconditional rotation.

### 4. Error diagnostics and hard-link failure handling (rsnapshot #377/#350/#316)
- Failed rsync/`backup_script`/recovery commands now include the captured
  `stderr`/`stdout` in the log and in the recorded failure message (before: only
  "returned non-zero exit status N"). Recovery captures rsync output and logs it
  on success as well.
- Retry warnings include the command's diagnostic text.
- A failure creating the new lowest slot (e.g. `cp -al` fails on CIFS) is caught:
  the partial slot is removed, the failure is recorded, deferred lazy-deleted
  slots are preserved, and remaining backup points are skipped.
- The Python hard-link fallback no longer silently copies files when the
  filesystem rejects hard links (`EPERM`, `ENOTSUP`, `EXDEV`, `EMLINK`): it fails
  with an actionable error naming the directory.
- New `cmd_cp copy` explicitly allows full file copies on filesystems without
  hard-link support (`cmd_cp none` keeps hard-link-only behaviour).
- New `utils.probe_filesystem()` checks writability, hard-link support and case
  sensitivity:
  - `snapback configtest` reports probe results (error when hard links are
    unsupported unless `cmd_cp copy`; warning for case-insensitive filesystems)
    and includes them in `--json`.
  - `snapback init` refuses to create the snapshot tree on a filesystem without
    hard-link support (unless `cmd_cp copy`).

---

## Testing

- **408 tests** (400 unit + 8 integration), all passing.
- New tests: `tests/test_rotation_guard.py` (9), `tests/test_robustness.py` (14),
  `tests/integration/test_metadata_preservation.py`, plus new cases in
  `tests/test_sync_first.py` (partial-failure shim for both `link_dest` modes,
  non-link_dest atomic swap/inode sharing, postexec swap, staging seed failure)
  and `tests/test_link_dest.py` (default, configtest warning).
- CI matrix and integration job unchanged (ubuntu + macos, Python 3.10-3.12).

---

## Behaviour changes to note

| Change | How to keep old behaviour |
| --- | --- |
| `link_dest` defaults to `1` | Set `link_dest 0` in the config |
| Higher intervals skip rotation when the promotion source is missing/empty (exit 0 + warning) | Set `rotate_empty_intervals 1` |
| Python hard-link fallback fails on filesystems without hard links instead of copying | Set `cmd_cp copy` to allow full copies |
| `snapback sync` requires a successful sync before `hourly` will rotate (`sync_first 1`) | Re-run `snapback sync`; no data is rotated on failure |

---

## Upgrade notes

- No migration required. Review `link_dest` if you relied on `cp -al` hard-link
  copies (e.g. tooling that expects `cp`-created hard links or specific inode
  reuse across `cmd_cp`).
- Run `snapback configtest` after upgrading: it now probes `TARGETBASE` and
  reports new notes/warnings.
- Remaining rsnapshot triage items (WP5–WP7: per-point quoted rsync args,
  `include_conf` overrides/directories, small parity/UX fixes) are planned for
  2.3.0; see `docs/rsnapshot-open-pr-triage.md`.
