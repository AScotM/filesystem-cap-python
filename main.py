#!/usr/bin/env python3
"""Read Linux filesystem capacity and inode utilization."""

import argparse
import csv
import json
import logging
import math
import os
import re
import sys
from dataclasses import asdict, dataclass
from typing import Optional

VERSION = "2.0.0"
MOUNTS_PATH = "/proc/self/mounts"
DEFAULT_EXCLUDES = frozenset({
    "autofs", "binfmt_misc", "bpf", "cgroup", "cgroup2", "configfs",
    "debugfs", "devpts", "devtmpfs", "efivarfs", "fusectl", "hugetlbfs",
    "mqueue", "nsfs", "proc", "pstore", "ramfs", "rpc_pipefs",
    "securityfs", "selinuxfs", "sysfs", "tmpfs", "tracefs",
})
MOUNT_ESCAPE = re.compile(r"\\(040|011|012|134)")
ESCAPED_CHARS = {"040": " ", "011": "\t", "012": "\n", "134": "\\"}
LOG = logging.getLogger("filesystem-cap")


@dataclass(frozen=True)
class Mount:
    device: str
    mount: str
    type: str


@dataclass(frozen=True)
class Filesystem:
    device: str
    mount: str
    type: str
    total: int
    used: int
    free: int
    usage: Optional[float]
    reserved: int
    inode_total: Optional[int]
    inode_used: Optional[int]
    inode_free: Optional[int]
    inode_usage: Optional[float]
    status: str


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: error: {message}\n")


def parse_arguments(argv=None):
    parser = ArgumentParser(
        description="Monitor Linux filesystem capacity and inode utilization.",
        epilog="Use --check for automation-friendly threshold exit codes.",
    )
    parser.add_argument("-a", "--all", action="store_true",
                        help="include pseudo-filesystems (unless explicitly excluded)")
    parser.add_argument("-b", "--bytes", action="store_true",
                        help="show table sizes as raw bytes")
    parser.add_argument("-o", "--format", choices=("table", "json", "csv"),
                        default="table", help="output format (default: table)")
    parser.add_argument("-s", "--sort",
                        choices=("mount", "usage", "size", "free", "inodes"),
                        default="mount", help="sort by mount or descending numeric value")
    parser.add_argument("-x", "--exclude", metavar="TYPES",
                        help="replace default exclusions with comma-separated filesystem types")
    parser.add_argument("-w", "--warn", type=float, default=70.0,
                        help="warning threshold for blocks and inodes (default: 70)")
    parser.add_argument("-c", "--crit", type=float, default=90.0,
                        help="critical threshold for blocks and inodes (default: 90)")
    parser.add_argument("--check", action="store_true",
                        help="exit 1 for warning or 2 for critical utilization")
    parser.add_argument("--no-color", action="store_true",
                        help="disable colored table output")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="show diagnostic messages on stderr")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    if not (math.isfinite(args.warn) and math.isfinite(args.crit)
            and 0 <= args.warn < args.crit <= 100):
        parser.error("thresholds must satisfy 0 <= warn < crit <= 100")
    return args


def decode_mount_field(value):
    """Decode kernel mount-table escapes in one pass."""
    return MOUNT_ESCAPE.sub(lambda match: ESCAPED_CHARS[match.group(1)], value)


def read_mounts(path=MOUNTS_PATH):
    """Read mounts visible in this process's mount namespace."""
    mounts = []
    with open(path, encoding="utf-8", errors="surrogateescape") as mount_file:
        for line in mount_file:
            fields = line.split()
            if len(fields) >= 3:
                mounts.append(Mount(*(decode_mount_field(field)
                                      for field in fields[:3])))
    return mounts


def exclusion_types(args):
    if args.exclude is not None:
        return {part.strip() for part in args.exclude.split(",") if part.strip()}
    if args.all:
        return set()
    return DEFAULT_EXCLUDES


def percentage(used, total):
    return used / total * 100 if total > 0 else None


def capacity_status(usage, inode_usage, warn, crit):
    values = [value for value in (usage, inode_usage) if value is not None]
    if not values:
        return "UNKNOWN"
    highest = max(values)
    if highest >= crit:
        return "CRITICAL"
    if highest >= warn:
        return "WARNING"
    return "OK"


def filesystem_stats(mount, stat, warn, crit):
    """Convert statvfs data into byte counts and df-style utilization."""
    block_size = stat.f_frsize or stat.f_bsize
    total = stat.f_blocks * block_size
    total_free = min(total, max(0, stat.f_bfree * block_size))
    available = min(total_free, max(0, stat.f_bavail * block_size))
    used = total - total_free
    reserved = total_free - available
    usage = percentage(used, used + available)

    # Some filesystems (including pseudo-filesystems) report no inode limit.
    if stat.f_files > 0:
        inode_total = stat.f_files
        inode_free = min(inode_total, max(0, stat.f_ffree))
        inode_used = inode_total - inode_free
        inode_usage = percentage(inode_used, inode_total)
    else:
        inode_total = inode_free = inode_used = inode_usage = None

    return Filesystem(
        device=mount.device, mount=mount.mount, type=mount.type,
        total=total, used=used, free=available, usage=usage, reserved=reserved,
        inode_total=inode_total, inode_used=inode_used, inode_free=inode_free,
        inode_usage=inode_usage,
        status=capacity_status(usage, inode_usage, warn, crit),
    )


def collect(mounts, exclusions, warn, crit):
    results = []
    failures = 0
    for mount in mounts:
        if mount.type in exclusions:
            LOG.debug("Excluded %r (%s)", mount.mount, mount.type)
            continue
        try:
            stats = os.statvfs(mount.mount)
        except OSError as exc:
            LOG.warning("Cannot inspect %r: %s", mount.mount, exc)
            failures += 1
            continue
        results.append(filesystem_stats(mount, stats, warn, crit))
    return results, failures


def sort_filesystems(filesystems, sort_by):
    if sort_by == "mount":
        return sorted(filesystems, key=lambda item: (item.mount, item.device))
    attribute = {
        "usage": "usage", "size": "total", "free": "free", "inodes": "inode_usage",
    }[sort_by]

    def key(item):
        value = getattr(item, attribute)
        return (value is None, -(value or 0), item.mount, item.device)

    return sorted(filesystems, key=key)


def format_bytes(size, raw):
    if raw:
        return str(size)
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB")
    value = size
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{size} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def format_percent(value):
    return "-" if value is None else f"{value:.2f}%"


def safe_table_text(value):
    """Keep control characters and undecodable bytes out of terminal output."""
    return "".join(char if char.isprintable() else repr(char)[1:-1]
                   for char in value)


def color_enabled(args, stream):
    return (not args.no_color and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") != "dumb" and stream.isatty())


def display_table(filesystems, args, stream):
    headers = ("Device", "Mount", "Type", "Total", "Used", "Avail",
               "Reserved", "Use%", "Inode%", "Status")
    rows = []
    for fs in filesystems:
        rows.append((
            safe_table_text(fs.device), safe_table_text(fs.mount),
            safe_table_text(fs.type), format_bytes(fs.total, args.bytes),
            format_bytes(fs.used, args.bytes), format_bytes(fs.free, args.bytes),
            format_bytes(fs.reserved, args.bytes), format_percent(fs.usage),
            format_percent(fs.inode_usage), fs.status,
        ))
    widths = [max(len(header), *(len(row[i]) for row in rows))
              if rows else len(header) for i, header in enumerate(headers)]

    def render(row):
        return "  ".join(value.rjust(width) if 3 <= i <= 8
                         else value.ljust(width)
                         for i, (value, width) in enumerate(zip(row, widths))).rstrip()

    print(render(headers), file=stream)
    colors = {"OK": "\033[32m", "WARNING": "\033[33m",
              "CRITICAL": "\033[1;31m", "UNKNOWN": "\033[90m"}
    use_color = color_enabled(args, stream)
    for row in rows:
        line = render(row)
        if use_color:
            line = colors[row[-1]] + line + "\033[0m"
        print(line, file=stream)


def display(filesystems, args, stream=None):
    if stream is None:
        stream = sys.stdout
    if args.format == "json":
        json.dump([asdict(fs) for fs in filesystems], stream, indent=2)
        print(file=stream)
    elif args.format == "csv":
        writer = csv.writer(stream)
        writer.writerow(("Device", "Mount", "Type", "Total", "Used", "Free",
                         "Usage", "Reserved", "InodeTotal", "InodeUsed",
                         "InodeFree", "InodeUsage", "Status"))
        for fs in filesystems:
            writer.writerow((
                fs.device, fs.mount, fs.type, fs.total, fs.used, fs.free,
                None if fs.usage is None else f"{fs.usage:.2f}", fs.reserved,
                fs.inode_total, fs.inode_used, fs.inode_free,
                None if fs.inode_usage is None else f"{fs.inode_usage:.2f}",
                fs.status,
            ))
    else:
        display_table(filesystems, args, stream)


def result_code(filesystems, failures, check):
    if failures:
        return 3
    if not check:
        return 0
    statuses = {fs.status for fs in filesystems}
    if "CRITICAL" in statuses:
        return 2
    if "WARNING" in statuses:
        return 1
    if "OK" in statuses:
        return 0
    return 3


def main(argv=None):
    args = parse_arguments(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="filesystem-cap: %(levelname)s: %(message)s",
    )
    try:
        mounts = read_mounts()
    except OSError as exc:
        LOG.error("Cannot read Linux mount table: %s", exc)
        return 3
    try:
        filesystems, failures = collect(
            mounts, exclusion_types(args), args.warn, args.crit)
        filesystems = sort_filesystems(filesystems, args.sort)
        if not filesystems:
            LOG.warning("No filesystems available after filtering")
        display(filesystems, args)
        return result_code(filesystems, failures, args.check)
    except KeyboardInterrupt:
        LOG.warning("Scan interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
