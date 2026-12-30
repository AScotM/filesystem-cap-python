# filesystem-cap-python

**Version:** 2.0.0  
**License:** GNU General Public License v3.0

A lightweight, dependency-free Linux filesystem capacity and inode monitoring
utility. Designed for interactive terminal use, shell scripts, and automated
infrastructure checks.

It reads real filesystem metrics from the current mount namespace using
`/proc/self/mounts` and Python's `os.statvfs()`. No root privileges are required
for mounts accessible to the invoking user.

## Requirements

- Linux with procfs mounted
- Python 3.8 or newer
- No third-party Python packages

## Usage

Run from the project directory:

```bash
python3 main.py
python3 main.py --help
python3 main.py --version
```

Examples:

```bash
# Filesystems with the highest block utilization first
python3 main.py --sort usage

# Include pseudo-filesystems and RAM-backed mounts
python3 main.py --all

# Highest inode utilization first, with exact byte counts
python3 main.py --sort inodes --bytes

# JSON for automation
python3 main.py --format json

# CSV for further analysis
python3 main.py --format csv > capacity.csv

# Check using custom thresholds
python3 main.py --check --warn 75 --crit 90

# Include every type except explicitly listed types
python3 main.py --all --exclude proc,sysfs,tmpfs,devtmpfs

# Disable terminal colors
python3 main.py --no-color
```

## Options

| Option | Purpose |
| --- | --- |
| `-a, --all` | Include all filesystem types unless explicitly excluded |
| `-b, --bytes` | Display exact bytes in the table |
| `-o, --format` | Output as table, JSON, or CSV |
| `-s, --sort` | Sort by mount, usage, size, free, or inodes |
| `-x, --exclude TYPES` | Replace the default exclusion list (comma-separated, exact filesystem types) |
| `-w, --warn` | Warning threshold (default 70%) |
| `-c, --crit` | Critical threshold (default 90%) |
| `--check` | Enable warning and critical exit codes |
| `--no-color` | Disable table colors |
| `-v, --verbose` | Print diagnostic information to stderr |
| `--version` | Print the version |

Numeric sorts are descending, with unavailable measurements last. Thresholds
must be finite values satisfying `0 <= warn < crit <= 100`. They apply to both
block utilization and inode utilization.

By default, the tool excludes common pseudo-filesystems and RAM-backed types,
including tmpfs, proc, sysfs, cgroup2, devtmpfs, and devpts. Explicit
`--exclude` replaces that list even if `--all` is used. Filtering uses exact
type names; for example, `nfs` does not match `nfs4`.

Colors appear only in interactive terminals unless disabled by `--no-color`,
the `NO_COLOR` environment variable, or `TERM=dumb`.

## Understanding the metrics

| Field | Meaning |
| --- | --- |
| Total | Filesystem capacity in bytes |
| Used | Allocated blocks in bytes |
| Avail / Free | Space available to unprivileged processes in bytes |
| Reserved | Free space not available to unprivileged processes |
| Use% | Used / (used + available) |
| Inode% | Used inodes / total inodes |
| Status | Highest observed block or inode threshold |

Byte counts are derived from the filesystem's fragment size and block counts.
Allocated space is calculated using all free blocks; available space uses the
unprivileged free-block count. Reserved space is the difference between the two
free-block counts, so the byte accounting satisfies:

```text
Total = Used + Avail + Reserved
```

The utilization formula follows the convention used by `df` before integer
rounding. The reserved field includes any space the filesystem reports as free
but unavailable; it does not necessarily mean a fixed administrator reserve.

Inode totals are taken from the filesystem's inode statistics. Filesystems that
do not report a positive inode total have unavailable inode metrics. Zero
usable block capacity likewise has unavailable block utilization.

An unavailable percentage is displayed as `-` in the table, `null` in JSON,
and an empty field in CSV. Status is UNKNOWN when neither metric is available.
Bind mounts and multiple views of a filesystem can share identical capacity
figures; rows describe individual mounts, not distinct physical disks. Mount
entries are never summed.

## Automation

Without `--check`, a successful scan exits with 0 irrespective of utilization.
With `--check`, the result reflects the highest observed utilization status.

| Exit code | Meaning |
| --- | --- |
| 0 | Scan successful; with check mode, at least one measurable filesystem and no threshold violations |
| 1 | Warning threshold reached (check mode) |
| 2 | Critical threshold reached (check mode) |
| 3 | Invalid command arguments, mount table failure, incomplete scan, or no measurable filesystem in check mode |
| 130 | Interrupted with Ctrl+C |

A failed `statvfs()` operation produces a diagnostic on stderr and a partial
report. Exit code 3 takes precedence over utilization results so lost
visibility is never silently treated as a successful check. All JSON and CSV
diagnostics stay on stderr.

For example, an Ansible task can distinguish threshold findings from scan
failures:

```yaml
- name: Inspect filesystem capacity
  ansible.builtin.command:
    argv:
      - python3
      - /opt/filesystem-cap-python/main.py
      - --check
      - --format
      - json
  register: capacity
  changed_when: false
  failed_when: capacity.rc not in [0, 1, 2]
```

Here, warning and critical results are intentionally retained in
`capacity.rc` for subsequent reporting or alerting.

## Development

```bash
python3 -m unittest discover -s tests -v
```

Tests use synthetic mount tables and statvfs data to cover mount escapes,
filesystem filters, reserved blocks, inode exhaustion, sorting, output and
threshold checks. The code uses only the Python standard library.

## Limitations

This tool reports the mount namespace of the running process, not other
containers or guests. Filesystems can provide approximate, dynamic or shared
capacity metrics (particularly copy-on-write and network filesystems).
A scan is a snapshot, and mounts or utilization can change while it runs.
A slow or unreachable network filesystem can delay a synchronous statvfs call;
exclude its filesystem type if necessary.

## Changes in 2.0.0

- Corrected reserved-block accounting and df-style utilization.
- Added inode monitoring and status classification.
- Fixed --all and switched to exact filesystem-type filtering.
- Decoded escaped mount entries and protected terminal output from control characters.
- Retained JSON's original fields and CSV's original seven columns, with new
  reserved-space, inode and status fields appended to CSV.
- Added validation, automation exit codes, terminal-aware colors and tests.

The original GPLv3 license is retained in LICENSE.
