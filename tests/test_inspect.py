import os
from pathlib import Path
import shutil
from unittest.mock import patch

from .support import Sandbox


class InspectTests(Sandbox):
    def test_newest_visible_files_across_default_folders(self):
        for n in range(12):
            folder = self.home / ("Downloads", "Pictures", "Documents")[n % 3] / "nested"
            folder.mkdir(parents=True, exist_ok=True)
            file = folder / f"{n}.txt"
            file.touch()
            os.utime(file, (n, n))
        (self.downloads / ".hidden").mkdir()
        (self.downloads / ".hidden/private").touch()
        (self.downloads / ".secret").touch()
        (self.downloads / "loop").symlink_to(self.home)
        (self.downloads / "shortcut").symlink_to(self.home / "Documents/nested/11.txt")
        output = self.ame("recent")
        self.assertEqual([Path(line.split("\t")[-1]).name for line in output.splitlines()],
                         [f"{i}.txt" for i in range(11, 1, -1)])
        self.assertIn("nested/9.txt", self.ame("recent", self.downloads, "--limit", "1"))
        self.assertIn("positive", self.ame("recent", "--limit", "0", status=2))

    def test_disk_ranks_logical_bytes_and_skips_loops(self):
        from ame_toolkit.core.inspect import disk
        (self.downloads / "nested").mkdir()
        (self.downloads / "nested/.private").write_bytes(b"12345")
        (self.downloads / "nested/file").write_bytes(b"6789")
        (self.downloads / "nested/loop").symlink_to(self.home)
        (self.downloads / ".dot").write_bytes(b"123")
        (self.downloads / "empty").mkdir()
        (self.downloads / "alias").symlink_to(".dot")
        report = disk(self.downloads)
        self.assertEqual([(item.path.name, item.size) for item in report.children],
                         [("nested", 9), (".dot", 3), ("empty", 0)])
        self.assertEqual(report.total, shutil.disk_usage(self.home).total)
        self.assertEqual(disk().children, ())
        self.assertIn("available", self.ame("disk"))
        self.assertIn("9 B", self.ame("disk", self.downloads))

    def test_unreadable_subtrees_and_missing_defaults_are_visible(self):
        from ame_toolkit.core.inspect import disk, recent
        real_scan = os.scandir
        private = self.downloads / "private"
        private.mkdir()

        def scan(path):
            if path == private:
                raise PermissionError(f"Access denied: {path}")
            return real_scan(path)

        with patch("os.scandir", scan):
            self.assertIn("Access denied", disk(self.downloads).warnings[0])
            self.assertIn("Access denied", recent().warnings[0])
        self.assertIn("Partial", self.ame("recent"))
        self.assertIn("No recent files", self.ame("recent", self.downloads))
