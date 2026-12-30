import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import main


def sample_stat(**changes):
    values = {
        "f_bsize": 4096, "f_frsize": 1024, "f_blocks": 1000,
        "f_bfree": 300, "f_bavail": 250, "f_files": 200,
        "f_ffree": 100, "f_favail": 100, "f_flag": 0, "f_namemax": 255,
    }
    values.update(changes)
    return os.statvfs_result(tuple(values[key] for key in values))


def sample_fs(**changes):
    fs = main.filesystem_stats(
        main.Mount("/dev/test", "/mnt/test", "ext4"), sample_stat(), 70, 90)
    return replace(fs, **changes)


class MountTests(unittest.TestCase):
    def test_decoding_is_single_pass(self):
        self.assertEqual(main.decode_mount_field(r"/a\040b\011c\012d\134e"),
                         "/a b\tc\nd\\e")
        self.assertEqual(main.decode_mount_field(r"\134040"), r"\040")

    def test_read_mount_table(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mounts"
            path.write_text("/dev/test /mnt/my\\040disk ext4 rw 0 0\n"
                            "tmpfs /run tmpfs rw 0 0\n")
            mounts = main.read_mounts(path)
        self.assertEqual(mounts[0], main.Mount("/dev/test", "/mnt/my disk", "ext4"))
        self.assertEqual(mounts[1].type, "tmpfs")

    def test_default_and_all_exclusions(self):
        self.assertIn("tmpfs", main.exclusion_types(main.parse_arguments([])))
        self.assertIn("cgroup2", main.exclusion_types(main.parse_arguments([])))
        self.assertEqual(main.exclusion_types(main.parse_arguments(["--all"])), set())

    def test_explicit_exclusions_replace_defaults(self):
        args = main.parse_arguments(["--all", "--exclude", "tmpfs, proc,"])
        self.assertEqual(main.exclusion_types(args), {"tmpfs", "proc"})
        args = main.parse_arguments(["--exclude", "nfs"])
        self.assertEqual(main.exclusion_types(args), {"nfs"})

    def test_collect_uses_exact_filesystem_types(self):
        mounts = [main.Mount("a", "/a", "nfs"),
                  main.Mount("b", "/b", "nfs4")]
        with patch("main.os.statvfs", return_value=sample_stat()) as stat:
            results, failures = main.collect(mounts, {"nfs"}, 70, 90)
        stat.assert_called_once_with("/b")
        self.assertEqual(failures, 0)
        self.assertEqual([fs.type for fs in results], ["nfs4"])

    def test_collect_reports_stat_failures_and_continues(self):
        mounts = [main.Mount("a", "/a", "ext4"), main.Mount("b", "/b", "xfs")]
        with patch("main.os.statvfs", side_effect=[OSError("unavailable"), sample_stat()]):
            with self.assertLogs("filesystem-cap", level="WARNING"):
                results, failures = main.collect(mounts, set(), 70, 90)
        self.assertEqual(failures, 1)
        self.assertEqual(results[0].mount, "/b")


class CapacityTests(unittest.TestCase):
    def test_reserved_blocks_and_df_usage(self):
        fs = sample_fs()
        self.assertEqual(fs.total, 1000 * 1024)
        self.assertEqual(fs.used, 700 * 1024)
        self.assertEqual(fs.free, 250 * 1024)
        self.assertEqual(fs.reserved, 50 * 1024)
        self.assertEqual(fs.total, fs.used + fs.free + fs.reserved)
        self.assertAlmostEqual(fs.usage, 700 / 950 * 100)
        self.assertEqual(fs.status, "WARNING")

    def test_inode_threshold_sets_status(self):
        fs = main.filesystem_stats(
            main.Mount("a", "/a", "xfs"),
            sample_stat(f_bfree=950, f_bavail=950, f_ffree=10), 70, 90)
        self.assertEqual(fs.inode_total, 200)
        self.assertEqual(fs.inode_used, 190)
        self.assertEqual(fs.inode_free, 10)
        self.assertEqual(fs.inode_usage, 95)
        self.assertEqual(fs.status, "CRITICAL")

    def test_no_capacity_or_inodes(self):
        fs = main.filesystem_stats(
            main.Mount("proc", "/proc", "proc"),
            sample_stat(f_blocks=0, f_bfree=0, f_bavail=0, f_files=0, f_ffree=0),
            70, 90)
        self.assertIsNone(fs.usage)
        self.assertIsNone(fs.inode_total)
        self.assertIsNone(fs.inode_usage)
        self.assertEqual(fs.status, "UNKNOWN")

    def test_fragment_size_fallback(self):
        fs = main.filesystem_stats(main.Mount("a", "/", "ext4"),
                                   sample_stat(f_frsize=0), 70, 90)
        self.assertEqual(fs.total, 1000 * 4096)

    def test_zero_available_full_usage(self):
        fs = main.filesystem_stats(main.Mount("a", "/", "ext4"),
                                   sample_stat(f_bavail=0), 70, 90)
        self.assertEqual(fs.usage, 100)
        self.assertEqual(fs.status, "CRITICAL")

    def test_threshold_boundaries(self):
        self.assertEqual(main.capacity_status(70, None, 70, 90), "WARNING")
        self.assertEqual(main.capacity_status(90, None, 70, 90), "CRITICAL")
        self.assertEqual(main.capacity_status(69.99, None, 70, 90), "OK")


class OutputTests(unittest.TestCase):
    def test_sort_numeric_unknown_last(self):
        records = [sample_fs(mount="/unknown", usage=None),
                   sample_fs(mount="/low", usage=5),
                   sample_fs(mount="/high", usage=99)]
        self.assertEqual([fs.mount for fs in main.sort_filesystems(records, "usage")],
                         ["/high", "/low", "/unknown"])

    def test_json_is_structured(self):
        output = io.StringIO()
        main.display([sample_fs()], main.parse_arguments(["-o", "json"]), output)
        data = json.loads(output.getvalue())[0]
        self.assertEqual(data["reserved"], 50 * 1024)
        self.assertEqual(data["inode_used"], 100)
        self.assertEqual(data["status"], "WARNING")

    def test_csv_quotes_and_preserves_mount(self):
        name = '/mnt/a,"b"\nc'
        output = io.StringIO()
        main.display([sample_fs(mount=name)], main.parse_arguments(["-o", "csv"]), output)
        data = list(csv.DictReader(io.StringIO(output.getvalue())))[0]
        self.assertEqual(data["Mount"], name)
        self.assertEqual(data["Reserved"], str(50 * 1024))
        self.assertEqual(data["Status"], "WARNING")

    def test_empty_json(self):
        output = io.StringIO()
        main.display([], main.parse_arguments(["-o", "json"]), output)
        self.assertEqual(json.loads(output.getvalue()), [])

    def test_non_interactive_table_has_no_ansi_escape(self):
        output = io.StringIO()
        main.display([sample_fs(mount="/a\x1b\nb")], main.parse_arguments([]), output)
        self.assertNotIn("\x1b", output.getvalue())
        self.assertIn(r"/a\x1b\nb", output.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 2)

    def test_byte_formatting(self):
        self.assertEqual(main.format_bytes(1023, False), "1023 B")
        self.assertEqual(main.format_bytes(1024, False), "1.0 KiB")
        self.assertEqual(main.format_bytes(1024, True), "1024")


class CliTests(unittest.TestCase):
    def test_validation(self):
        for arguments in (["--warn", "nan"], ["--crit", "101"], ["--warn", "95"],
                          ["--warn", "-1"], ["--crit", "70"]):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    main.parse_arguments(arguments)
                self.assertEqual(exc.exception.code, 3)

    def test_exit_codes(self):
        for status, expected in (("OK", 0), ("WARNING", 1), ("CRITICAL", 2),
                                 ("UNKNOWN", 3)):
            self.assertEqual(main.result_code([sample_fs(status=status)], 0, True), expected)
        self.assertEqual(main.result_code([sample_fs(status="CRITICAL")], 0, False), 0)
        self.assertEqual(main.result_code([sample_fs(status="CRITICAL")], 1, True), 3)
        self.assertEqual(main.result_code([], 0, True), 3)
        self.assertEqual(main.result_code([], 0, False), 0)


if __name__ == "__main__":
    unittest.main()
