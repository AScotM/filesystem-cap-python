#!/usr/bin/env python3

import os
import sys
import json
import math
import signal
import argparse
import logging
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, asdict
from datetime import datetime
import time


@dataclass
class FS:
    device: str
    mount: str
    type: str
    total: int
    free: int
    used: int
    usage: float


class ColorScheme:
    LOW = "\033[32m"
    MEDIUM = "\033[33m"
    HIGH = "\033[31m"
    CRITICAL = "\033[31;1m"
    RESET = "\033[0m"

    @classmethod
    def for_usage(cls, usage: float, warn: float, crit: float, no_color: bool) -> Tuple[str, str]:
        if no_color:
            return "", ""
        
        if usage >= crit:
            return cls.CRITICAL, cls.RESET
        elif usage >= warn:
            return cls.HIGH, cls.RESET
        elif usage >= 50:
            return cls.MEDIUM, cls.RESET
        else:
            return cls.LOW, cls.RESET


class Config:
    def __init__(self, args):
        self.show_all = args.all
        self.human_readable = not args.bytes
        self.output_format = args.format
        self.sort_by = args.sort
        self.exclude_types = args.exclude.split(',') if args.exclude else []
        self.warn_threshold = args.warn
        self.crit_threshold = args.crit
        self.no_color = args.no_color
        self.verbose = args.verbose


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Disk space monitoring tool for Linux')
    
    parser.add_argument('-a', '--all', action='store_true', default=False,
                       help='Show all filesystems')
    parser.add_argument('-b', '--bytes', action='store_true', default=False,
                       help='Show sizes in bytes')
    parser.add_argument('-o', '--format', choices=['table', 'json', 'csv'],
                       default='table', help='Output format')
    parser.add_argument('-s', '--sort', choices=['mount', 'usage', 'size'],
                       default='mount', help='Sort by')
    parser.add_argument('-x', '--exclude', default='proc,sysfs,devtmpfs,tmpfs,cgroup,devpts',
                       help='Exclude filesystem types')
    parser.add_argument('-w', '--warn', type=float, default=70.0,
                       help='Warning threshold percentage')
    parser.add_argument('-c', '--crit', type=float, default=90.0,
                       help='Critical threshold percentage')
    parser.add_argument('--no-color', action='store_true', default=False,
                       help='Disable color output')
    parser.add_argument('-v', '--verbose', action='store_true', default=False,
                       help='Verbose output')
    
    return parser.parse_args()


def setup_logging(verbose: bool) -> logging.Logger:
    level = logging.DEBUG if verbose else logging.INFO
    logger = logging.getLogger('dfmon')
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter('dfmon: %(message)s'))
    logger.addHandler(handler)
    logger.setLevel(level)
    return logger


def read_mounts() -> List[List[str]]:
    try:
        with open('/proc/mounts', 'r') as f:
            lines = f.readlines()
    except FileNotFoundError:
        sys.exit("Error: /proc/mounts not found. This tool is Linux-only.")
    
    mounts = []
    for line in lines:
        parts = line.strip().split()
        if len(parts) >= 3:
            mounts.append([parts[0], parts[1], parts[2]])
    
    return mounts


def should_include_fs(fs_type: str, exclude_types: List[str]) -> bool:
    for ex in exclude_types:
        if ex and (fs_type == ex or fs_type.startswith(ex)):
            return False
    return True


def filter_mounts(mounts: List[List[str]], exclude_types: List[str]) -> List[List[str]]:
    return [m for m in mounts if should_include_fs(m[2], exclude_types)]


def get_fs_stats(mount_point: str) -> Optional[Tuple[int, int, int]]:
    try:
        stat = os.statvfs(mount_point)
        total = stat.f_blocks * stat.f_frsize
        free = stat.f_bavail * stat.f_frsize
        used = total - free
        return total, used, free
    except (OSError, PermissionError) as e:
        return None


def analyze(mounts: List[List[str]], logger: logging.Logger, ctx: Dict) -> List[FS]:
    results = []
    last_log = time.time()
    total_mounts = len(mounts)
    
    for i, m in enumerate(mounts):
        if ctx.get('cancelled', False):
            logger.info("Analysis cancelled")
            break
        
        if time.time() - last_log > 2:
            logger.info(f"Processing {i}/{total_mounts} mounts...")
            last_log = time.time()
        
        stats = get_fs_stats(m[1])
        if stats is None:
            logger.warning(f"Cannot stat {m[1]}")
            continue
        
        total, used, free = stats
        usage = (used / total * 100) if total > 0 else 0
        
        results.append(FS(
            device=m[0],
            mount=m[1],
            type=m[2],
            total=total,
            free=free,
            used=used,
            usage=usage
        ))
    
    return results


def format_bytes(size: int, human_readable: bool) -> str:
    if not human_readable:
        return str(size)
    
    units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB', 'EiB']
    
    if size < 1024:
        return f"{size} B"
    
    exp = math.log(size) / math.log(1024)
    idx = min(int(math.floor(exp)), len(units) - 1)
    value = size / (1024 ** idx)
    
    return f"{value:.1f} {units[idx]}"


def sort_fs(fs_list: List[FS], sort_by: str) -> List[FS]:
    sort_key = sort_by.lower()
    
    if sort_key == 'mount':
        return sorted(fs_list, key=lambda x: x.mount)
    elif sort_key == 'usage':
        return sorted(fs_list, key=lambda x: x.usage, reverse=True)
    elif sort_key == 'size':
        return sorted(fs_list, key=lambda x: x.total, reverse=True)
    else:
        return sorted(fs_list, key=lambda x: x.mount)


def display_json(fs_list: List[FS]) -> None:
    data = [asdict(fs) for fs in fs_list]
    print(json.dumps(data, indent=2))


def display_csv(fs_list: List[FS]) -> None:
    print("Device,Mount,Type,Total,Used,Free,Usage")
    for fs in fs_list:
        device = fs.device.replace(',', '_')
        mount = fs.mount.replace(',', '_')
        fs_type = fs.type.replace(',', '_')
        print(f"{device},{mount},{fs_type},{fs.total},{fs.used},{fs.free},{fs.usage:.2f}")


def display_table(fs_list: List[FS], config: Config) -> None:
    header = f"{'Device':<25} {'Mount':<25} {'Type':<8} {'Total':<10} {'Used':<10} {'Free':<10} Usage"
    print(header)
    
    for fs in fs_list:
        color_start, color_end = ColorScheme.for_usage(
            fs.usage, config.warn_threshold, config.crit_threshold, config.no_color
        )
        
        total_str = format_bytes(fs.total, config.human_readable)
        used_str = format_bytes(fs.used, config.human_readable)
        free_str = format_bytes(fs.free, config.human_readable)
        
        print(f"{fs.device:<25} {fs.mount:<25} {fs.type:<8} "
              f"{total_str:<10} {used_str:<10} {free_str:<10} "
              f"{color_start}{fs.usage:.2f}%{color_end}")


def display(fs_list: List[FS], config: Config) -> None:
    if config.output_format == 'json':
        display_json(fs_list)
    elif config.output_format == 'csv':
        display_csv(fs_list)
    else:
        display_table(fs_list, config)


def signal_handler(signum, frame, ctx):
    ctx['cancelled'] = True


def main():
    args = parse_arguments()
    config = Config(args)
    logger = setup_logging(config.verbose)
    
    if not os.path.exists('/proc/mounts'):
        logger.error("Linux only: /proc/mounts not found")
        sys.exit(1)
    
    ctx = {'cancelled': False}
    signal.signal(signal.SIGINT, lambda s, f: signal_handler(s, f, ctx))
    signal.signal(signal.SIGTERM, lambda s, f: signal_handler(s, f, ctx))
    
    mounts = read_mounts()
    filtered_mounts = filter_mounts(mounts, config.exclude_types)
    
    if not filtered_mounts:
        logger.warning("No mounts found after filtering")
        sys.exit(0)
    
    fs_data = analyze(filtered_mounts, logger, ctx)
    fs_data = sort_fs(fs_data, config.sort_by)
    display(fs_data, config)


if __name__ == '__main__':
    main()
