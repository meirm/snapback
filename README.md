# snapback

**Space-efficient snapshot-based backup system for Unix/Linux**

[![License: GPL v2](https://img.shields.io/badge/License-GPL%20v2-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20BSD-lightgrey)]()

---

## Table of Contents

- [Overview](#overview)
- [Why snapback?](#why-snapback)
- [Key Features](#key-features)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Project-Local Snapshots](#project-local-snapshots)
  - [Restoring safely](#restoring-safely)
  - [Running on a production server](#running-on-a-production-server)
  - [Scheduling](#scheduling)
- [Configuration](#configuration)
- [Usage](#usage)
  - [Setup Commands](#setup-commands)
  - [Backup Operations](#backup-operations)
  - [Recovery Operations](#recovery-operations)
- [Usage Examples](#usage-examples)
- [Automated Backups with Cron](#automated-backups-with-cron)
- [Utility Scripts](#utility-scripts)
- [Disk Usage and Change Reports](#disk-usage-and-change-reports)
- [How It Works](#how-it-works)
- [Python Implementation](#python-implementation)
- [Container Testing](#container-testing)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Best Practices](#best-practices)
- [License](#license)
- [Contributing](#contributing)

---

## Overview

**snapback** is a snapshot-based backup system written in Python that uses rsync and hard links to create space-efficient, incremental backups with multiple retention policies. By default it maintains four tiers of snapshots — hourly, daily, weekly, and monthly — and the tiers (names and counts) are configurable with `retain` directives.

Unlike traditional backup systems that create full copies of your data, snapback leverages hard links to store only the changed files, dramatically reducing storage requirements while maintaining instant access to every snapshot. All backups are stored as regular directories with human-readable filenames—no proprietary formats, no databases, no compression archives.

The modern Python 3.10+ implementation features comprehensive testing (439 tests, including a real-binary integration lane), proper error handling, and easy installation via pip/uv. Whether you're a developer protecting working directories, a sysadmin managing servers, or a power user running a home NAS, snapback provides a transparent, reliable, and efficient backup solution that Just Works™.

## Why snapback?

- **Space Efficient**: Only changed files consume additional disk space. Unchanged files are hard-linked, typically using just 1.5-3x source size instead of 20-40x for full copies.
- **Transparent**: All backups are regular directories. Browse them with standard tools, no special software needed.
- **Simple**: Clean Python implementation, minimal dependencies, easy to understand and customize.
- **Time-Based Retention**: Configurable interval policy (hourly → daily → weekly → monthly by default) provides both granular recent history and long-term archives.
- **No Vendor Lock-in**: Plain directories and files. Your data is always accessible, even without snapback.
- **Fast Recovery**: No extraction, no decompression. Copy files directly from snapshots.

## Key Features

- **Configurable Retention Policy**
  - Ordered intervals via `retain <name> <count>`; custom interval names supported
  - Defaults: 24 hourly slots (hour-0 to hour-23), 8 daily (day-0 to day-7),
    5 weekly (week-0 to week-4), 13 monthly (month-0 to month-12)
  - Total: 50 snapshot slots covering ~1 year of history
  - Slot 0 of each interval is the current one, so 24 hourly slots hold 23 hours of history

- **Space-Efficient Storage**
  - Hard links via rsync `--link-dest` by default (`cp -al` via `link_dest 0`,
    with a symlink-preserving Python fallback) for unchanged files
  - Only modified files consume additional space
  - Typical storage: 1.5-3x source size (vs 20-40x for full copies)

- **Flexible Recovery Options**
  - Full recovery: restore entire snapshot
  - Selective recovery: restore only deleted/missing files
  - Tagged snapshots: preserve important states indefinitely
  - Point-in-time recovery from any snapshot

- **Safe Operations**
  - Dry-run mode for testing
  - Lockfile with stale-PID detection prevents overlapping runs
  - Optional lazy deletes keep the oldest snapshot until the backup succeeds
  - Configurable rsync filters (file size, patterns, per-source excludes)
  - Non-destructive recovery options

- **Hooks and Command Backup Points**
  - `cmd_preexec` / `cmd_postexec` around the hourly backup
  - `backup_exec` runs arbitrary commands (notifications, remote triggers)
  - `backup_script` runs scripts that populate a temp dir, then snapshots it
  - Optional/required severity per point; disabled in local mode unless enabled

- **Decoupled Sync (`sync_first`)**
  - `snapback sync [dest]` fills a staging `.sync` directory
  - `snapback hourly` then only rotates and promotes `.sync` → hour-0

- **Remote (SSH) Sources**
  - `backup user@host:/path host/path/` over ssh
  - `cmd_ssh`, `ssh_args`, `--numeric-ids`, `one_fs` (`-x`)

- **Operational Extras**
  - `snapback du [snapshot] [--dest] [--json]` reports inode-aware disk usage
  - `snapback report [a b] [--json]` reports added/changed/deleted files
  - `snapback configtest` validates configuration without running a backup
  - Durable timestamped log file via `logfile`
  - Configurable rsync retries (`retries`, `retry_wait`)
  - Multiple backup points with explicit destinations (`backup <source> <dest>`)
  - Non-zero exit codes when a backup or rotation fails

- **Minimal Dependencies**
  - Python 3.10+
  - rsync 3.0+
  - Standard Unix utilities: cp (optional, used for fast hard-link copies), mv, find

## Prerequisites

### System Requirements

- **Operating System**: Linux, macOS, BSD, or any Unix-like system
- **Python**: Version 3.10 or later
- **rsync**: Version 3.0 or later
- **Disk Space**: At least 1.5-3x your source data size
- **pip or uv**: For installing Python packages

### Verify Prerequisites

```bash
# Check Python version (3.10+ required)
python3 --version

# Check rsync version
rsync --version

# Check pip or uv is available
pip --version
# or
uv --version
```

## Installation

snapback is distributed from this repository (source, Python wheels/sdists you
build locally, and a container image). It is **not published on PyPI** — the
`snapback` name on PyPI belongs to an unrelated project, so do not
`pip install snapback`.

### Option 1: Install as a tool from Git (Recommended)

```bash
# Isolated global install with uv
uv tool install git+https://github.com/meirm/snapback.git

# or with pipx
pipx install git+https://github.com/meirm/snapback.git
```

### Option 2: Install into a virtual environment from Git

```bash
python -m venv ~/.local/share/snapback-venv
. ~/.local/share/snapback-venv/bin/activate
pip install git+https://github.com/meirm/snapback.git
# or: uv pip install git+https://github.com/meirm/snapback.git
```

### Option 3: Clone and install for development

```bash
git clone https://github.com/meirm/snapback.git
cd snapback

# Sets up the project and the dev dependency group (pytest, coverage, black, ruff)
uv sync
# or: uv pip install -e ".[dev]"    /    pip install -e ".[dev]"
```

### Option 4: Build and install a wheel locally

```bash
uv build --out-dir dist          # or: python -m build (install 'build' first)
pip install dist/snapback-*-py3-none-any.whl
```

The `Dockerfile` also provides a `runtime` target for container deployments
(`make container-build` builds the `test` image; see [Container Testing](#container-testing)).

### Verify Installation

```bash
snapback --help
snapls --help
snapdiff --help
```

The commands `snapback`, `snapls`, and `snapdiff` will be available in your PATH after installation.

## Quick Start

Get up and running in 5 minutes:

```bash
# 1. Generate sample configuration
snapback sampleconfig > ~/.snapshotrc

# 2. Edit configuration (set DIRS to directories you want to backup)
nano ~/.snapshotrc

# 3. Initialize snapshot directory structure
snapback init

# 4. Create your first backup
snapback hourly

# 5. Verify backup was created
ls -la ~/.Snapshots/hour-0/
```

Your first snapshot is ready! See [Automated Backups with Cron](#automated-backups-with-cron) to set up automatic backups.

## Project-Local Snapshots

snapback supports **project-local mode** for agentic software development workflows. In this mode, snapshots are stored locally within your project directory rather than globally, making them perfect for AI agents, coding sessions, and version control checkpoints.

### Benefits for Agentic Development

- **Session Checkpoints**: Create snapshots at key points during AI-assisted development
- **Quick Rollbacks**: Instantly revert to previous states during experimentation
- **Git-Friendly**: the snapshot directory and `.snapshotrc` are auto-added to `.gitignore`
- **Workspace Isolation**: Each project has its own snapshot history
- **Respects .gitignore**: Automatically excludes files based on `.gitignore` patterns

### Quick Setup for Project-Local Mode

```bash
# Navigate to your project
cd /path/to/your/project

# Initialize project-local snapback (auto-detects git repositories)
snapback init

# Or explicitly use local mode
snapback init --local

# Choose where snapshots are stored (default: .snapshots)
snapback init --local --snapshots-dir .snapback

# Create snapshots during development
snapback hourly  # Creates a checkpoint

# Tag important states
snapback tag hour-0 "before-refactor"
snapback tag hour-0 "working-feature-x"

# Roll back if needed — preview first, then choose the safe form
snapback recover --dry-run hour-2        # show what would change
snapback recover --keep-existing hour-2  # restore only what is missing
snapback recover hour-2                  # full rollback of the tracked tree
```

### How It Works

When you run `snapback init` in a git repository:

1. Creates `./.snapshotrc` with local configuration
2. Creates the snapshot directory (`./.snapshots`, or the directory given to `--snapshots-dir`)
3. Automatically updates `.gitignore` to exclude both that directory and `.snapshotrc`
4. Respects your existing `.gitignore` patterns during backups
5. Excludes `.git/`, the configured snapshot directory and `.snapshotrc` — the exclusion follows
   the setting, so snapshots are never taken of the snapshots

### Configuration Priority

snapback checks for configuration in this order:

1. **Local** `./.snapshotrc` (current directory) - highest priority
2. Explicit `--config` flag or `$SNAPSHOTRC` environment variable
3. **Global** `~/.snapshotrc` (home directory) - lowest priority

### Project-Local Configuration Example

```bash
# ./.snapshotrc (automatically created by snapback init --local)
# Project-local configuration
DIRS='.'
TARGETBASE='./.snapback'   # any directory inside the project
RSYNC_PARAMS=''
```

The configuration uses relative paths (`.` for current directory) which are only allowed in project-local mode.
`TARGETBASE` must stay inside the project; `init` refuses absolute or escaping directories.
A fully commented reference is in **[snapshotrc.example](snapshotrc.example)**.

### Restoring safely

| Goal | Command | Effect |
| --- | --- | --- |
| Roll the project back | `snapback recover hour-1` | Restores the snapshot and deletes files added since |
| Preview a rollback | `snapback recover --dry-run hour-1` | Reports what would change, changes nothing |
| Restore only what is missing | `snapback recover --keep-existing hour-1` | Never deletes or overwrites — safe when unsure |
| Undelete files only | `snapback undel hour-1` | Restores missing files, never deletes |

Paths that snapshots never contain are protected from deletion by any restore: `.git`, gitignored
files and directories, the snapshot directory itself, and `.snapshotrc`. Everything else the
snapshot does not contain is removed by a full `recover`.

After a restore, verify the project is intact (`.git` present, `.snapshotrc` present, expected
files readable) before continuing. Rehearse the first restore of any project in a copy.

### Running on a production server

Snapshots live inside the project, which creates two obligations.

**1. Keep them out of the web root.** If the project directory is served by a web server,
`.snapshots/` is a downloadable copy of your entire application — including any secrets in it.
Deny dot-files and dot-directories:

```nginx
# nginx — deny dot-directories (.snapshots, .git) and dot-files (.snapshotrc, .env)
location ~ /\. {
    deny all;
    access_log off;
    log_not_found off;
}
```

```apache
# apache — same rules
<DirectoryMatch "/\.[^/]*">
    Require all denied
</DirectoryMatch>
<FilesMatch "^\.">
    Require all denied
</FilesMatch>
```

Alternatively, keep the snapshot directory outside the document root. If you do, remember it must
stay on the same filesystem for hard links to work, and that project-local mode only accepts paths
inside the project — a directory excluded from serving is the safer answer.

**2. Snapshots share the partition with the application.** Rotation hard-links unchanged files, so
the cost is your data plus the changes — but a large file that changes every hour costs a full copy
every hour. Monitor free space on that partition and tune the retention settings if needed.

**It is not a database backup.** rsync reading an open database's files can capture torn pages. Dump
the database to a directory and let snapback snapshot that, rather than snapshotting live database
files and calling it a backup. `backup_script` automates this: the script writes a consistent dump
into a temp directory which snapback then snapshots into `<slot>/<dest>/`.

### Scheduling

Cron works, but cron's `PATH` is minimal (`/usr/bin:/bin`). Use the absolute path to the installed
`snapback` binary, and `cd` to the project so `./.snapshotrc` is found:

```cron
PATH=/usr/local/bin:/usr/bin:/bin
0  * * * *  cd /path/to/project && /usr/local/bin/snapback hourly  >> /var/log/snapback.log 2>&1
58 23 * * * cd /path/to/project && /usr/local/bin/snapback daily   >> /var/log/snapback.log 2>&1
56 22 * * 1 cd /path/to/project && /usr/local/bin/snapback weekly  >> /var/log/snapback.log 2>&1
0  1 1 * *  cd /path/to/project && /usr/local/bin/snapback monthly >> /var/log/snapback.log 2>&1
```

If snapback is not installed, run it from the repository: `uv run --project /path/to/snapback
snapback hourly`, or an absolute path to the virtualenv's `bin/snapback`.

On Linux, systemd timer units are the sturdier option — real logging, catch-up after downtime, and
no `PATH` surprises:

```ini
# /etc/systemd/system/snapback-hourly.service
[Unit]
Description=snapback hourly snapshot
After=network.target

[Service]
Type=oneshot
User=root
# Either set the working directory, or pass --config with the full path to the config
WorkingDirectory=/path/to/project
ExecStart=/usr/local/bin/snapback --config /path/to/project/.snapshotrc hourly
```

```ini
# /etc/systemd/system/snapback-hourly.timer
[Unit]
Description=Run snapback hourly

[Timer]
OnCalendar=hourly
Persistent=true
RandomizedDelaySec=60

[Install]
WantedBy=timers.target
```

```bash
systemctl daemon-reload
systemctl enable --now snapback-hourly.timer
systemctl list-timers snapback-hourly.timer   # next run, last run
journalctl -u snapback-hourly.service         # what it did
```

Repeat the pair for `daily`, `weekly` and `monthly` with their own `OnCalendar` values
(`OnCalendar=daily`, `weekly`, `monthly`). `RandomizedDelaySec` avoids several projects hitting
rsync at the same instant.

### Global vs. Local Mode

**Global Mode** (traditional):
- Config: `~/.snapshotrc`
- Snapshots: `~/.Snapshots/`
- Use case: System-wide backups, home directory protection
- Requires absolute paths

**Local Mode** (project-specific):
- Config: `./.snapshotrc`
- Snapshots: `./.snapshots/`
- Use case: Development projects, AI agent checkpoints, experimentation
- Allows relative paths

### Force Global Mode

If you're in a git repository but want global mode:

```bash
snapback init --global
```

This bypasses the auto-detection and uses your global `~/.snapshotrc` configuration.

### Example Agentic Workflow

```bash
# 1. Start development session
cd ~/projects/my-app
snapback init

# 2. Create initial checkpoint
snapback hourly
snapback tag hour-0 "clean-state"

# 3. AI agent makes changes
# ... AI generates code ...

# 4. Create checkpoint after AI changes
snapback hourly
snapback tag hour-0 "ai-generated-feature"

# 5. Test the changes
npm test

# 6. If tests fail, revert — preview, then prefer the non-destructive form
snapback recover --dry-run ai-generated-feature
snapback recover --keep-existing ai-generated-feature   # or a full: recover ai-generated-feature

# 7. If tests pass, commit to git
git add .
git commit -m "Add AI-generated feature"

# 8. Continue development...
```

### Git Branch Switching and Hard Links

**Important**: Git branch switching can break hard links between snapshots when git uses its delete-and-replace strategy. This reduces space efficiency but does not affect functionality—snapshots still preserve state accurately.

**Space Impact**: Frequent branch switching may increase disk usage from ~1.5-3x to ~2-3x source size. This is expected behavior, not a bug. To minimize impact:
- Snapshot before switching branches and tag important states
- Use git worktrees for parallel branch work instead of frequent switching
- Monitor disk usage with `du -sh .snapshots/`

See **[docs/agentic-development.md](docs/agentic-development.md)** for comprehensive guide on using snapback with AI agents, development workflows, and detailed explanation of hard links and git interaction.

Agents can load two skills from this repository:

- **[skills/snapback-setup/SKILL.md](skills/snapback-setup/SKILL.md)** — guided
  first-time setup: local vs global mode, config templates, validation, first
  backup, scheduling, and `configtest` troubleshooting.
- **[skills/snapback-project-snapshots/SKILL.md](skills/snapback-project-snapshots/SKILL.md)** —
  the ongoing checkpoint loop, which restore to choose, and how to verify one.

## Configuration

snapback requires a configuration file at `~/.snapshotrc` (or custom path via `$SNAPSHOTRC` environment variable).

### Configuration Variables

```bash
# Required (or use `backup` directives): space-separated list of directories to backup
DIRS="/home/user/Documents /home/user/Projects"

# Required: Base directory for all snapshots
TARGETBASE="~/.Snapshots"

# Optional: Additional rsync parameters
RSYNC_PARAMS="--max-size=1.5m --exclude=node_modules --exclude=.git"
```

### Configuration Options

- **DIRS**: Absolute paths to directories you want to backup. Separate multiple directories with spaces. Alternatively define backup points with `backup <source> <dest>` (see below).
- **TARGETBASE**: Where snapshots are stored. Default: `~/.Snapshots`. Ensure this location has sufficient disk space.
- **RSYNC_PARAMS**: Optional rsync flags for filtering/customization.

### Retention and Backup Directives

In addition to the bash-style variables, snapback understands rsnapshot-style
directives in the same file:

```bash
# Retention: interval name and number of slots (ordered most -> least frequent).
# The first interval is the one rsync writes into. Defaults: hour=24 day=8 week=5 month=13.
retain hour 24
retain day 8
retain week 5
retain month 13
# Custom levels are allowed and get their own command:
#retain alpha 6
#retain beta 7
# A later retain for the same name overrides the earlier count, so a base
# config can be included and overridden per instance:
#include_conf /etc/snapback.d
#retain day 30

# Backup points with explicit destinations avoid basename collisions and
# allow per-source filters. Destinations are relative to the snapshot dir.
#backup /srv/data/data srv-data/ exclude=*.tmp,*.log rsync_args=--bwlimit=16
#backup /etc etc/
# Per-point option values keep their quotes (spaces stay in one rsync argument).
# Repeat the key for multiple arguments; commas separate options (quotes respected):
#backup /srv/data/data srv-data/ exclude="cache dir",exclude=*.tmp
#    rsync_args=--bwlimit=16 +rsync_long_args="--rsync-path=sudo rsync"

# Remote backup points use rsync over ssh. An explicit destination is required.
#cmd_ssh /usr/bin/ssh
#ssh_args -p 2222 -i /root/.ssh/backup
#one_fs 1
#backup root@files.example.com:/etc/ files.example.com/etc/

# Global rsync filters
#exclude *.pyc
#include *.pdf
#exclude_file /etc/backup.exclude

# Locking (on by default at <TARGETBASE>/.snapback.lock; use `lockfile none` to disable)
#lockfile /var/run/snapback.pid
#stop_on_stale_lockfile 0

# Move the oldest snapshot aside during rotation and delete it only after a
# successful backup (protects the oldest copy if rsync fails)
#use_lazy_deletes 1

# Higher intervals skip rotation when the previous interval's oldest slot is
# missing/empty (prevents losing history when e.g. daily runs without hourly)
#rotate_empty_intervals 0

# rsync retry behaviour
#retries 3
#retry_wait 5

# Durable log file (messages are always also printed to stdout/stderr).
# Special values /dev/stdout, /dev/stderr and - write only to that stream
# (no duplicate/timestamped mirroring).
#logfile /var/log/snapback.log

# Extra rsync merge-filter file (passed as --filter=merge <path>)
#filter_file /etc/snapback.filter

# Run cmd_postexec after lazy-delete cleanup and after the sync swap so it sees
# freed space / the promoted snapshot (default 0: run before cleanup)
#postexec_after_lazy_delete 1

# Path to cp for hard-link copies (default: auto-detect). `cmd_cp none` forces
# the built-in Python hard-link copy (errors if hard links are unsupported);
# `cmd_cp copy` allows full file copies on filesystems without hard-link support
#cmd_cp /bin/cp
#cmd_rsync /usr/bin/rsync

# Use rsync --link-dest for the lowest interval / .sync staging (default: 1).
# Set to 0 to use hard-link copies with cp -al instead; cp -al shares inodes so
# metadata-only changes (mode/owner) can propagate into older snapshots.
#link_dest 1
```

### Hooks and Command Backup Points

snapback supports rsnapshot's hook and script backup points:

```bash
# Run once before and after the hourly backup (lowest interval).
# A failing cmd_preexec aborts before any rotation.
cmd_preexec /usr/local/bin/pre-backup.sh
cmd_postexec /usr/local/bin/post-backup.sh
stop_on_postexec_error 1          # default 0: postexec failure is a warning

# Run a shell command during the backup, in config order with backup points.
# optional (default): failure is a warning; required: failure aborts and exits 1.
backup_exec /usr/bin/logger "snapback backup starting" optional
backup_exec /usr/local/bin/check-disk.sh required

# Run a script with cwd=<TARGETBASE>/tmp; whatever it creates there is rsynced
# into <slot>/<dest>/ and the temp dir is removed.
backup_script /usr/local/bin/backup_pgsql.sh postgres/ required
```

Example database dump (safe with `backup_script`):

```bash
#!/bin/sh
# /usr/local/bin/backup_mysql.sh — runs with cwd set to a temp directory
mysqldump --all-databases --single-transaction > all.sql
```

Notes:

- Hooks run only for the most frequent interval (e.g. `snapback hourly`), not for
  `daily`/`weekly`/`monthly` rotations, matching rsnapshot.
- In **project-local mode** hooks are disabled by default (a cloned
  `./.snapshotrc` must not execute commands silently). Add `allow_local_hooks 1`
  to enable them.
- A failed `backup_script` keeps the previous slot-0 data (hard-linked from
  slot 1) and never writes a partial dump.
- `--dry-run` prints the commands that would run without executing them.

### Filesystem requirements

`TARGETBASE` must be writable and support hard links. `configtest` and `init`
probe it (hard-link probe + case-sensitivity warning); backups also fail loudly
with an actionable error instead of silently copying whole trees:

- `cmd_cp none` (or auto-detected `cp -al`) uses hard-link copies; if the
  filesystem rejects `os.link`/`cp -al` the run fails with an error naming the
  directory (rsnapshot issue #350).
- `cmd_cp copy` explicitly allows falling back to full file copies on
  filesystems without hard-link support (e.g. CIFS/exFAT) — snapshots then cost
  full space per copy.
- Case-insensitive filesystems (default macOS APFS, some USB formats) only warn:
  file names differing only by case collide in snapshots.

### `link_dest` (rsync-native hard links, enabled by default)

```bash
link_dest 1        # default
link_dest 0        # use cp -al hard-link copies instead
```

With `link_dest 1` (the default), snapback does not copy the previous slot with
`cp -al`. Instead slot 0 is created empty and every rsync runs with
`--link-dest=<previous slot>/<dest>`, so rsync itself hard-links unchanged files
and writes only new content. With `sync_first 1`, `snapback sync` stages into
`.sync.new` using `--link-dest` and swaps it into `.sync` only after a fully
successful sync.

Why it is the default: plain `cp -al` hard links share inodes between snapshots.
GNU rsync `-a` updates permissions/ownership in place when only metadata changed,
which would alter the older snapshot too (rsnapshot issue #344). With
`--link-dest`, rsync copies the file instead of linking it when attributes
differ, so previous snapshots keep their metadata.

Tradeoffs:

- `cmd_cp` is ignored for lowest-interval snapshots (`configtest` warns when
  both are set).
- `link_dest 0` switches to `cp -al`; `configtest` prints a warning that
  metadata-only changes can propagate into older snapshots in that mode.
- Like rsnapshot, if a source is unavailable when a snapshot is built, the new
  slot will not contain that point and the next run must copy it again (the
  previous slot is still retained until rotation drops it).
- Unchanged files still share inodes between consecutive snapshots; verify with
  `ls -li hour-0/... hour-1/...`.

### Migrating from rsnapshot

snapback reads most of an `rsnapshot.conf` directly. Point it at the file with
`--config` and validate before trusting it:

```bash
snapback --config /etc/rsnapshot.conf configtest
snapback --config /etc/rsnapshot.conf hourly
```

| rsnapshot directive | snapback handling |
| --- | --- |
| `snapshot_root <path>` | alias for `TARGETBASE` (trailing slash stripped) |
| `retain <name> <count>` / `interval` | native |
| `backup <src> <dest> [opts]` | native, incl. comma-separated `exclude=a,exclude=b` and `+rsync_long_args=…` |
| `backup_script` / `backup_exec` | native, incl. `optional` / `required` |
| `exclude` / `include` / `exclude_file` / `include_file` / `filter_file` | native (`filter_file` passes rsync `--filter=merge <path>`) |
| `cmd_cp` / `cmd_rsync` / `cmd_ssh` / `ssh_args` | native |
| `rsync_short_args` / `rsync_long_args` | native (appended to the rsync command) |
| `rsync_numtries` / `rsync_wait_between_tries` | aliases for `retries` / `retry_wait` |
| `lockfile` / `stop_on_stale_lockfile` / `use_lazy_deletes` | native |
| `sync_first` / `link_dest` / `one_fs` | native (note: snapback defaults `link_dest` to `1`) |
| `cmd_preexec` / `cmd_postexec` / `stop_on_postexec_error` | native (`postexec_after_lazy_delete 1` runs postexec after lazy-delete cleanup / sync swap) |
| `verbose` / `loglevel` / `logfile` | parsed (`logfile` is used; levels documented below) |
| `include_conf` | native (file or directory of `*.conf` drop-ins, dotfiles skipped, sorted order; later `retain` overrides earlier ones) |
| `config_version` | accepted and reported by `configtest` |
| `cmd_rm` / `cmd_logger` / `cmd_du` / `cmd_rsnapshot_diff` | accepted, ignored (snapback has its own `du`/`diff`) |
| `no_create_root` | accepted; snapback always creates `TARGETBASE` (noted by `configtest`) |
| `linux_lvm_*` | rejected with a clear "not supported" error |

Notes:

- Line continuation (a following line starting with whitespace) is supported,
  and directives may be separated by tabs or spaces.
- rsnapshot's default `rsync_long_args … --relative` is passed through. In that
  mode the `backup` destination is a prefix and rsync appends the source path, so
  several sources may share one destination (e.g. `backup /etc/ localhost/` and
  `backup /home/ localhost/`), exactly like rsnapshot.
- Unknown directives are still rejected, with a "did you mean …" suggestion for
  typos.
- `snapback recover`/`undel`/`delete` are additions rsnapshot does not have.

### Remote (SSH) Backups

Remote sources use the standard rsync remote syntax and require an explicit
destination:

```bash
cmd_ssh /usr/bin/ssh                 # default: ssh
ssh_args -p 2222 -i /root/.ssh/backup
one_fs 1                             # add -x: stay on one filesystem

backup root@files.example.com:/etc/   files.example.com/etc/
backup user@host:/srv/data            host-srv/data/
backup rsync://example.com/pub/       example.com/pub/
```

- `host:/path`, `user@host:/path`, `host::module` and `rsync://…` are treated as
  remote. Local paths containing a colon must start with `/`, `./` or `../`.
- Remote points are rejected in project-local mode, and `DIRS` cannot contain
  remote sources (use `backup <source> <dest>`).
- All rsync runs pass `--numeric-ids`, so ownership is preserved by uid/gid
  rather than name mapping (important for remote and root backups).
- Transient failures are retried per `retries` / `retry_wait`; with
  `use_lazy_deletes 1` a failed run never deletes the oldest snapshot.
- `recover` and `undel` are local-only: remote points are skipped with a warning
  (restore them manually with rsync/scp).

### Decoupled Sync (`sync_first`)

With `sync_first 1`, rsync no longer runs at the rotation moment. Instead:

```bash
sync_first 1
```

```bash
# 1. Copy current data into <TARGETBASE>/.sync (runs preexec/postexec/hooks)
snapback sync            # or: snapback sync host/etc   (one backup point)

# 2. Rotate and promote .sync to hour-0 (fast, no rsync; still atomic rename)
snapback hourly
```

Behaviour:

- `snapback sync` requires `sync_first 1`. The first sync after a rotation seeds
  `.sync` from the current `hour-0` with hard links, so unchanged files keep
  their inodes; later syncs rsync into `.sync` in place.
- `snapback hourly` (the lowest configured interval) refuses to run when `.sync`
  does not exist — run `snapback sync` first. It rotates the slots and renames
  `.sync` to `hour-0`, then the next `sync` re-seeds inode sharing.
- `cmd_preexec`, `cmd_postexec`, `backup_exec` and `backup_script` run during
  `snapback sync`, not during `snapback hourly`.
- `snapback sync` is staged in `.sync.new` and swapped into `.sync` only after
  every backup point succeeds. A failed sync discards `.sync.new`, keeps the
  previous `.sync` untouched and exits non-zero, so `hourly` can only ever
  promote a fully successful sync (rsnapshot issue #42).
- If `.sync` does not exist yet (first run after a failed sync), `hourly`
  refuses to rotate until a sync succeeds.
- `.sync` is an internal directory: it is ignored by `list`, `du`, `snapls` and
  `recover`/`undel` reject it as a snapshot name.

`include_conf <path>` includes another configuration file at that point, or
every non-hidden file in a directory in sorted order (subdirectories and
dot-files are skipped). Later directives win: a `retain` for an interval that
was already defined overrides its count while keeping its position, and
`configtest` reports the override as a note.

After changing `retain` counts or interval names, run `snapback init` again to
create the new snapshot slots (existing slots are left untouched).

Validate a configuration without running a backup:

```bash
snapback --config /path/to/config configtest
```

Run any configured interval (including custom `retain` levels):

```bash
snapback run alpha
```

### Example Configuration

```bash
# ~/.snapshotrc
DIRS="/home/user/Documents /home/user/Code /home/user/.config"
TARGETBASE="/mnt/backups/Snapshots"
RSYNC_PARAMS="--max-size=100m --exclude=*.tmp --exclude=.cache"
```

### Generate Sample Configuration

```bash
snapback sampleconfig
```

### Custom Configuration Path

```bash
# Use a different config file with --config flag
snapback --config /path/to/custom/config hourly

# Or use environment variable
export SNAPSHOTRC=/path/to/custom/config
snapback hourly
```

## Usage

### Setup Commands

#### Initialize Snapshot Directory Structure

```bash
snapback init
```

Creates the directory structure for all configured snapshot slots (hour-0 through month-12 with the defaults, 50 directories). Run this once before your first backup.

#### Generate Sample Configuration

```bash
snapback sampleconfig
```

Prints a sample configuration file to stdout. To create the configuration file:

```bash
snapback sampleconfig > ~/.snapshotrc
```

Redirect the output to a file to save the sample configuration.

#### Display Help

```bash
snapback --help
snapback <command> --help  # Get help for specific command
```

Shows usage information, available commands, and options.

#### Global Options

```bash
snapback --config PATH <command>   # use a specific configuration file
snapback --dry-run <command>       # show what would happen, change nothing
snapback -v <command>              # verbose (repeatable: -vv)
snapback -V <command>              # extra verbose
snapback -D <command>              # debug, including rsync command lines
snapback -q <command>              # quiet: no informational stdout, errors still shown
snapback --version
```

`verbose` / `loglevel` in the configuration file also raise the verbosity
(`verbose 1-2` ≈ `-v`, `verbose 3-4` ≈ `-V`, `verbose 5` ≈ `-D`, `loglevel 9` ≈ `-V`).
`--json` is available on `configtest`, `du` and `report`.

#### Compare Two Snapshots

```bash
snapback diff-snapshots hour-0 hour-1          # recursive diff of two snapshots
snapback diff-snapshots hour-0 hour-1 src/app  # restrict to one path
```

Prints a recursive unified diff. Exits non-zero when a snapshot is missing or
an internal directory (`.sync`, `tmp`, `_delete.*`) is passed.

### Backup Operations

#### Create Hourly Snapshot

```bash
snapback hourly
```

Creates a new hourly snapshot by:
1. Retiring the oldest slot (hour-23 is deleted, or moved aside first when
   `use_lazy_deletes 1` is set)
2. Shifting the remaining slots up (hour-22 → hour-23, …, hour-0 → hour-1)
3. Creating hour-0 with rsync `--link-dest` against hour-1 (or a hard-link
   copy of hour-1 when `link_dest 0`, or an empty directory on the first run)
4. Running rsync for every backup point to update hour-0 with current data

**Note**: This is the main backup command. Run it via cron every hour. If rsync
fails for any backup point, snapback exits non-zero and — with lazy deletes —
keeps the oldest snapshot instead of deleting it.

#### Rotate to Daily Snapshot

```bash
snapback daily
```

Rotates the daily interval (retires day-7, shifts day-0 → day-1, …) and promotes hour-23 to day-0. It does not touch the weekly tier. Skipped with a warning if hour-23 is missing or empty. Run once daily at 23:58.

#### Rotate to Weekly Snapshot

```bash
snapback weekly
```

Rotates the weekly interval (retires week-4, shifts week slots) and moves day-7 to week-0. Run once weekly (e.g., Monday at 22:56) **before** the daily rotation.

#### Rotate to Monthly Snapshot

```bash
snapback monthly
```

Rotates the monthly interval (retires month-12, shifts month slots) and moves week-4 to month-0. Run on the 1st of each month (e.g., 01:00).

#### Sync Without Rotating (`sync_first`)

```bash
snapback sync
snapback sync host/etc
snapback --dry-run sync
```

Copies every backup point (or only the given destination) into
`<TARGETBASE>/.sync`. Requires `sync_first 1` in the configuration. See
[Decoupled Sync](#decoupled-sync-sync_first).

#### Rotate Any Configured Interval

```bash
snapback run alpha
```

Runs the same rotation/promotion logic for any interval defined with
`retain <name> <count>` (see [Retention and Backup Directives](#retention-and-backup-directives)).
The built-in `hourly`, `daily`, `weekly`, and `monthly` commands map onto the
`hour`, `day`, `week`, and `month` interval names.

#### Validate Configuration

```bash
snapback configtest
snapback --config /path/to/config configtest
```

Parses the configuration, checks intervals, backup points and destination
collisions, reports missing binaries (`rsync`, `cp`, `ssh`) or source
directories, and probes the `TARGETBASE` filesystem: it creates and removes a
tiny probe directory to verify the filesystem is writable, supports hard links
(an error unless `cmd_cp copy` is set), and to warn when it is case-insensitive.
`snapback init` runs the same probe before creating the snapshot structure.
Exits non-zero on error, so it fits into CI or a pre-flight cron step.

#### Dry-Run Mode

```bash
snapback --dry-run hourly
```

Simulates the backup operation without modifying any files. Use this to test configuration changes safely.

### Recovery Operations

#### Full Recovery from Snapshot

```bash
snapback recover hour-3
```

**WARNING**: Overwrites current files with the snapshot version. Use with caution.

Restores all directories from the specified snapshot, replacing current files. Useful for complete system rollback.

#### Recover Deleted Files Only

```bash
snapback undel hour-1
```

Restores only files that are missing from the current directories. Existing files are NOT overwritten. Safe for recovering accidentally deleted files.

**Example**: You deleted a file 2 hours ago. Run `snapback undel hour-2` to restore it without affecting other files.

#### Tag a Snapshot for Preservation

```bash
snapback tag hour-1 before-upgrade
```

Creates a named copy of a snapshot that won't be automatically deleted by rotation. Useful before system upgrades, major changes, or experiments.

**Example**: Before upgrading software:

```bash
snapback hourly              # Create fresh snapshot
snapback tag hour-0 pre-v2-upgrade
# ... perform upgrade ...
# If something breaks:
snapback recover pre-v2-upgrade
```

#### Delete Specific Path from Latest Snapshot

```bash
snapback delete /home/user/large-file.iso
```

Removes a specific path from the hour-0 snapshot. Useful for removing accidentally backed-up large files or sensitive data.

**Note**: Only removes from hour-0. Other snapshots are not affected.

## Usage Examples

### Example 1: First-Time Setup

Complete walkthrough from installation to first backup:

```bash
# 1. Install snapback (see Installation above)
uv tool install git+https://github.com/meirm/snapback.git

# 2. Create configuration
cat > ~/.snapshotrc << 'EOF'
DIRS="/home/user/Documents /home/user/Projects"
TARGETBASE="/home/user/.Snapshots"
RSYNC_PARAMS="--max-size=50m"
EOF

# 3. Initialize snapshot structure
snapback init

# 4. Verify structure was created
ls ~/.Snapshots/
# Output: hour-0  hour-1  ...  day-0  ...  week-0  ...  month-0  ...

# 5. Create first backup
snapback hourly

# 6. Verify backup contains your files
ls ~/.Snapshots/hour-0/Documents/
```

### Example 2: Recovering Accidentally Deleted Files

You deleted a file 3 hours ago and need it back:

```bash
# 1. Check which snapshots contain the file
snapls myfile.txt

# 2. Recover only deleted/missing files from 3 hours ago
snapback undel hour-3

# 3. Verify the file was restored
ls -l myfile.txt
```

### Example 3: Full System Rollback

You made changes that broke your system. Rollback to yesterday:

```bash
# 1. List available snapshots
snapback list

# 2. Perform full recovery from day-1 (yesterday)
snapback recover day-1

# All files are now restored to yesterday's state
```

### Example 4: Tagging Before Risky Operations

Before making major system changes:

```bash
# 1. Create a fresh backup
snapback hourly

# 2. Tag it for safekeeping
snapback tag hour-0 before-config-changes

# 3. Make your changes
nano /etc/important-config.conf

# 4. If something breaks, recover:
snapback recover before-config-changes

# The tagged snapshot won't be deleted by rotation
```

### Example 5: Testing Configuration Safely

Before enabling a new rsync filter:

```bash
# 1. Edit configuration
nano ~/.snapshotrc
# Add: RSYNC_PARAMS="--exclude=*.log"

# 2. Test with dry-run
snapback --dry-run hourly

# 3. Review output to verify behavior

# 4. If satisfied, run actual backup
snapback hourly
```

### Example 6: Removing Large Accidentally-Backed-Up Files

You accidentally backed up a 10GB ISO file:

```bash
# 1. Remove from latest snapshot
snapback delete /home/user/Downloads/ubuntu.iso

# 2. Verify removal
ls -lh ~/.Snapshots/hour-0/Downloads/
```

## Automated Backups with Cron

For automatic, hands-off backups, configure cron to run snapback on a schedule.

### Recommended Cron Schedule

```bash
# Edit your crontab
crontab -e
```

Add these entries (find your snapback installation path with `which snapback`):

```cron
# Hourly backup (every hour at :00)
0 * * * * /usr/local/bin/snapback hourly >/dev/null 2>&1

# Daily rotation (23:58 every day)
58 23 * * * /usr/local/bin/snapback daily >/dev/null 2>&1

# Weekly rotation (Monday at 22:56)
56 22 * * 1 /usr/local/bin/snapback weekly >/dev/null 2>&1

# Monthly rotation (1st of month at 01:00)
0 1 1 * * /usr/local/bin/snapback monthly >/dev/null 2>&1
```

**Important**: Replace `/usr/local/bin/snapback` with your actual installation path (use `which snapback` to find it).

Overlapping runs are prevented by the lockfile (`<TARGETBASE>/.snapback.lock` by
default): a second invocation exits non-zero with "another snapback instance is
already running". A lockfile whose PID is no longer alive is treated as stale and
replaced automatically (set `stop_on_stale_lockfile 1` to refuse instead).

For logging without shell redirection, set `logfile /var/log/snapback.log` in the
configuration — every command then appends timestamped lines to that file.

### Timing Rationale

- **Hourly**: Top of every hour (clean, predictable)
- **Daily**: 23:58 (just before midnight, captures end-of-day state)
- **Weekly**: Monday 22:56 (before daily rotation, captures end-of-week)
- **Monthly**: 1st at 01:00 (after midnight, captures end-of-month)

The staggered timing ensures each rotation completes before the next begins.

### Enable Logging (Optional)

To log backup activity instead of discarding output:

```cron
# Log to file
0 * * * * /usr/local/bin/snapback hourly >> /var/log/snapback.log 2>&1

# Log with timestamps (requires 'ts' utility from moreutils package)
0 * * * * /usr/local/bin/snapback hourly 2>&1 | ts >> /var/log/snapback.log
```

### Verify Cron is Working

```bash
# Check cron service is running
systemctl status cron    # Linux (systemd)
service cron status      # Linux (sysvinit)
# macOS uses launchd, cron jobs work automatically

# Wait an hour, then check if backup was created
ls -lt ~/.Snapshots/
```

## Utility Scripts

### snapls - List File History Across Snapshots

Lists all snapshots containing a specific file, sorted chronologically from newest to oldest.

**Syntax**:
```bash
snapls <filename>
# or
snapback list <filename>
```

**Example**:
```bash
snapls config.yaml
```

**Output**:
```
Found 5 version(s) of 'config.yaml':

hour-0  (0 hours ago)    /home/user/.Snapshots/hour-0/config.yaml
hour-1  (1 hour ago)     /home/user/.Snapshots/hour-1/config.yaml
hour-2  (2 hours ago)    /home/user/.Snapshots/hour-2/config.yaml
day-0   (1 day ago)      /home/user/.Snapshots/day-0/config.yaml
week-0  (1 week ago)     /home/user/.Snapshots/week-0/config.yaml
```

The tool automatically sorts snapshots chronologically and displays age descriptions.

### snapdiff - Compare File Versions

Compares the current version of a file with a version N snapshots ago using vimdiff (or another diff tool).

**Syntax**:
```bash
snapdiff N <filename>
# or
snapback diff <filename> N
```

**Example**:
```bash
# Compare current file with version 3 snapshots ago
snapdiff 3 config.yaml

# Use different diff tool
snapback diff config.yaml 3 --tool meld

# Show text diff instead of opening editor
snapback diff config.yaml 3 --text
```

This opens your configured diff tool showing the differences between your current file and the version from N snapshots back.

**Requirements**: vimdiff (default) or another diff tool must be installed.

**Tip**: Use `snapls <filename>` first to see which snapshots contain the file, then use `snapdiff` to compare specific versions.

## Disk Usage and Change Reports

```bash
# Size of every snapshot slot, with hard links counted once
snapback du

# Size of one snapshot (broken down per backup point destination)
snapback du day-0

# Size of one backup point across all snapshots
snapback du --dest host/etc

# Added / changed / deleted files between the two newest snapshots
snapback report

# Explicit pair (newer, older) and machine-readable output
snapback report hour-0 hour-1 --json
snapback du --json
```

- `du` reports both **apparent** size (`st_size`) and **disk** size
  (`st_blocks * 512`). Within a snapshot, hard links are counted once; the
  "Unique" total counts each inode once across all snapshots (the space the
  whole tree really uses), while "Sum of snapshots" adds the per-snapshot
  totals (what a full copy of each would be).
- `report` compares two snapshots file-by-file using inodes for a fast
  unchanged check, then size+mtime, and prints counts and byte totals for
  added, changed, deleted and unchanged files.
- Internal directories (`_delete.*`, `.sync`, `.sync.new`, `.sync.old`, `tmp`)
  and empty placeholders are ignored. Both commands are read-only and take no
  lock.

## How It Works

### Retention System

snapback maintains an ordered list of intervals, from most frequent to least
frequent. With the default configuration that is 50 snapshot slots across four
intervals (the slot 0 of each tier is the current one):

```
┌─────────────────────────────────────────────────────────┐
│ HOURLY (24 slots)                                       │
│ hour-0 → hour-1 → hour-2 → ... → hour-23                │
│                                         ↓                │
│ DAILY (8 slots)                                          │
│ day-0 → day-1 → day-2 → ... → day-7                     │
│                                  ↓                       │
│ WEEKLY (5 slots)                                         │
│ week-0 → week-1 → week-2 → ... → week-4                 │
│                                    ↓                     │
│ MONTHLY (13 slots)                                       │
│ month-0 → month-1 → month-2 → ... → month-12            │
│                                          ↓               │
│                                     [deleted]            │
└─────────────────────────────────────────────────────────┘
```

Intervals and counts are configurable with `retain <name> <count>`; custom
names get their own `snapback run <name>` command. See
[Retention and Backup Directives](#retention-and-backup-directives).

### Rotation Flow

Each command rotates only its own interval. Less frequent intervals promote the
oldest slot of the previous interval by moving it into slot 0 — there is no
duplicate copy and no cross-tier side effect on unrelated intervals.

1. **Hourly** (`snapback hourly`):
   - hour-23 is deleted (or moved to `_delete.<pid>.hour-23` with `use_lazy_deletes 1`)
   - All hourly slots shift up (hour-22 → hour-23, …, hour-0 → hour-1)
   - hour-0 is built with rsync `--link-dest` from hour-1 (hard-link copy when `link_dest 0`)
   - rsync updates hour-0 with current data

2. **Daily** (`snapback daily`):
   - day-7 is deleted
   - All daily slots shift up (day-6 → day-7, …, day-0 → day-1)
   - hour-23 is moved to day-0

3. **Weekly** (`snapback weekly`):
   - week-4 is deleted
   - All weekly slots shift up (week-3 → week-4, …, week-0 → week-1)
   - day-7 is moved to week-0

4. **Monthly** (`snapback monthly`):
   - month-12 is deleted
   - All monthly slots shift up (month-11 → month-12, …, month-0 → month-1)
   - week-4 is moved to month-0

Because daily retires day-7 and weekly promotes it, run `weekly` **before**
`daily` on the same day (the recommended crontab above does: weekly at 22:56,
daily at 23:58).

**Rotation guard:** a higher interval only rotates when the previous interval's
oldest slot actually has content to promote. If it is missing or empty (for
example `snapback daily` run twice without a new `snapback hourly`), the rotation
is skipped with a warning instead of retiring `day-7` and leaving `day-0` empty
(rsnapshot issue #141). Set `rotate_empty_intervals 1` to rotate regardless.

With `use_lazy_deletes 1` the oldest slot is moved aside before the backup and
deleted only after the backup succeeds; a failed backup preserves it and the
next successful run cleans it up. All backup, rotation and recovery commands
hold a lockfile, so overlapping cron jobs cannot interleave rotations.

### Hard Link Magic

The key to snapback's space efficiency is hard links created by rsync
`--link-dest` (default) or `cp -al` (`link_dest 0`):

- **Hard links** point to the same data on disk
- Multiple filenames can reference the same file content
- Disk space is only consumed once, regardless of how many hard links exist
- When you modify a file, only that file's new version consumes additional space
- Unchanged files remain as hard links, using zero additional space

**Example**:
```bash
# Initial backup: 10GB of files
snapback init
snapback hourly
# Disk usage: 10GB

# 23 hours pass, you modify 500MB of files
# 23 hourly snapshots exist
snapback hourly  # (run 23 times over 23 hours)
# Disk usage: 10GB (original) + 500MB (changes) = 10.5GB
# Not: 10GB × 23 = 230GB!
```

### Storage Efficiency

- **Typical usage**: 1.5-3x source data size for 50 snapshot slots
- **Full copies**: 50x source data size
- **Savings**: 93-95% reduction in storage requirements

### rsync Synchronization

Each backup point is synced with rsync and `--delete`. The command snapback
builds looks like:

```bash
rsync -a -v --delete [local-mode filters] [global filters] [per-source filters] \
      [RSYNC_PARAMS] SOURCE/ TARGET/
```

- Copies only changed files; unchanged files stay shared via the hard-linked slot
- Removes files from the snapshot that were deleted from the source
- Preserves permissions, timestamps, symlinks
- Applies `.gitignore` + `.git`/snapshot-dir/config exclusions in project-local mode
- Applies global `exclude`/`include`/`exclude_file` directives plus per-source
  filters from `backup <source> <dest> exclude=... rsync_args=...`
- Attempts a failed transfer up to `retries` times (default: 1 attempt), waiting `retry_wait` seconds between attempts

**Destination layout**: each source is stored under its own name
(`<snapshot>/<source-basename>/`). Use `backup <source> <dest>` when two sources
share a basename or when you want a custom path such as `host/path/`.

### Snapshot Limits

- **Default snapshots**: 50 slots total (24h + 8d + 5w + 13m), configurable via `retain`
- **Time coverage**: ~1 year of history with the defaults
- **Tested scale**: ~100,000 files, ~100GB datasets
- **Directory structure**: All snapshots in `$TARGETBASE`

## Python Implementation

snapback 2.0 is a complete rewrite in Python 3.10+, replacing the original Bash implementation while maintaining 100% command compatibility and functional behavior. Existing `DIRS`/`TARGETBASE`/`RSYNC_PARAMS` configurations keep working; the rsnapshot-style directives below are additive.

### Architecture

The Python implementation consists of ten core modules in `src/snapback/`:

- **cli.py** (625 lines) - Command-line interface with argparse
  - Modern subcommand-based CLI (like git, docker)
  - Entry points for `snapback`, `snapls`, `snapdiff` commands
  - Comprehensive help text and error messages

- **config.py** - Configuration management
  - Loads and validates `~/.snapshotrc` or custom config paths
  - Bash-style variables (`DIRS`, `TARGETBASE`, `RSYNC_PARAMS`) and
    rsnapshot-style directives (`retain`, `backup`, `exclude`, `lockfile`, …)
  - Environment variable support (`$SNAPSHOTRC`), `include_conf`, sample generation

- **backup.py** - Backup operations
  - rsync orchestration for any configured interval, sync_first staging,
    link_dest and remote (ssh) points
  - Backup points with explicit destinations and per-source filters
  - Hooks: `cmd_preexec`/`cmd_postexec`, `backup_exec`, `backup_script`
  - Retries, failure tracking and non-zero exit propagation
  - Dry-run mode support

- **snapshot.py** - Snapshot management
  - Generic interval rotation (`retain <name> <count>`), lazy deletion
  - Hard-link copies via `cp -al` with symlink-preserving Python fallback
  - Snapshot listing and validation

- **lock.py** - PID lockfile with stale-lock detection

- **log.py** - Logger with verbosity levels (`-v/-V/-D`), quiet mode and an
  optional `logfile`

- **report.py** - Inode-aware disk usage (`du`) and snapshot change reports
  (`report`)

- **recovery.py** - Recovery and tagging
  - Full recovery (`recover`) and selective recovery (`undel`)
  - Snapshot tagging for preservation
  - Path deletion from snapshots, destination-aware mapping

- **diff.py** - File comparison utilities
  - Integration with vimdiff, meld, or other diff tools
  - Text-based diff output
  - Multi-snapshot file history

- **utils.py** - Utility functions
  - Path handling and validation
  - Error handling and logging
  - Common helper functions

### Benefits of Python Implementation

1. **Better Error Handling**: Clear, informative error messages with proper exception handling
2. **Comprehensive Testing**: 439 tests with pytest, including real-binary integration tests
3. **Modern Packaging**: Installable via pip/uv with proper dependency management
4. **Type Safety**: Python type hints throughout codebase for better IDE support
5. **Maintainability**: Modular code structure with clear separation of concerns
6. **Documentation**: Comprehensive docstrings and inline documentation
7. **Cross-Platform**: Better Windows support (via WSL) compared to Bash

### Testing

The test suite includes 439 tests (unit + integration) covering:

- Configuration loading, directives, validation and `configtest`
- `sync_first` staging, promotion and failure handling
- Backup operations, retries, filters and destination mapping
- Generic interval rotation, promotion order and lazy deletes
- Lockfile acquisition, stale detection and CLI integration
- Hard-link copies with symlink preservation and `cp -al` fallback
- Recovery operations (full and selective), tags and deletion
- Edge cases, error conditions and exit codes
- Command-line interface, verbosity flags and JSON outputs
- Remote/SSH command building and end-to-end backup via a local ssh shim
- rsnapshot configuration compatibility
- `du` / `report` accounting and change detection

Run tests with:

```bash
# Install development dependencies
uv pip install -e ".[dev]"

# Run all tests
pytest tests/ -v

# Run only the integration tests (real rsync/cp binaries)
pytest -m integration tests/integration -v
make test-integration

# Run with coverage
pytest tests/ --cov=src/snapback --cov-report=html
```

The integration lane (`tests/integration/`, marked `integration`) runs the real
`rsync`/`cp` binaries and covers end-to-end flows that mocks cannot: `link_dest`
with a single existing snapshot, an unreachable remote host keeping the last
good snapshot, `sync_first` sync/rotate ordering with failure injection,
lazy-delete ordering, exclude/include precedence, and `cp -al` vs the Python
fallback equivalence for symlinks and hard links. Individual tests skip when
`rsync` is unavailable.

### Development Setup

To contribute or modify snapback:

```bash
# Clone repository
git clone https://github.com/meirm/snapback.git
cd snapback

# Install in development mode with all dependencies
uv pip install -e ".[dev]"

# Run tests
pytest tests/

# Run linting
ruff check src/ tests/

# Run type checking
mypy src/
```

### Version 2.0 Changes

Version 2.0.0 represents a major milestone with breaking changes in CLI syntax:

**Old Bash Syntax**:
```bash
./snapback --init
./snapback --hourly
./snapback --recover hour-1
```

**New Python Syntax**:
```bash
snapback init
snapback hourly
snapback recover hour-1
```

**Functional Compatibility**:
- Same configuration file format (`~/.snapshotrc`)
- Same snapshot directory structure
- Same rotation logic and retention policies
- Same rsync integration and hard link behavior
- Same recovery mechanisms

The only breaking change is command syntax (flags → subcommands), which provides better UX following modern CLI conventions.

### Version 2.2 Additions

Version 2.2.0 closes the feature gap with rsnapshot while keeping snapback's
unique restore/project-local features. All changes are additive; existing
`DIRS`/`TARGETBASE`/`RSYNC_PARAMS` configurations keep working.

- **Generic retention intervals**: `retain <name> <count>` (ordered, custom
  names via `snapback run <name>`); rotation rewritten to one ordered list with
  move-based promotion and no duplicate promotions.
- **Locking**: lockfile with PID + stale detection (`lockfile`,
  `stop_on_stale_lockfile`) on all mutating commands.
- **Lazy deletes**: `use_lazy_deletes 1` keeps the oldest slot until the backup
  succeeds and sweeps stale leftovers on the next good run.
- **Hooks**: `cmd_preexec`, `cmd_postexec`, `stop_on_postexec_error`,
  `backup_exec`, `backup_script` (optional/required); disabled in local mode
  unless `allow_local_hooks 1`.
- **Decoupled sync**: `sync_first 1` + `snapback sync [dest]`, staging in
  `.sync` with atomic promotion to the lowest slot.
- **Remote/SSH**: `backup user@host:/path dest/`, `cmd_ssh`, `ssh_args`,
  `one_fs` (`-x`), `--numeric-ids` on every rsync; restore stays local-only.
- **`link_dest 1`**: rsync `--link-dest` builds the lowest slot (and `.sync`
  staging via `.sync.new`).
- **rsnapshot config compatibility**: `snapshot_root`, `rsync_short_args`,
  `rsync_long_args`, `snapshot_root`, continuation lines, comma-separated
  backup options, `verbose`/`loglevel`, ignored `cmd_rm`/`cmd_logger`/`cmd_du`,
  explicit rejection of `linux_lvm_*`, typo suggestions.
- **Operations**: `snapback configtest` (and `--json`), `logfile`, rsync
  retries (`retries`/`retry_wait`), `snapback du`, `snapback report`,
  `snapback diff-snapshots`, global `-v/-V/-D/-q` flags.
- **Testing**: 439 tests including an `integration` lane running real
  `rsync`/`cp` on Linux and macOS CI.

### Version 2.2.1 Fixes

Data-safety and diagnostics release (see `release_notes_v2.2.1.md` and
`docs/rsnapshot-open-pr-triage.md`):

- **`link_dest 1` is now the default** (rsnapshot #344): avoids GNU rsync
  propagating metadata-only changes into older snapshots through shared inodes.
  Set `link_dest 0` for the old `cp -al` behaviour (`configtest` warns).
- **Atomic `snapback sync`** (rsnapshot #42): all modes stage in `.sync.new` and
  swap on success; a failed sync keeps the previous `.sync` and `hourly` refuses
  to rotate without a completed sync.
- **Rotation guard** (rsnapshot #141): higher intervals skip rotation with a
  warning when the previous interval's oldest slot is missing/empty; opt out
  with `rotate_empty_intervals 1`.
- **Diagnostics & hard-link handling** (rsnapshot #377/#350/#316): rsync and
  script/recovery failures include captured stderr/stdout; hard-link copy
  failures are caught cleanly; `configtest`/`init` probe `TARGETBASE` for
  writability, hard-link support and case sensitivity; new `cmd_cp copy` allows
  full copies on filesystems without hard links.

### Version 2.3.0 Additions

Completes the rsnapshot triage plan (see `release_notes_v2.3.0.md`):

- **Quoted per-point options** (rsnapshot #327): `rsync_args=--exclude="foo bar"`
  and `+rsync_long_args="--rsync-path=sudo rsync"` keep quoted spaces as one
  rsync argument; repeated keys accumulate; commas split only outside quotes.
- **`include_conf` overrides & directories** (rsnapshot #330, PR #151): later
  `retain` overrides earlier counts (noted by `configtest`); `include_conf` can
  point at a directory of drop-in files parsed in sorted order.
- **`filter_file <path>`** (rsnapshot PR #16): rsync `--filter=merge <path>`.
- **`postexec_after_lazy_delete 1`** (rsnapshot #99): run `cmd_postexec` after
  lazy-delete cleanup and after the sync swap.
- **Stream logfiles** (rsnapshot #324): `logfile /dev/stdout`, `/dev/stderr`
  and `-` print once without duplicate/timestamped mirroring.
- **Path normalisation** (rsnapshot #333): trailing slashes stripped from
  `TARGETBASE`; quoted `ssh_args` regression coverage (#258).
- **Testing**: 439 tests (431 unit + 8 real-binary integration).

## Container Testing

snapback includes comprehensive container-based testing infrastructure using **Podman** (recommended) or Docker. This allows you to test snapback in isolated environments with extreme scenarios including large files (>1GB), high file counts (>100k), and stress testing.

### Quick Start with Containers

**Using Podman (recommended):**
```bash
# Build the image
make podman-build

# Run tests
make podman-test

# Run extreme scenarios
make podman-test-extreme
```

**Using Docker:**
```bash
# Build the image
make docker-build

# Run tests
make docker-test

# Run extreme scenarios
make docker-test-extreme
```

**Auto-detect container runtime:**
```bash
# Automatically uses podman if available, falls back to docker
make container-build
make container-test
```

### Available Test Scenarios

The test suite includes 10 extreme scenarios:

1. **Large Single File Backup** (>1GB files)
2. **High File Count** (>100k small files)
3. **Deep Directory Nesting** (>50 levels)
4. **Rapid Backup Cycles** (24 hourly snapshots in minutes)
5. **Full Rotation Cycle** (hourly → daily → weekly → monthly)
6. **Disk Space Constraints**
7. **Permission Edge Cases**
8. **Corruption Recovery**
9. **Hard Link Verification**
10. **rsync Parameter Edge Cases**

### Container Testing Documentation

For comprehensive container testing documentation including:
- Detailed Podman and Docker instructions
- All test scenario descriptions
- Performance benchmarking guide
- CI/CD integration examples
- Troubleshooting guide

See **[DOCKER_TESTING.md](DOCKER_TESTING.md)** for complete documentation.

### Makefile Commands

```bash
# Container building
make container-build        # Auto-detect runtime
make docker-build          # Use Docker
make podman-build          # Use Podman

# Running tests
make container-test        # Quick test (auto-detect)
make docker-test           # Quick test (Docker)
make podman-test           # Quick test (Podman)
make docker-test-extreme   # Extreme scenarios (Docker)
make podman-test-extreme   # Extreme scenarios (Podman)

# Interactive shell
make docker-shell          # Enter Docker container
make podman-shell          # Enter Podman container

# Benchmarking
make docker-bench          # Performance benchmarks

# Cleanup
make docker-clean          # Clean Docker resources
make podman-clean          # Clean Podman resources
```

## Troubleshooting

### Config file not found

**Error**: `Configuration file not found: ~/.snapshotrc`

**Solution**: Create the configuration file:
```bash
snapback sampleconfig > ~/.snapshotrc
nano ~/.snapshotrc  # Edit DIRS and TARGETBASE
```

### Configuration errors

**Error**: `Error in configuration: ...` (unknown directive, invalid `retain`,
destination collision, dangerous `TARGETBASE`, …)

**Solutions**:
- Validate the file directly:
  ```bash
  snapback --config ~/.snapshotrc configtest
  ```
- Check `retain <name> <count>`: names may contain letters, digits and
  underscores only, and the count must be at least 1.
- If two sources share a directory name, give them explicit destinations:
  `backup /a/data a-data` and `backup /b/data b-data`.
- Unknown directive lines are rejected on purpose so typos do not get silently
  ignored; remove or fix the offending line.

### Another instance is already running

**Error**: `Another snapback instance is already running (pid 1234, lock ...)`

**Solutions**:
- A previous run (usually a slow backup) is still in progress — wait for it to
  finish.
- Verify the PID with `ps -p 1234`. If it is a stale lock from a killed process,
  the next run removes it automatically unless `stop_on_stale_lockfile 1` is set.
- If `stop_on_stale_lockfile 1` is enabled, remove the lockfile manually once you
  have confirmed no snapback process is running.
- `lockfile none` disables locking, but overlapping rotations/backups are then
  possible — prefer fixing the cause.

### Permission denied errors

**Error**: `Permission denied` when creating snapshots

**Solutions**:
- Ensure write access to `$TARGETBASE` directory:
  ```bash
  mkdir -p ~/.Snapshots
  chmod 755 ~/.Snapshots
  ```
- If backing up system directories, run with sudo:
  ```bash
  sudo snapback hourly
  ```
- Check source directory permissions

### Disk space issues

**Error**: `No space left on device`

**Solutions**:
- Check available disk space:
  ```bash
  df -h $TARGETBASE
  ```
- Review and tighten `RSYNC_PARAMS` filters:
  ```bash
  RSYNC_PARAMS="--max-size=10m --exclude=*.iso --exclude=node_modules"
  ```
- Delete old tagged snapshots you no longer need
- Move `TARGETBASE` to a larger disk

### Cron backups not running

**Problem**: Backups aren't happening automatically

**Solutions**:
- Verify cron service is running:
  ```bash
  systemctl status cron    # Linux
  ```
- Check crontab syntax:
  ```bash
  crontab -l
  ```
- Use absolute paths in crontab:
  ```bash
  0 * * * * /usr/local/bin/snapback hourly
  ```
- Check cron logs:
  ```bash
  grep CRON /var/log/syslog    # Linux
  grep cron /var/log/system.log # macOS
  ```
- Test manually to verify configuration:
  ```bash
  /usr/local/bin/snapback hourly
  ```

### Recovery not working

**Error**: Files not restored as expected

**Solutions**:
- Verify snapshot exists:
  ```bash
  ls -la ~/.Snapshots/hour-1/
  ```
- Check path syntax in recovery command:
  ```bash
  snapback recover hour-1  # Correct
  snapback recover ~/.Snapshots/hour-1  # Wrong
  ```
- For selective recovery, use `undel` instead of `recover`
- Verify source directories in `~/.snapshotrc` match recovery target

### rsync errors

**Error**: `rsync: command not found` or rsync version issues

**Solutions**:
- Install rsync:
  ```bash
  # Ubuntu/Debian
  sudo apt-get install rsync

  # macOS
  brew install rsync

  # RHEL/CentOS
  sudo yum install rsync
  ```
- Verify version is 3.0+:
  ```bash
  rsync --version
  ```

### Debugging tips

- Use `--dry-run` to test without modifying files:
  ```bash
  snapback --dry-run hourly
  ```
- Run commands manually to see full output:
  ```bash
  snapback hourly
  # (don't redirect to /dev/null)
  ```
- Check snapshot directory structure:
  ```bash
  tree -L 1 ~/.Snapshots/
  ```
- Verify hard links are working:
  ```bash
  # Same inode number means hard link
  ls -li ~/.Snapshots/hour-0/path/to/file
  ls -li ~/.Snapshots/hour-1/path/to/file
  ```

## Limitations

Be aware of these current limitations:

- **Manual crontab setup required**: No automated installation of cron jobs
- **No built-in snapshot verification**: No integrity checking or corruption detection
- **No GUI or interactive recovery browsing**: Command-line only
- **Restore is local-only**: `recover`/`undel` skip remote/SSH points (restore them manually with rsync/scp)
- **No LVM snapshot support**: `linux_lvm_*` directives from rsnapshot configs are rejected with a clear message
- **No bandwidth throttling UI**: rsync runs at full speed unless you pass `--bwlimit=…` via `RSYNC_PARAMS` or a backup point's `rsync_args`
- **No email notifications**: No built-in alerts for failures or completion
- **Tested scale**: Validated with ~100,000 files and ~100GB datasets
- **No incremental file-level tracking**: Entire files are updated, not byte-level deltas
- **No encryption**: Snapshots stored in plain text (use encrypted filesystem if needed)
- **No compression**: Files stored as-is (use filesystem compression if needed)
- **Git branch switching reduces space efficiency**: When git uses delete-and-replace strategy during branch switches, hard links between snapshots are broken, increasing disk usage. Functionality remains intact—snapshots accurately preserve state—but space efficiency may reduce from ~1.5-3x to ~2-3x source size with frequent branch switching. This is expected behavior, not a bug. See [Git Branch Switching and Hard Links](#git-branch-switching-and-hard-links) for details and mitigation strategies.

## Best Practices

### Testing and Validation

- **Test recovery procedures regularly**: Verify you can actually restore files
- **Use `--dry-run` before production**: Test configuration changes safely
- **Verify first backup**: Check that hour-0 contains expected files
- **Test selective recovery**: Practice using `--undel` before you need it urgently

### Tagging and Safety

- **Tag before major changes**: Use `--tag` before system upgrades, migrations, or risky operations
- **Create pre-deployment snapshots**: Tag before deploying new code or configurations
- **Document tags**: Use descriptive tag names (`pre-upgrade-v2.0`, `before-refactor`, etc.)

### Monitoring and Maintenance

- **Monitor disk space regularly**: Set up alerts when disk usage exceeds 80%
- **Review backup logs**: Check for rsync errors or failures
- **Validate snapshot integrity**: Periodically verify files can be accessed
- **Clean up old tags**: Remove obsolete tagged snapshots to free space

### Configuration

- **Keep config backed up separately**: Store `~/.snapshotrc` outside the backup system
- **Document custom rsync filters**: Comment your `RSYNC_PARAMS` for future reference
- **Test rsync filters**: Use `--dry-run` to verify exclusions work as expected
- **Start with generous filters**: Begin with large `--max-size`, then tighten if needed

### Security

- **Protect snapshot directory**: Ensure proper permissions on `$TARGETBASE`
- **Use encrypted filesystems**: If backing up sensitive data, encrypt the target disk
- **Limit access**: Restrict who can run recovery commands
- **Audit regularly**: Review what's being backed up to avoid sensitive data leaks

### Performance

- **Schedule backups during low activity**: Run hourly backups during non-peak hours if possible
- **Use SSD for snapshots**: Faster disk I/O improves backup and recovery performance
- **Monitor rsync performance**: Adjust filters if backups take too long
- **Consider separate disks**: Store snapshots on a different physical disk than source data

## License

snapback is licensed under the **GNU General Public License v2.0 (GPLv2)**.

See the [LICENSE](LICENSE) file for full license text.

This program is free software; you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

## Contributing

Contributions are welcome! Whether it's bug reports, feature requests, documentation improvements, or code contributions, your help is appreciated.

### How to Contribute

1. **Report bugs**: Open an issue describing the problem, steps to reproduce, and your environment
2. **Request features**: Open an issue explaining the feature and use case
3. **Submit pull requests**: Fork the repository, create a feature branch, and submit a PR
4. **Improve documentation**: Fix typos, clarify instructions, add examples

### Development

When contributing code:

```bash
# 1. Fork and clone the repository
git clone https://github.com/yourusername/snapback.git
cd snapback

# 2. Install development dependencies
uv pip install -e ".[dev]"

# 3. Run tests before making changes
pytest tests/ -v

# 4. Make your changes
# ... edit code ...

# 5. Run linting and tests
ruff check src/ tests/
pytest tests/ -v

# 6. Update documentation as needed
# ... edit README.md, docstrings, etc. ...

# 7. Commit and push
git add .
git commit -m "Your descriptive commit message"
git push origin your-feature-branch
```

**Code Style Guidelines**:
- Follow Python PEP 8 style guide
- Use type hints throughout code
- Write comprehensive docstrings for all functions and classes
- Maintain test coverage above 90%
- Test with `--dry-run` before committing backup operation changes
- Test on multiple platforms if possible (Linux, macOS, BSD)

### Support

- **Issues**: Open a GitHub issue for bugs or feature requests
- **Discussions**: Use GitHub Discussions for questions or general discussion
- **Security**: For security vulnerabilities, please email privately (do not open public issues)

---

**Made with ❤️ for reliable, transparent backups**
