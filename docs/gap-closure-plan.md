# Gap Closure Plan — rsnapshot Parity

**Goal:** close the remaining capability gap between snapback and rsnapshot without
giving up snapback's differentiators (project-local mode, guardrails, restore
commands, gitignore awareness, Python packaging).

**Status of this document:** implemented in 2.2.0. All phases (0-9) are complete,
tested (376 tests total, including an 8-test real-binary integration lane) and
shipped; each phase has its own commit on `master`.

---

## Scope

### Already at parity (from the rotation/locking batch)

| Capability | snapback equivalent |
|---|---|
| Ordered, configurable retention | `retain <name> <count>` (defaults `hour=24 day=8 week=5 month=13`) |
| Custom backup levels | `snapback run <interval>` |
| Locking | `lockfile`, `stop_on_stale_lockfile`, PID + stale detection |
| Lazy deletes | `use_lazy_deletes 1` (`_delete.<pid>.<interval>-<n>`) |
| Retries | `retries` / `retry_wait` (aliases `rsync_numtries` / `rsync_wait_between_tries`) |
| cp control | `cmd_cp` (auto `cp -al`, explicit path, `none` → Python fallback) |
| Validation | `snapback configtest`, `include_conf` |
| Filters | global `exclude` / `include` / `exclude_file` / `include_file`, per-source `exclude=` / `include=` / `rsync_args=` |
| Backup points | `backup <source> <dest>` with explicit destinations |
| Logging | `logfile` + stdout/stderr |

### In scope for this plan

1. Hook commands: `cmd_preexec`, `cmd_postexec`, `backup_exec`, `backup_script`
2. `sync_first` + `snapback sync [dest]`
3. Remote/SSH backup points, `cmd_ssh`, `ssh_args`, `one_fs`, `--numeric-ids`
4. rsnapshot configuration compatibility shim
5. `link_dest`
6. `du` / reporting
7. CLI polish: `--verbose`, `--quiet`, `loglevel`, `diff-snapshots`
8. Integration test lane (real rsync/cp scenarios ported from `rsnapshot/t/`)

### Out of scope (documented non-goals)

- `linux_lvm_*` directives (needs root + block devices; document as non-goal)
- Perl utilities (`rsnapreport.pl`, `rsnapshot-copy`, `rsnaptar`) — reimplemented in
  Python where useful (`du` / `report`)
- `tarball` command (orthogonal to a directory-based backup tool)
- `no_create_root` (snapback's safety guardrails always require a safe, creatable
  `TARGETBASE`)

---

## Conventions and cross-cutting rules

Every phase must respect these or it does not ship:

1. **Failure semantics.** Any failure in a backup point or hook appends to
   `BackupManager.failures`, causes a non-zero exit from the CLI, and prevents
   `cleanup_deleted()` / `cleanup_stale_deletes()` when `use_lazy_deletes` is on.
2. **Locking.** New mutating commands (`sync`, hook-driven runs) execute inside
   `lock_for(config)`. Read-only commands (`du`, `report`, `diff-snapshots`) do not.
3. **Project-local safety.** In local mode (`is_local=True`):
   - `backup` sources and `TARGETBASE` remain confined to the workspace.
   - Hooks (`cmd_preexec`, `cmd_postexec`, `backup_exec`, `backup_script`) execute
     arbitrary commands. They are **disabled by default in local mode** unless
     `allow_local_hooks 1` is set; enabling it logs a warning on every run. This
     keeps `../.snapshotrc` from being a silent arbitrary-code vector for cloned
     repos.
   - Remote sources (`host:/path`) are rejected in local mode.
4. **Backward compatibility.** Existing `DIRS` / `TARGETBASE` / `RSYNC_PARAMS`
   configurations keep working. New directives are additive. Unknown directives
   stay errors.
5. **Config validation.** Every new directive is parsed in
   `Config._parse_config_file`, validated in `Config._validate`, documented in
   `README.md` and `snapshotrc.example`, and covered by
   `tests/test_config_directives.py`.
6. **Tests.** New behavior lands with unit tests (mocked subprocess) plus at least
   one real-rsync integration test where it touches the filesystem.
7. **Dry run.** Every new mutating path honors `--dry-run` and prints `DRY RUN:`
   lines without touching disk.
8. **Versioning.** Ship as `2.2.0`; update `pyproject.toml`, README, release notes.

---

## Phase 0 — Test scaffolding (½ day)

Before behavior changes, add helpers the later phases need.

**New files**

- `tests/fakebin.py` (or `tests/conftest.py` additions):
  - `make_shim(path, behavior)` — writes an executable shell/python shim that
    records its argv to a file and exits with a chosen code. Used to fake `ssh`,
    `cp`, `rsync`, hooks without touching the real binaries.
  - `real_rsync_or_skip` marker/fixture — skips integration tests if `rsync` is
    missing.

**Changes**

- `tests/conftest.py`: add `real_rsync_available` fixture and a `shim_dir`
  fixture that prepends a temp dir to `PATH` for the test.
- `pyproject.toml`: optional marker `integration` (no behavior change).

**Acceptance**

- Existing 274 tests pass unchanged.
- A probe test proves a shim is invoked and its argv captured.

---

## Phase 1 — Hooks (1–1½ days)

**Why:** rsnapshot's only way to back up databases and application state. README
currently tells users to dump databases themselves; this closes that.

### Config surface (rsnapshot-compatible)

```bash
cmd_preexec /usr/local/bin/pre-backup.sh
cmd_postexec /usr/local/bin/post-backup.sh
stop_on_postexec_error 1

backup_exec   /usr/bin/logger "snapback backup starting" [optional|required]
backup_script /usr/local/bin/backup_pgsql.sh postgres/ [optional|required]
```

- `cmd_preexec <command>` — shell command run once **before** the lowest-interval
  rotation/backup. A failure aborts the run before any slot is rotated (exit
  non-zero). Not run for higher intervals (matches rsnapshot).
- `cmd_postexec <command>` — shell command run once after the lowest-interval
  backup. Failure is a warning unless `stop_on_postexec_error 1`, in which case
  the run exits non-zero. Skipped if a required backup point aborted the run.
- `backup_exec <command> [optional|required]` — runs the shell command during the
  lowest-interval backup, in configured order among all backup points (same
  contract as rsnapshot). Default `optional`: non-zero exit logs a warning and
  does not fail the run. `required`: logs an error, stops remaining backup
  points, and makes the run exit non-zero.
- `backup_script <script> <dest> [optional|required]` — runs the script with cwd
  set to a temporary directory (`<TARGETBASE>/tmp`); the script writes its
  output there; snapback rsyncs it (`--delete`) into `<slot>/<dest>` and removes
  the temp directory. Failure handling follows `optional`/`required` as above;
  on failure the previous slot-0 content (hard-linked from slot 1) is preserved.

### Code changes

- `src/snapback/config.py`
  - New `ExecPoint(kind="exec"|"script", command, dest, importance)` dataclass.
  - `Config.points`: ordered list of `BackupPoint`/`ExecPoint` preserving config
    order; `iter_points()` uses it (dirs appended at runtime still picked up),
    `iter_sources()` keeps returning only rsync points for recovery/list/diff,
    `iter_exec_points()` returns the exec/script points.
  - Parse `backup_exec`, `backup_script`, `cmd_preexec`, `cmd_postexec`,
    `stop_on_postexec_error`, `allow_local_hooks`.
  - Validate dest collisions across backup and backup_script points; reject
    hooks in local mode unless `allow_local_hooks 1`.
- `src/snapback/backup.py`
  - `_run_hook_command()` and `_run_exec_point()` helpers (capture stdout/stderr,
    log through the logger, honor `--dry-run`).
  - `_run_lowest_interval()` order: preexec → rotate → create slot 0 → ordered
    points (rsync / exec / script) → postexec → lazy-delete cleanup only when
    `failures` is empty. Required-point failure aborts remaining points.
- `src/snapback/utils.py` / `recovery.py`: internal dirs (`tmp`, `.sync`,
  `.sync.new`, `_delete.*`) are never listed as snapshots or tags.
- `README.md`, `snapshotrc.example`, sample config.

### Tests

- `tests/test_hooks.py`
  - preexec/postexec run in order; preexec failure aborts before rotation and
    exits 1; postexec failure is a warning unless `stop_on_postexec_error 1`.
  - `backup_exec` runs; optional failure warns (exit 0); required failure aborts
    remaining points and fails the run.
  - `backup_script` populates temp dir → rsynced to `<slot>/<dest>`, temp dir
    removed; required failure preserves previous data; optional failure warns.
  - points run in configuration order (exec before/after rsync).
  - dry-run executes nothing and prints DRY RUN lines.
  - local mode: hooks refused without `allow_local_hooks 1`; allowed + run when set.
  - destination collision between `backup` and `backup_script` rejected.
  - internal dirs are not listed as tags.

### Acceptance

- A test project with `backup_script` produces files under `hour-0/<dest>/` and
  they are promoted to `day-0/<dest>/` by `snapback daily`.
- A failing `cmd_preexec` leaves all slots untouched and exits non-zero.

## Phase 2 — `sync_first` and `snapback sync` (1–1½ days)

**Why:** decouples the slow rsync from the rotation moment. With `sync_first`,
hourly rotation becomes an atomic directory move instead of
hard-link-copy-then-rsync-into-live-snapshot.

### Config surface

```bash
sync_first 1
```

### CLI surface

```bash
snapback sync                # sync all backup points into <base>/.sync
snapback sync <dest>         # sync one backup point destination
snapback hourly              # rotate only; promotes .sync -> hour-0
snapback --dry-run sync
```

### Semantics

- `snapback sync`:
  1. Requires `sync_first 1` (else error, like rsnapshot).
  2. Creates `<base>/.sync/` if missing.
  3. For each (or the selected) point: hard-link copy `.sync/<dest>` → `.sync.new/<dest>`
     or rsync with `--link-dest` when `link_dest 1` (Phase 5) so unchanged files
     are not rewritten; rsync `--delete` into `.sync/<dest>`.
  4. On any failure: keep `.sync` as-is (partial but valid from previous run for
     untouched points? document that a failed point retains its previous content),
     exit non-zero.
- `snapback hourly` (lowest interval) with `sync_first 1`:
  1. Refuse if `.sync/` is missing ("run `snapback sync` first").
  2. Rotate the interval (retire oldest, shift slots).
  3. Move `.sync` → `<name>-0` (rename; atomic on same filesystem).
  4. Recreate empty `.sync`.
  5. Lazy-delete cleanup on success only.
- `snapback sync` creates `.sync`; when `.sync` is missing but the lowest slot 0
  exists, it is seeded from that snapshot with hard links so unchanged files keep
  their inodes (matching rsnapshot).
- `sync` runs `cmd_preexec` / `cmd_postexec` and the backup points; the lowest
  interval command then only rotates and moves `.sync` → slot 0 (no hooks, no
  rsync). A `dest` argument restricts syncing to one backup point.
- `du`, `list`, `recover`, `undel`, `tag` ignore/reject `.sync` and other
  internal dirs (like `_delete.*`).

### Code changes

- `config.py`: `sync_first` bool, validation (`sync` command requires it).
- `snapshot.py`:
  - `sync_dir` property → `base_dir / ".sync"`.
  - `rotate_interval(name, promote_from=None)`: lowest interval promotion source
    becomes `promote_from or slot(name, 0)`; add `promote_sync(interval)` that
    moves `.sync` → `slot(name, 0)` after rotation.
  - `list_snapshots()` / `is_interval_snapshot()` already exclude non-interval
    names; ensure `_sync` handling documented.
  - `cleanup_stale_deletes()` also removes stale `.sync.new` if any.
- `backup.py`: split `_run_lowest_interval()` into `sync_points()` and
  `rotate_from_sync()`; keep existing path for `sync_first 0`.
- `cli.py`: `cmd_sync` (lock, logging, failures → exit 1); `cmd_hourly`/`cmd_run`
  route to `rotate_from_sync` when `sync_first`.
- `recovery.py`: `recover`/`undel` accept `.sync`? No — only numbered snapshots;
  reject with clear error. `delete_path` unchanged.
- `utils.py`: `find_file_in_snapshots` already skips `_delete.`; add `.sync` skip.

### Tests

- `tests/test_sync_first.py`
  - `sync` requires `sync_first 1`.
  - `sync` writes into `.sync/<dest>`; repeated `sync` keeps hard links for
    unchanged files (inode check).
  - `hourly` moves `.sync` to `hour-0`, rotates prior slots, `.sync` recreated.
  - `hourly` without prior `sync` fails non-zero and does not rotate.
  - failed rsync in `sync` leaves previous `.sync` intact for that point and
    exits non-zero.
  - `--dry-run sync` changes nothing.
  - `list` does not show `.sync`; `tag` on `hour-0` after sync works.
  - lazy delete: `sync` success + `hourly` failure preserves `_delete.*`.

### Acceptance

- Two `snapback sync` runs with one changed file: unchanged files share inodes
  between `.sync` generations, `hourly` yields `hour-0` with the same inodes as
  `.sync`.

---

## Phase 3 — Remote/SSH sources, `one_fs`, `--numeric-ids` (1 day)

**Why:** the last major "sysadmin" capability; also correct uid/gid preservation.

### Config surface

```bash
cmd_ssh /usr/bin/ssh
ssh_args -p 2222 -i /root/.ssh/backup

backup root@files.example.com:/etc/   files.example.com/etc/
backup user@host:/srv/data            host-data/
one_fs 1
```

### Source parsing rules

- Source matching `^((?:[^@/:]+@)?[^/:]+):(.*)$` is remote (`rsync` remote syntax).
  - `rsync://` URLs are also accepted as remote.
  - Local paths with `:` in the name must be given as `./path:with:colon` or
    absolute `/path:with:colon` (documented ambiguity, same as rsnapshot/rsync).
- Remote points require an explicit `dest` (no implicit basename fallback);
  validate with `_normalize_dest`.
- Remote points are rejected in local mode (`Config._validate`).
- Destination layout is user-controlled, so `host/path/` naming is a config
  convention, not magic.

### rsync invocation

- Remote points add `-e "<cmd_ssh> <ssh_args>"` (only when `cmd_ssh`/`ssh_args`
  set or remote point present; fall back to `ssh` on PATH).
- Add `--numeric-ids` to the default rsync args for all points (safe for local
  backups; keeps remote uid/gid semantics correct). Make it overridable if a
  user passes conflicting args.
- `one_fs 1` adds `-x`.

### Code changes

- `config.py`: `BackupPoint.remote` derived helper/HostPath parse helper
  (`split_remote_source`), `cmd_ssh`, `ssh_args` (string → shlex list),
  `one_fs`; validation.
- `backup.py`: `build_rsync_command` gains remote handling (`-e`, `-x`,
  `--numeric-ids`); `run_rsync` unchanged otherwise (retries already handle
  transient connectivity).
- `utils.py`: `_source_entries` for `find_file_in_snapshots` uses `dest` only;
  no source access needed (already dest-based) — verify.
- `recovery.py`/`delete_path`: remote sources have no local path to restore
  into; `recover`/`undel` skip remote points with a warning (restore-over-ssh
  remains documented future work); `delete_path` ignores remote points.
- `README.md`: remote section with ssh key guidance, `dest` requirement,
  unavailable-host behavior (last good snapshot retained; retries + lazy delete).

### Tests

- `tests/test_remote.py`
  - source parsing: local absolute, local with colon, `user@host:/path`,
    `host:/path`, `rsync://host/module`; remote in local mode rejected.
  - command builder: `-e ssh …` present only for remote points, `-x` when
    `one_fs 1`, `--numeric-ids` always present.
  - real-rsync test: `backup_exec`-style local `ssh` shim that execs `sh -c` so
    rsync's `-e` transport works locally (`shim/path` copies via `cat`)? Use a
    shim `ssh` that ignores options and execs the remote command locally
    (`ssh host rsync --server …` → run `sh -c` of argv tail) — validates the
    `-e` wiring end-to-end without a second host.
  - missing remote dest → config error.
  - recover skips remote point with warning and still restores local ones.

### Acceptance

- With `cmd_ssh` pointed at a shim that executes commands locally, `snapback
  hourly` backs up a `user@localhost:/path` point into `hour-0/<dest>/`.
- Existing local configs produce rsync commands with `--numeric-ids` and no
  `-e`; existing tests updated where they assert exact argv lists.

---

## Phase 4 — rsnapshot config compatibility shim (½–1 day)

**Why:** turns "parity" into "migrate by pointing snapback at your existing
rsnapshot.conf". Also fixes option-syntax divergence in `backup` lines.

### Accepted directives/aliases

| rsnapshot | snapback handling |
|---|---|
| `snapshot_root <path>` | alias for `TARGETBASE` |
| `config_version 1.2` | accepted, ignored (logged in `configtest`) |
| `verbose <n>` | maps to log level (see Phase 7) |
| `loglevel <n>` | accepted, stored |
| `rsync_long_args …` / `rsync_short_args …` | merged into rsync params (short args expanded) |
| `cmd_ssh`, `ssh_args` | native from Phase 3 |
| `cmd_rm`, `cmd_logger`, `cmd_du` | accepted, ignored with a one-time `configtest` note |
| `no_create_root` | accepted; `1` warns that snapback always creates the root |
| `backup <src> <dest> [+rsync_long_args=…] [exclude=a,exclude=b]` | parse comma-separated key=value pairs, repeated keys accumulate |
| `retain` / `interval` | already native |
| `exclude` / `include` / `exclude_file` / `include_file` | already native |
| `use_lazy_deletes`, `lockfile`, `stop_on_stale_lockfile`, `rsync_numtries`, `rsync_wait_between_tries` | already native |
| `sync_first` | native from Phase 2 |
| `link_dest` | native from Phase 5 |
| `stop_on_postexec_error` | native from Phase 1 |
| `one_fs` | native from Phase 3 |
| `linux_lvm_*` | `ConfigError` with an explicit "not supported by snapback" message |

### Other parsing rules

- rsnapshot requires tabs; snapback already accepts any whitespace — keep.
- Line continuations (rsnapshot allows leading whitespace continuation lines):
  join a line starting with space/tab to the previous line before parsing.
- `backup` point options: support both `key=value,key=value` repeated and the
  existing space-separated `key=value` tokens. Comma splitting only starts a new
  option when the next segment looks like a known `key=value`; otherwise the
  comma stays in the value (`exclude=a,b`).
- rsnapshot's default `rsync_long_args … --relative` is honored: destinations
  become prefixes appended with the source path, so multiple backup points may
  share a destination without a collision error.
- Unknown directives still error, but the message suggests the nearest known
  directive (difflib) to ease migration.

### Code changes

- `config.py`: `_parse_config_file` line-continuation join; directive alias map;
  `backup` option tokenizer; `_parse_bool` accepts `on/off`.
- `cli.py` `cmd_configtest`: print a short "migrated from rsnapshot" summary when
  alias directives were used; note ignored directives.

### Tests

- `tests/test_rsnapshot_compat.py`
  - Parse a representative `rsnapshot.conf` fixture (from
    `../rsnapshot/rsnapshot.conf.default.in` shape) and assert `snapback
    configtest` succeeds, intervals/backup points/retains are correct.
  - Continuation lines.
  - `+rsync_long_args` and repeated `exclude=` accumulate.
  - LVM directives produce a clear unsupported error.
  - Unknown directive suggests nearest match.

### Acceptance

- A trimmed copy of rsnapshot's default config (minus LVM) loads with
  `Config.load()` and `snapback configtest` exits 0.

---

## Phase 5 — `link_dest` (½ day)

**Why:** rsync-native hard-link snapshots; faster on some filesystems, handles
special files, avoids the `cp -al` window.

### Config surface

```bash
link_dest 1
```

### Semantics

- Lowest interval only (other intervals promote by move regardless).
- During `_run_lowest_interval`:
  - If `link_dest 1` and `<name>-1` exists: create empty `<name>-0`, pass
    `--link-dest=<absolute path to <name>-1>` to rsync for each point.
  - If `<name>-1` missing (first run): plain rsync.
  - Skip `create_hard_link_copy` entirely.
- With `sync_first 1`: `sync` writes into `.sync.new` using
  `--link-dest=<base>/.sync` (or the lowest slot 0 when `.sync` is absent) and
  swaps `.sync.new` into `.sync` only on success; a failed sync keeps the
  previous `.sync` and discards `.sync.new`.
- `.sync.new` / `.sync.old` are internal dirs (hidden from listings/tags, swept
  by stale cleanup on the next successful run).
- Document rsnapshot's caveat: if a source is unavailable, a plain full re-sync
  is needed next time; hard-link preservation relies on the previous slot being
  intact.

### Code changes

- `config.py`: `link_dest` bool (ignore/mutually exclusive note with `cmd_cp`:
  `link_dest` wins; `configtest` warns if both explicitly set).
- `backup.py`: `build_rsync_command` accepts `link_dest_path: Path | None`;
  `_run_lowest_interval` branches on `config.link_dest`; `sync_points` uses
  `.sync.new` staging.
- `snapshot.py`: nothing; `create_hard_link_copy` stays for non-link_dest runs,
  `tag`, and tests.

### Tests

- `tests/test_link_dest.py` (real rsync)
  - Two consecutive hourly runs: unchanged file in `hour-0` shares inode with
    `hour-1`.
  - Changed file has new inode in `hour-0`, old inode still in `hour-1`.
  - Deleted file removed from `hour-0`, preserved in `hour-1`.
  - First run without `hour-1` works.
  - With `sync_first`: `.sync` swap preserves inodes.
  - dry-run doesn't create slot or run rsync.

### Acceptance

- Passes real-rsync inode assertions on macOS/Linux; `configtest` warns when
  both `link_dest 1` and an explicit `cmd_cp` are configured.

---

## Phase 6 — `du` and `report` (1 day)

**Why:** ops visibility rsnapshot provides via `rsnapshot du` and
`rsnapreport.pl`.

### CLI surface (as implemented)

```bash
snapback du                     # unique + summed usage per snapshot slot
snapback du day-0               # one snapshot, broken down per destination
snapback du --dest host/etc     # one backup point across all snapshots
snapback report                 # added/changed/deleted between the two newest snapshots
snapback report hour-0 hour-1   # explicit pair (newer, older)
# both accept --json
```

### Semantics

- Sizes are **apparent** (`st_size`) and **unique** (each inode counted once per
  snapshot, so hard links between snapshots are not double counted in the total).
  Use `st_blocks * 512` for on-disk estimate; show both.
- `report` walks two snapshot trees, compares `(path, size, mtime, inode)`,
  and prints counts/bytes: new files, changed files, deleted files, unchanged.
  Fast path: if two paths share an inode, they are unchanged without stat depth
  beyond the inode lookup.
- Skip `_delete.*` and `.sync` directories.
- Read-only: no lockfile.

### Code changes

- `src/snapback/report.py` (new): `snapshot_usage(base_dir, config, dest=None)`,
  `compare_snapshot_trees(a, b)`, formatting helpers (human-readable sizes).
- `cli.py`: `cmd_du`, `cmd_report` subcommands; `--json` output flag for both
  (machine-readable; useful for monitoring).
- `recovery.py`/`snapshot.py`: reuse `list_deferred_deletes` filtering.

### Tests

- `tests/test_report.py`
  - Size accounting with hard-linked files counts inode once.
  - `--dest` filters to one backup point; nested dest works.
  - `report` detects added/changed/deleted counts with real files.
  - `du` ignores `_delete.*`/`.sync`, works with custom interval names.
  - `--json` schema stable (keys asserted).

### Acceptance

- `snapback du` on a tree with 3 identical snapshots reports ~1x data, not 3x.
- `snapback report` on two snapshots prints deterministic counts matching a
  hand-built fixture.

---

## Phase 7 — CLI polish (½ day)

Implemented:

- `-v/--verbose` (repeatable), `-V/--extra-verbose`, `-D/--debug`, `-q/--quiet`
  global flags wired into `configure_logging()` (levels 0-3). `verbose` and
  `loglevel` config directives map to the same levels; `-q` suppresses
  informational/warning stdout while errors still go to stderr (and everything
  still goes to the log file).
- Debug lines: `Resolved interval …` (`-v`) and `rsync command: …` (`-V`/`-D`).
- `snapback diff-snapshots <a> <b> [path]` exposing
  `DiffManager.compare_snapshots()`; rejects missing snapshots and internal dirs.
- `snapback configtest --json` machine-readable summary (also unaffected by `-q`).
- Existing global `--dry-run` / `--config` behavior and output strings preserved.

**Tests:** `tests/test_cli_flags.py` (verbose emits commands; quiet suppresses
informational stdout but keeps stderr; diff-snapshots exit codes).

---

## Phase 8 — Integration test lane (1 day)

Port a subset of `../rsnapshot/t/` scenarios to real-binary pytest tests
(marked `integration`), independent of the unit suite:

1. `link_dest` with a single existing snapshot (`t/link-dest_-t_when_only_one_snapshot`).
2. Remote host unavailable → previous snapshot retained (with shim `ssh`
   returning non-zero).
3. `sync_first` sync → rotate ordering (including failure injection).
4. Lazy-delete ordering: oldest removed only after rsync success.
5. Exclude/include precedence with real rsync (`--filter` vs `--exclude`).
6. `cp -al` vs Python fallback equivalence on symlinks/hard links (already
   partially present in unit tests).

**Implemented:** `tests/integration/` with `pytest.mark.integration` covering
link_dest with one existing snapshot, unreachable remote host + lazy delete,
sync_first sync/rotate ordering with failure injection, lazy-delete ordering,
exclude/include precedence, and `cp -al` vs Python fallback equivalence.
`make test-integration` target added; CI job `integration` runs them on
`ubuntu-latest` + `macos-latest` (Python 3.12) and checks the tree stays clean.
Tests skip when `rsync` is unavailable.

**Acceptance:** `make test-integration` passes on both OSes; unit suite remains
fast (~7s including the integration lane).

---

## Phase 9 — Documentation and release (½ day)

- `README.md`:
  - Hooks section with database-dump example and local-mode gating note.
  - `sync_first` workflow diagram/commands.
  - Remote/SSH section (keys, dest requirement, failure behavior).
  - "Migrating from rsnapshot" section: directive map table + example
    `rsnapshot.conf` converted in place.
  - `link_dest` tradeoffs (copy rsnapshot's caveat).
  - `du`/`report` examples.
- `snapshotrc.example`: new directives grouped and commented.
- `CLAUDE.md`: module list (`report.py`), new config/CLI facts.
- `pyproject.toml`: bump to `2.2.0`.
- `release_notes_v2.2.0.md`: summary per phase, migration notes, breaking
  changes (none expected; `--numeric-ids` default is a behavior change for
  unusual local uid mappings — call it out).
- Verify `snapback configtest` on the shipped sample configs.

---

## Sequencing and estimates

| Phase | Content | Est. | Depends on |
|---|---|---|---|
| 0 | Test scaffolding (shims, fixtures) | ½ d | — |
| 1 | Hooks (preexec/postexec, exec/script) | 1–1½ d | 0 |
| 2 | `sync_first` + `sync` | 1–1½ d | 0 |
| 3 | Remote/SSH, `one_fs`, `--numeric-ids` | 1 d | 0 |
| 4 | rsnapshot config shim | ½–1 d | 3 (ssh directives), 5 (link_dest accepted) |
| 5 | `link_dest` | ½ d | 2 (sync staging interaction) |
| 6 | `du` / `report` | 1 d | — |
| 7 | CLI flags, diff-snapshots | ½ d | — |
| 8 | Integration test lane | 1 d | 1, 2, 3, 5 |
| 9 | Docs + 2.2.0 release | ½ d | all |

**Total:** ~7–8 focused days. **Status: all phases implemented in 2.2.0.** Each phase is a separate commit series on `master`
(or a branch per phase if preferred), pushed only when its tests are green.

Suggested first cut if we want value early: **Phase 1 + Phase 2** (hooks and
`sync_first`) — those two close the largest operational gaps. Phase 3 + 4 next
(remote + migration story), then the rest.

---

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Hooks execute arbitrary commands (local-mode config from cloned repos) | Disabled in local mode unless `allow_local_hooks 1`; documented warning |
| `sync_first` changes lowest-interval semantics | Strict mode switch (`sync_first 0` default unchanged); refuse to run if `.sync` missing; extensive tests |
| `--numeric-ids` default changes ownership behavior for some users | Call out in release notes; allow override via `RSYNC_PARAMS`/per-point args; integration test asserts it is passed |
| Remote restore is not implemented | Explicit warning/skip on `recover`/`undel` for remote points; documented; future work item |
| `link_dest` + `use_lazy_deletes`: previous slot may be moved aside | Resolve `--link-dest` target before rotation; when lazy-deleting, point at the moved-aside path if slot-1 absent, or document/test the ordering |
| rsnapshot config shim drifts from real rsnapshot syntax | Pin a copy of `rsnapshot.conf.default.in` shape as a test fixture; keep unknown-directive errors |
| Local-mode guardrails and new directives interact (lockfile/logfile paths, hooks, remote) | Add explicit validation tests in `tests/test_path_security.py` / `test_config_directives.py` per directive |
