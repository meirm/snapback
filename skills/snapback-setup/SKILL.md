---
name: snapback-setup
description: "Use when setting up, configuring or onboarding snapback for a user: choosing project-local vs global mode, writing .snapshotrc, validating with configtest, running the first backup and scheduling it. Triggers: 'set up snapback', 'configure snapback backups', 'install snapback', 'help me back up my home dir with snapback', 'init snapback'."
version: 1.0.0
author: snapback
license: MIT
platforms: [macos, linux]
metadata:
  hermes:
    tags: [snapback, setup, configuration, backups, onboarding]
    related_skills: [snapback-project-snapshots]
---

# Setting up snapback for a user

## When to Use

Use this skill when a user wants to **set up snapback from scratch** or change an
existing setup: choosing what to protect, where snapshots live, writing the config,
validating it, running the first snapshot, and scheduling backups.

Not this skill when:

- snapback is already configured and the task is taking/restoring snapshots →
  use `snapback-project-snapshots`.
- the user already has an `rsnapshot.conf` and wants to switch → jump to
  "Migrating from rsnapshot" below; the config shim reads most of it.
- the user wants to package/develop snapback itself → read `pyproject.toml`,
  `Makefile`, `CLAUDE.md`.

## Ground rules

1. **Never run `pip install snapback`.** snapback is **not on PyPI** — the PyPI
   name belongs to an unrelated project. Install from Git:
   `uv tool install git+https://github.com/meirm/snapback.git` (or `pipx`, or clone
   and `uv sync`).
2. **Confirm before writing system config or running real backups.** `--dry-run`
   first; show the user the exact paths and config you intend to create.
3. **Never pick an unsafe `TARGETBASE`.** snapback rejects `/`, `/home`, `/usr`,
   `/etc`, `/var`, `/tmp`, `/boot`, `/sys`, `/proc`, `/dev`, `/bin`, `/sbin`,
   `/lib`, `/opt`, `/root`, `/run`, `/srv`, `/mnt`, `/media` and the home directory
   root. Use a subdirectory such as `~/.Snapshots` or `./.snapshots`.
4. **`TARGETBASE` must support hard links** (same filesystem for all snapshots).
   `snapback configtest` probes this; do not bypass a hard-link failure with
   `cmd_cp copy` unless the user explicitly accepts full copies (no space savings).
5. **Global mode does not automatically exclude `TARGETBASE`.** Keep the snapshot
   directory outside `DIRS`, or add an `exclude`/`--exclude` for it (project-local
   mode protects it automatically).
6. **Never put snapshots of live databases.** Dump the DB to a directory (or use a
   `backup_script`) and snapshot the dump, not the live data files.

## Step 0 — Prerequisites

Check what exists before asking questions:

```bash
snapback --version 2>/dev/null || echo "snapback not installed"
python3 --version        # needs >= 3.10
rsync --version | head -1  # needs >= 3.0 (openrsync works)
which cp                 # optional: cp -al fallback (link_dest is default)
git rev-parse --is-inside-work-tree 2>/dev/null || true
ls -la ~/.snapshotrc ./.snapshotrc 2>/dev/null || true
```

If snapback is missing, install it **from Git** (do not use PyPI):

```bash
uv tool install git+https://github.com/meirm/snapback.git     # or: pipx install ...
# or clone: git clone https://github.com/meirm/snapback.git && cd snapback && uv sync
```

## Step 1 — Interview the user (keep it short)

Ask only what you cannot infer:

1. **What to protect?** A project directory, home documents/config, a server's
   `/etc` + app data, remote hosts over SSH?
2. **Where should snapshots live?** Inside the project (project-local) or a
   dedicated path / backup disk (global)? Must be writable, on a hard-link-capable
   filesystem, with free space for the data + changes.
3. **Is it a git repository?** (Local mode auto-gitignores the snapshot directory
   and `.snapshotrc`, and skips `.git` + gitignored files.)
4. **Schedule?** Manual/agent checkpoints (local) or cron/systemd timers (global)?
5. **Any databases/scripts?** → plan a `backup_script`; otherwise skip hooks.

## Step 2 — Choose the mode

| | **Project-local** | **Global** |
|---|---|---|
| When | Development repos, AI-agent checkpoints, experiments | Home dirs, servers, cron backups, multiple sources, remote SSH |
| Config | `./.snapshotrc` (in project cwd) | `~/.snapshotrc` (or `--config PATH`) |
| Sources | `DIRS='.'` (must stay inside project) | `DIRS='/abs/paths ...'` (absolute required) |
| Snapshots | `TARGETBASE='./.snapshots'` (inside project, same fs) | `TARGETBASE='/abs/path'` |
| Filters | `.gitignore` + `.git` + snapshot dir + config auto-excluded | Everything under `DIRS` is copied unless you add excludes |
| Hooks | Disabled unless `allow_local_hooks 1` | Allowed |
| Remote | Rejected | `backup user@host:/path dest/` |
| Schedule | Usually none (manual `snapback hourly`) | cron / systemd timers |

Config priority (important gotcha): running `snapback` **inside** a directory with
`./.snapshotrc` uses the local config even if you intended global. To manage the
global config from inside a project, run from elsewhere or pass
`snapback --config ~/.snapshotrc ...`.

## Step 3a — Project-local setup

```bash
cd /path/to/project
snapback init --local                    # ./.snapshotrc + ./.snapshots + .gitignore entries
# optional custom directory inside the project:
# snapback init --local --snapshots-dir .snapback
```

`init` refuses absolute or escaping `--snapshots-dir`, creates the snapshot slots,
adds the snapshot directory and `.snapshotrc` to `.gitignore`, and probes the
filesystem (hard links required; case-insensitive warning only).

Then review `./.snapshotrc`. Baseline to recommend (uncomment/add as appropriate):

```bash
DIRS='.'
TARGETBASE='./.snapshots'
# link_dest 1 is the default; keep it (safer metadata handling)
use_lazy_deletes 1
rotate_empty_intervals 0
retries 3
retry_wait 5
# logfile ./.snapshots/snapback.log
# sync_first 1        # optional: `snapback sync` then `snapback hourly`
# retain hour 24
# retain day 8
# retain week 5
# retain month 13
# Hooks only if the user accepts them; ./.snapshotrc can be cloned:
#allow_local_hooks 1
#backup_script /path/to/dump.sh db/ required
```

Validate and take the first snapshot:

```bash
snapback configtest                      # file inside project; exits 0 when valid
snapback --dry-run hourly
snapback hourly
snapback list
snapback du
snapback recover --dry-run hour-0        # rehearse the rollback path
```

Warn the user if the project is served by a web server: deny dot-directories
(`.snapshots`, `.git`) or move the snapshot directory out of the web root (still
inside the project, e.g. under a non-served dot-dir).

## Step 3b — Global setup

Write `~/.snapshotrc` (or ask the user where; use `snapback --config PATH` or
`$SNAPSHOTRC` if not the default). Use absolute paths, and keep `TARGETBASE`
outside the backed-up `DIRS`:

```bash
# ~/.snapshotrc
DIRS='/home/user/Documents /home/user/Projects'
TARGETBASE='/mnt/backups/Snapshots'
# or rsnapshot-style explicit points (avoids same-basename collisions):
#backup /home/user/Documents documents/
#backup /home/user/Projects projects/

use_lazy_deletes 1
rotate_empty_intervals 0
retries 3
retry_wait 30
lockfile /var/run/snapback.pid      # default: <TARGETBASE>/.snapback.lock
logfile /var/log/snapback.log
# retain hour 24
# retain day 8
# retain week 5
# retain month 13
RSYNC_PARAMS='--exclude=.cache --exclude=node_modules'

# SSH sources (optional):
#cmd_ssh /usr/bin/ssh
#ssh_args -p 22 -i /root/.ssh/backup
#one_fs 1
#backup root@files.example.com:/etc/ files.example.com/etc/

# Database dump hook (optional; dump first, then snapshot):
#backup_script /usr/local/bin/dump-pgsql.sh postgres/ required
#cmd_preexec /usr/local/bin/pre-backup.sh
#cmd_postexec /usr/local/bin/post-backup.sh
#stop_on_postexec_error 1
#postexec_after_lazy_delete 1
```

When `TARGETBASE` lives inside one of `DIRS`, add an explicit exclusion, e.g.
`exclude=Snapshots` on the backup point or `--exclude=/mnt/backups` in
`RSYNC_PARAMS` — otherwise snapshots would be backed up into themselves.

Then:

```bash
snapback configtest                      # validates, probes filesystem, reports notes
snapback init                            # creates hour-0..month-12 slots (or custom retain)
snapback --dry-run hourly
snapback hourly
snapback list
snapback du
```

If the user asked for defaults without customisation, `snapback init` without an
existing `~/.snapshotrc` fails with instructions; write the config first (or
`snapback sampleconfig > ~/.snapshotrc` and edit).

## Step 4 — Schedule (global / server)

Only after the manual run succeeds. Mind the ordering: **weekly before daily**
(daily retires `day-7`; weekly promotes it), and if `sync_first 1`, run `sync`
before the lowest interval:

```cron
0  * * * *  /usr/local/bin/snapback hourly  >> /var/log/snapback.log 2>&1
58 23 * * * /usr/local/bin/snapback daily   >> /var/log/snapback.log 2>&1
56 22 * * 1 /usr/local/bin/snapback weekly  >> /var/log/snapback.log 2>&1
0  1 1 * *  /usr/local/bin/snapback monthly >> /var/log/snapback.log 2>&1

# with sync_first 1:
# 0  * * * * /usr/local/bin/snapback sync
# 5  * * * * /usr/local/bin/snapback hourly
```

- Use absolute paths (cron `PATH` is minimal).
- Prefer the `logfile` directive over shell redirection; a lockfile prevents
  overlapping runs, and exit codes are non-zero on failure.
- systemd timers: `snapback-{hourly,daily,weekly,monthly}.service` + `.timer` with
  `WorkingDirectory` or `--config` (for project-local configs).
- Project-local snapshots usually don't need cron — use the agent/user loop
  (`snapback hourly` before risky edits, `tag` important states).

## Step 5 — Verify the setup (hand these checks to the user)

```bash
snapback configtest                                  # exit 0; review notes/warnings
snapback list                                        # hour-0 has data
ls .snapshots/hour-0/ 2>/dev/null || ls ~/.Snapshots/hour-0/
snapback du                                          # sizes inode-aware
snapback hourly                                      # run a second time
ls -li <base>/hour-0/<dest>/file <base>/hour-1/<dest>/file  # same inode = hard-linked
snapback report                                      # added/changed/deleted between newest two
```

Confirm:

- `configtest` exit 0; warnings understood (case-insensitive filesystem, `link_dest 0`).
- `hour-0` contains the expected content; gitignored/dot-excluded files are absent
  (local) or excluded by rules (global).
- Second run shares inodes for unchanged files (space efficiency works).
- First backup exit code 0; logfile exists if configured; lockfile removed.
- Restore path rehearsed (`recover --dry-run`); user knows the difference between
  `recover`, `recover --keep-existing`, and `undel`.

## Step 6 — Hand off

Tell the user (and point to `skills/snapback-project-snapshots/SKILL.md` for the
ongoing loop):

- checkpoint: `snapback hourly`; milestones: `snapback tag hour-0 <name>`
- inspect: `snapback list`, `snapback du`, `snapback report`, `snapls`, `snapdiff`
- restore safely: `recover --dry-run` → `recover --keep-existing` / `undel` →
  full `recover` only when intended
- after changing `retain` counts/names: re-run `snapback init`
- keep `TARGETBASE` monitored (`du`); tags survive rotation, `hour-*` names don't.

## Migrating from rsnapshot

```bash
snapback --config /etc/rsnapshot.conf configtest
snapback --config /etc/rsnapshot.conf --dry-run hourly
```

`configtest` prints notes for ignored `cmd_rm`/`cmd_logger`/`cmd_du`,
`no_create_root`, `config_version`, and retained-interval overrides;
`linux_lvm_*` is rejected with a clear error. `--relative` in `rsync_long_args`
is honoured (destinations become prefixes, so shared destinations are allowed).
snapback defaults `link_dest` to `1` (rsnapshot defaults to `0`); set
`link_dest 0` if the user wants rsnapshot's `cp -al` behaviour.

## Troubleshooting `configtest` / setup errors

| Message | Fix |
|---|---|
| `Configuration file not found` | Create the config (`snapback init --local`, or write `~/.snapshotrc`, or pass `--config`) |
| `DIRS is required` / `DIRS not found` | Add `DIRS='...'` or at least one `backup <src> <dest>` line |
| `Directory must be absolute path in global mode` | Use absolute paths, or switch to project-local mode |
| `TARGETBASE must be within workspace in local mode` | Use a relative path inside the project, e.g. `./.snapshots` |
| `Destination collision` | Give same-basename sources distinct destinations: `backup <src> <dest>` |
| `does not support hard links` | Move `TARGETBASE` to a hard-link filesystem, or (with user consent) `cmd_cp copy` |
| `case-insensitive` warning | Informational; fine unless files differ only by case |
| `Remote backup sources are not allowed in project-local mode` | Use global mode for SSH sources |
| `Hooks (...) are disabled in project-local mode` | Add `allow_local_hooks 1` (only for trusted repos) |
| `unknown configuration directive` | Fix the typo (the message suggests the nearest known directive) |
| `link_dest 0` / `link_dest 1 + cmd_cp` warnings | Informational; `link_dest` default is safer, `cmd_cp` is ignored in that mode |
| `Stale lockfile` / `already running` | Wait for the other run, or remove a confirmed-stale lockfile (`lockfile`, `stop_on_stale_lockfile`) |

## Reference

- Full option reference and examples: `README.md`, `snapshotrc.example`
- Deep dive on local-mode workflows: `docs/agentic-development.md`
- Ongoing take/restore loop: `skills/snapback-project-snapshots/SKILL.md`
- After upgrading or changing config, re-run `snapback configtest` and re-run
  `snapback init` after changing `retain` counts/names.
