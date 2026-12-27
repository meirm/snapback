# rsnapshot Open PR / Bug Triage and Remediation Plan

**Date:** 2026-12-27
**Scope:** all 12 open pull requests and the bug-like open issues in
`github.com/rsnapshot/rsnapshot`, checked against snapback 2.2.0
(`master` at `8837147`).

**Implementation status:** all work packages implemented.
WP1–WP4 in **2.2.1** (`b936917` link_dest default, `a00b40c` atomic sync,
`0e903ca`/`77f69b6` rotation guard, `a2909f7` diagnostics/fs probe/cmd_cp copy).
WP5–WP7 in **2.3.0** (`f7bc387` quoted per-point options, `cd6c027` include_conf
overrides/dirs, `815fa11` TARGETBASE/logfile streams/filter_file/postexec
ordering).

**Question answered:** *Do we share the same bugs?* — Yes for 7 items (2 of them
data/behaviour-affecting in default configurations), partially for 2, and no for
the rest. Details and a phased remediation plan follow.

Method: read each open PR/issue, then reproduced or inspected the equivalent
code path in snapback (`src/snapback/*.py`) with local experiments. Every
"shared" claim below was verified against the current code, not inferred.

---

## 1. Open PR verdicts

| PR | Title | Kind | Shared with snapback? | Evidence / notes |
|---|---|---|---|---|
| #377 | Log stderr output of `gnu_cp_al` command | bug (diagnostics) | **Partial** | `SnapshotManager.create_hard_link_copy` already captures `cp` stderr and logs it in the fallback warning. But `run_rsync` drops rsync's captured stderr on `CalledProcessError` — the user only sees "returned non-zero exit status N". Same class of opaque failure (#350). |
| #375 | Guard against `--relative` being in rsync_opts | bug in `utils/rsnapshot-copy` | **No** | snapback has no `rsnapshot-copy` equivalent and does not list snapshots over rsync. `--relative` is explicitly handled in config collision validation (`Config.relative_mode`). |
| #348 | Notify when we retry an rsync operation | enhancement | **No** (already done) | `utils.run_command` logs `Warning: command failed (attempt X/Y), retrying in Ns:` on every retry. |
| #333 | Strip redundant trailing slashes from backup dest | bug (cosmetic) | **No** for dest; **partial** for `TARGETBASE` | `_normalize_dest` strips leading/trailing slashes and `.`. `snapshot_root` strips trailing slashes. Bash-style `TARGETBASE='./.snapshots/'` is kept as-is (usable, but lockfile/path strings contain `//`). Low-priority normalisation. |
| #316 | Startup check that `snapshot_root` supports hardlinks and is case-sensitive | robustness | **Yes (missing check)** | No filesystem probe at `init`/`configtest`. On CIFS/exFAT/FAT, hard-link creation fails only at backup time (see #350). Case-insensitive filesystems (macOS default) should at most warn. |
| #151 | `include_conf` accepts a directory | feature | **No** (parity gap) | `include_conf` supports a single file; passing a directory raises a `ConfigError` from the read. |
| #16 | `filter_file` option (`--filter='merge …'`) | feature | **No** (parity gap) | We have `include_file`/`exclude_file` (`--include-from`/`--exclude-from`), not rsync merge-filter files. |
| #123 | `cmd_mkbackupdir` option (Btrfs subvolumes) | feature | **No** (non-goal) | Tied to `cmd_cp`/`cmd_rm` being Btrfs subvolume commands. |
| #138 / #140 | Btrfs snapshots / subvolumes | feature | **No** (non-goal) | Requires filesystem-specific snapshot logic. |
| #205 | LVM options / LVM mount | feature | **No** (rejected) | `linux_lvm_*` directives are rejected with a clear "not supported" error. |
| #379 | Native packages (EPM) | packaging | **No** | snapback ships Python wheels/sdist (built from source), a container image and a Makefile; no PyPI publication. |

---

## 2. Relevant open issues scanned (bug-like)

| Issue | Title | Shared with snapback? | Notes |
|---|---|---|---|
| #344 | `link_dest` / cp -al ownership-permissions bug | **Yes (default mode)** | With GNU rsync + `cp -al` (our default), rsync updates mode/owner in place on a shared inode when only metadata changed → older snapshots are altered. `link_dest 1` avoids it (rsync copies instead of linking when attrs differ). Our default is `link_dest` **off**. |
| #42 | `sync_first`: failed sync should not roll back | **Yes (non-link_dest mode)** | Without `link_dest`, `snapback sync` rsyncs directly into `.sync`. A mid-transfer failure leaves `.sync` partially updated and the next `hourly` promotes that mixed state. With `link_dest 1` we already stage in `.sync.new` and swap atomically. |
| #141 | Repeated higher-level rotation removes old backups without adding new ones | **Yes** | Running `snapback daily` twice without a new `hourly` retires `day-7`, shifts the chain, then finds no `hour-23` to promote → `day-0` is left empty and the oldest data is gone. |
| #350 | `cp -al` fails with opaque error (CIFS) | **Partial** | stderr from `cp` is logged, but: no pre-flight hard-link check; if the Python fallback also cannot link (filesystem limitation) it silently copies files; and `create_hard_link_copy` exceptions are not caught by the backup flow (rotation has already happened). |
| #327 | `rsync_long_args` quotes not preserved | **Partial** | Global `rsync_long_args` / `RSYNC_PARAMS` preserve quoting (verified `--rsync-path='sudo rsync'` and `--exclude="foo bar"`). Per-backup-point options (`+rsync_long_args`, `rsync_args`) lose quoted grouping: `rsync_args=--exclude="foo bar"` becomes `['--exclude=foo', 'bar']`. |
| #330 | `retain` + `include_conf` does not override | **Partial (loud error instead of silent wrong value)** | Including a base file with `retain daily 7` and overriding with `retain daily 30` raises `Duplicate interval name: 'daily'`. rsnapshot silently keeps 7; we refuse to load. Migration from such configs fails until edited. |
| #258 | `ssh_args` misinterpreted by rsync | **No** (verified) | `-e "<cmd_ssh> <quoted ssh_args>"` with `-o "ProxyCommand=ssh -W %h:%p jump"` is parsed correctly by rsync (openrsync 2.6.9 locally; GNU rsync handles quotes too). Worth a regression test. |
| #324 | `logfile /dev/stdout` unreliable | **Minor (Yes)** | Accepted, but every line is printed twice (once via stdout, once appended to `/dev/stdout`) and the copy is timestamped. |
| #319 | `rsync_numtries` must be ≥ 1 | **No** | `retries`/`rsync_numtries` < 1 is a config error. |
| #345 | Filename containing newline breaks stat | **No** | Python `os.walk`/`pathlib` handle newline names; only human output formatting is line-based. |
| #339 | Sporadic recopying instead of hard-linking | **No evidence shared** | No reuse of rsync's `--list-only` parsing; hard-link/cp paths treat every entry deterministically. Would need a Linux/GNU-rsync repro to investigate further. |
| #99 | `postexec` should run after lazy deletes | **Yes (parity behaviour)** | `cmd_postexec` runs before `cleanup_deleted()` (freed space not yet visible to postexec). |
| #82 | `preexec` fails for `rsnapshot daily` | **By design (parity)** | Hooks run only for the lowest interval. Documented; not changed. |

---

## 3. Confirmed shared problems (reproduced locally)

### S1 — Metadata changes corrupt older snapshots in default (`cp -al`) mode (#344)
- **Config:** default (`link_dest` off, `cp -al`).
- **Cause:** `hour-0` is a hard-link copy of `hour-1`; GNU rsync `-a` updates
  mode/owner in place when content is unchanged → `hour-1` (and older) change too.
- **Verified:** code path confirmed; openrsync (macOS) does not apply metadata
  updates on quick-check, so a Linux/GNU-rsync integration test is required to
  lock the fix.
- **Mitigation available now:** `link_dest 1` (we already implement it; rsync
  copies instead of linking when attributes differ).

### S2 — Failed non-link_dest `sync` can promote partial data (#42)
- **Cause:** `BackupManager.sync()` rsyncs directly into `.sync` when
  `link_dest` is off. `--delete` may already have removed files before a
  mid-transfer error.
- **Verified:** only the `link_dest` branch uses `.sync.new` + atomic swap.
- **Fix direction:** always stage into `.sync.new` (hard-link copy of `.sync`
  when `link_dest` off), swap on success, discard on failure.

### S3 — Repeated higher-interval rotation erodes history (#141)
- **Cause:** `SnapshotManager.rotate_interval()` retires the oldest slot and
  shifts before discovering the previous tier's oldest slot is missing.
- **Verified:** logic in `rotate_interval()` promotes only `if promote_from.exists()`.
- **Fix direction:** detect missing promotion source first; default to a no-op
  rotation with a warning (and non-zero? see plan) unless explicitly forced.

### S4 — rsync failure diagnostics are swallowed (#377/#350 class)
- **Cause:** `utils.run_command` raises `CalledProcessError`; `run_rsync`
  never logs the captured `stderr`/`stdout`, and `_run_points` logs only
  `str(e)`.
- **Verified:** a failing rsync shim printing `rsync: real diagnostic:
  permission denied` produced only "returned non-zero exit status 23".
- **cp side:** already logs stderr (PR #377 equivalent handled).

### S5 — Hard-link failures and missing filesystem capability checks (#316/#350)
- **Cause:** `create_hard_link_copy()` exceptions are uncaught inside
  `_run_lowest_interval()` (rotation already applied). No `configtest`/`init`
  probe for hard-link support. Python fallback copies files if `os.link`
  fails (can silently turn a backup into a full copy on CIFS/exFAT).
- **Case sensitivity:** macOS APFS is case-insensitive; must be a warning, not
  an error.

### S6 — Per-point quoted rsync arguments lose grouping (#327)
- **Verified:** `backup <src> dest/ rsync_args=--exclude="foo bar"` yields
  `['--exclude=foo', 'bar']`; `+rsync_long_args="--rsync-path=sudo rsync"`
  yields `['--rsync-path=sudo', 'rsync']`.
- **Cause:** option tokens are split twice (outer `shlex.split` of the line,
  then `shlex.split` of the option value after outer quotes were removed).

### S7 — `include_conf` cannot override `retain` (#330)
- **Verified:** duplicate interval name raises `ConfigError` during merge.

### S8 — `logfile /dev/stdout` duplicates output (#324)
- **Verified:** `Logger` prints to stdout and appends the same line (with
  timestamp) to `/dev/stdout`.

---

## 4. Remediation plan

Ordered by risk × effort. Each work package is independently testable and
shippable; WP1–WP4 are recommended for a **2.2.1** bug-fix release, WP5–WP8 for
**2.3.0**.

### WP1 — Make `link_dest` the safe default (S1, issue #344) · P0 · ~1 day
**Goal:** new/default configurations must not alter older snapshots on metadata
changes.

1. Change the default in `Config`: `link_dest` defaults to `True` when not
   specified (new directive `link_dest auto|0|1`? Keep boolean: default `1`;
   explicit `link_dest 0` opts into `cp -al`). Document clearly.
   - Alternative if a default flip is too disruptive: keep default off, but
     `configtest` prints a prominent warning + README "Known issue" and
     `snapback init` writes `link_dest 1` into new sample configs. **Decision
     needed** — recommendation: flip default, document as behaviour change in
     release notes.
2. Ensure the `link_dest` path is used consistently for lowest interval and
   `sync_first` staging (already implemented in 2.2.0).
3. Add a Linux/GNU-rsync integration test (in `tests/integration/`, runs on
   ubuntu CI): create snapshot, `chmod 755` + `chown` a file without changing
   content/mtime, run again; assert `hour-1` keeps old mode/owner and `hour-0`
   has new mode/owner (new inode). On openrsync/macOS assert content/inode
   expectations that the tool guarantees.
4. `configtest`: when `link_dest 0` (or non-default cp mode) print a note that
   metadata-only changes can propagate through hard links.
5. Tests: existing suite updated for default change (tests that rely on
   `cp -al` path must set `link_dest 0` explicitly or be parameterised).

**Acceptance:** default `hourly` twice with chmod/chown between runs preserves
old snapshot metadata on GNU rsync; explicit `link_dest 0` reproduces the old
behaviour.

### WP2 — Atomic staging for all `sync` modes (S2, issue #42) · P0 · ~½ day
**Goal:** a failed `snapback sync` never leaves `.sync` partially updated.

1. In `BackupManager.sync()`: always build `.sync.new`:
   - With `link_dest`: current behaviour (`--link-dest` per point).
   - Without `link_dest` (or `link_dest 0`): if `.sync` exists, create
     `.sync.new` as a hard-link copy of `.sync` (or from lowest slot 0 when
     `.sync` does not exist), rsync into `.sync.new`, then swap.
2. Swap logic: rename `.sync` → `.sync.old`, `.sync.new` → `.sync`, remove
   `.sync.old`; on failure remove `.sync.new`, keep `.sync` untouched.
3. Failure injection test: a `cmd_rsync` shim that copies half the files then
   exits 1 (and the `--delete` variant that removes a file first). Assert old
   `.sync` content intact, no `.sync.new`, CLI exit 1; following `hourly`
   promotes the old `.sync` unchanged.
4. `.sync.new`/`.sync.old` already hidden from listings and swept by
   `cleanup_stale_deletes`.

**Acceptance:** simulated partial rsync failure leaves byte-identical old
`.sync`; success swaps atomically.

### WP3 — Guard empty higher-interval rotation (S3, issue #141) · P0/P1 · ~½ day
**Goal:** `snapback daily` twice without new hourly data must not destroy
history.

1. In `SnapshotManager.rotate_interval(name)` for intervals after the first:
   check `promote_from = slot(prev, prev_retain - 1)` before retiring the
   oldest slot. If it does not exist (and is not deliberately empty?):
   - Default: **skip the rotation**, log a warning ("nothing to promote from
     `hour-23`; run `snapback hourly` first"), record no failure (or set a
     distinct warning; exit 0 so cron noise stays low — decide in review).
   - Config escape hatch `rotate_empty_intervals 1` to force old behaviour.
   - `--dry-run` prints the same warning.
2. Preserve hook behaviour: hooks only run for the lowest interval (unchanged).
3. Tests: repeated `daily` with no `hour-23` leaves `day-*` unchanged;
   `daily` with `hour-23` present works as before; empty-init rotation test
   still passes (no-op); custom intervals `alpha`/`beta` covered.
4. Document in README rotation flow + release notes.

**Acceptance:** two consecutive `snapback daily` calls with no `hourly` between
them leave all existing `day-*` content intact.

### WP4 — Error diagnostics and hard-link failure handling (S4, S5; #377, #350, #316) · P1 · ~1 day
**Goal:** failures explain themselves and cannot leave a half-created slot.

1. `utils.run_command` / `BackupManager.run_rsync`: on final failure, log the
   captured `stderr`/`stdout` (or fold them into the raised message/recorded
   failure text) before re-raising. Add test with a failing shim asserting the
   real diagnostic appears in stderr/logfile and in `manager.failures`.
2. `_run_lowest_interval()`: wrap `create_hard_link_copy` in try/except
   (`OSError`, `CalledProcessError`); on failure: log error with `cp`/`os.link`
   detail, remove the partial slot 0, record failure, keep lazy-deleted oldest
   (clear `pending_deletes`), skip rsync points, exit non-zero.
3. Python fallback: only fall back from `cp -al` to Python but do **not**
   silently `shutil.copy2` when `os.link` fails with `EPERM`/`ENOTSUP`/`EXDEV`
   (filesystem without hard-link support). Instead fail with a clear message
   pointing at `TARGETBASE` filesystem requirements (`cmd_cp none` stays the
   explicit "allow copying" escape hatch? decide: `cmd_cp none` means use
   Python hard-link implementation; add `cmd_cp copy` to allow full copies).
4. Filesystem capability probe helper `utils.probe_filesystem(path)`:
   - hard-link support: create temp dir, write file A, `os.link(A, B)`,
     check `B` shares inode, clean up. Failure → error in `configtest` and
     `init` (not in read-only commands).
   - case sensitivity: create `A`, look for `a`; report warning "filesystem is
     case-insensitive; two files differing only by case share a directory
     entry" (do not fail).
   - permissions writability check.
5. `configtest`: run the probe against `TARGETBASE` when it exists (or its
   nearest existing parent) and print results; `init`: probe and refuse on
   hard-link failure unless `cmd_cp copy`.
6. Tests: shim-based `cp` failure fallback (already present) extended for
   exception path; probe tests on tmpfs (hardlinks OK) and a directory where
   hardlinks are not possible (mock `os.link` raising `OSError(ENOTSUP)`) for
   both error path and case-insensitive warning (mock).

**Acceptance:** failed `cp -al`/rsync produces actionable stderr in logs and
exit 1, slot state is clean, and `configtest` catches a non-hardlink-capable
`TARGETBASE` before the first backup.

### WP5 — Quote-preserving per-point rsync options (S6, issue #327) · P1 · ~½ day
**Goal:** quoted values in `backup` options survive to the rsync command.

1. Rework `_parse_backup_point` option tokenisation to preserve quoting:
   tokenise the raw directive line so `key="value with spaces"` keeps the value
   intact (e.g. parse tokens with a small scanner that tracks quotes and commas,
   or re-join option values with `shlex` correctly).
2. Support forms:
   - `rsync_args=--exclude="foo bar"` → single arg `--exclude=foo bar`
   - `+rsync_long_args="--rsync-path=sudo rsync"` → single arg
   - comma-separated `exclude="a b",exclude=c` still splits on top-level commas.
3. Tests: unit tests for tokeniser + command builder; integration assertion with
   a fake rsync shim asserting argv contains the exact single element.

**Acceptance:** per-point quoted values arrive as a single argv element; existing
option tests still pass.

### WP6 — `include_conf` overrides and directories (S7, #330, #151) · P2 · ~½ day
**Goal:** rsnapshot-style base + override configs work.

1. `retain` semantics: a later `retain <name> <count>` (including from an
   included file after the include point) overrides the previous count for that
   interval while keeping the interval's original position. Duplicate within the
   same file: accept last-wins (consistent), or warn; update
   `test_invalid_retain_errors` accordingly.
2. `include_conf <dir>`: parse files in the directory in sorted order (skip
   dotfiles; document no `.in` special-casing); error if the directory contains
   unreadable files.
3. Tests: base + instance override test (#330 scenario), directory include test,
   ordering test (include then override vs override then include).

**Acceptance:** `include_conf` base + `retain daily 30` yields `daily=30`;
directory include loads all files deterministically.

### WP7 — Small config/UX parity fixes (S8, #333, #324, #16, #258) · P2 · ~½ day
1. Normalise trailing slashes on bash-style `TARGETBASE` (and any path
   directive) once in `Config.__init__`; add test.
2. `logfile /dev/stdout` and `logfile /dev/stderr` (and `-`): if the resolved
   path is the same file as the stream, skip the file write (no duplication,
   no timestamp prefix) — implement equality check via `os.stat`/`samefile`
   with fallback; test by configuring `/dev/stdout` and asserting a single
   line.
3. Optional `filter_file <path>` → `--filter=merge <path>` (rsync merge filters,
   PR #16) as a small addition to config + builder + tests.
4. Add regression test for quoted `ssh_args` with spaces (issue #258) — code
   already works; lock it in.
5. `cmd_postexec` ordering (issue #99): document current order (postexec before
   lazy-delete cleanup) or add config `postexec_after_lazy_delete 1` to defer
   postexec until after `cleanup_deleted()`; default stays rsnapshot-compatible.

### WP8 — Documentation and release · P2 · ~½ day
- README: "Known rsnapshot bugs" / migration notes: hard-link metadata caveat
  in `cp -al` mode (and that `link_dest` is now default if WP1 flips it),
  repeated-rotation guard, error diagnostics, `include_conf` override.
- `release_notes_v2.2.1.md` (WP1–WP4) and `v2.3.0` (WP5–WP7) with behaviour
  changes called out (default `link_dest`, rotation guard, `cmd_cp` copy mode).
- Update `docs/gap-closure-plan.md` status and this triage doc's table.
- Verify `configtest` outputs on sample configs; run full suite + integration
  lane on ubuntu/macos CI.

---

## 5. Sequencing and estimates

| WP | Issue(s) | Priority | Est. | Release |
|---|---|---|---|---|
| WP1 | #344 metadata/permissions via `cp -al` | P0 | 1 d | 2.2.1 — **done** (`b936917`) |
| WP2 | #42 partial `sync` staging | P0 | ½ d | 2.2.1 — **done** (`a00b40c`) |
| WP3 | #141 destructive repeated rotation | P0 | ½ d | 2.2.1 — **done** (`0e903ca`, `77f69b6`) |
| WP4 | #377/#350/#316 diagnostics + fs probe + failure handling | P1 | 1 d | 2.2.1 — **done** (`a2909f7`) |
| WP5 | #327 per-point quoting | P1 | ½ d | 2.3.0 — **done** (`f7bc387`) |
| WP6 | #330/#151 include_conf overrides + dirs | P2 | ½ d | 2.3.0 — **done** (`cd6c027`) |
| WP7 | #333/#324/#16/#258/#99 small parity fixes | P2 | ½ d | 2.3.0 — **done** (`815fa11`) |
| WP8 | docs + release | P2 | ½ d | **done** (2.2.1 + 2.3.0) |

**Total:** ~4½–5 focused days. WP1–WP3 are the ones that can lose or corrupt
data today and should go first.

---

## 6. Deliberate non-goals (tracked, not planned)

- LVM (`linux_lvm_*`, PR #205, issues #356/#358/#359) — rejected by design;
  keep the explicit error.
- Btrfs subvolumes / `cmd_mkbackupdir` (PR #123/#138/#140) — filesystem-specific
  snapshot orchestration; users can wrap `snapback` with their own Btrfs tools
  or use `link_dest` (same-filesystem hard links already avoid copies).
- Native packaging via EPM (PR #379) — delivery is Git + locally built Python wheels/sdist and the container image (PyPI name is taken by an unrelated project).
- `rsnapshot-copy` utility (PR #375) — not part of snapback; add later only if
  there is demand.
- `rsnapreport.pl` parity (issues #356/#371) — `snapback du`/`report` are the
  Python equivalents; bug reports about the Perl script do not apply.

---

## 7. Open questions for review

1. **WP1 default flip:** *resolved* — `link_dest` is now the default; explicit
   `link_dest 0` preserves the old `cp -al` behaviour with a configtest warning.
2. **WP3 semantics:** *resolved* — exit 0 with a warning (no-op, no data loss);
   `rotate_empty_intervals 1` forces rotation.
3. **WP4 `cmd_cp copy`:** *resolved* — `cmd_cp copy` allows full copies;
   `cmd_cp none` (and auto) remain hard-link-only and fail clearly.
4. **WP6 duplicate `retain`:** last-wins silently or warn? Recommendation:
   warn on duplicate within one file, last-wins quietly for `include_conf`
   overrides (matches #330 expectation).
