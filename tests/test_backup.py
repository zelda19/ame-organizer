from datetime import datetime
import os
import stat
from types import SimpleNamespace
from unittest.mock import patch

from .support import Sandbox


class BackupTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.source = self.downloads
        self.dest = self.home / "Backup"
        self.dest.mkdir()
        (self.source / "empty").mkdir()
        (self.source / ".folder").mkdir()
        self.file = self.source / ".folder/.file"
        self.file.write_bytes(b"hello")
        self.file.chmod(0o640)
        os.utime(self.file, (1000, 1000))
        (self.source / "b").write_bytes(b"world")
        (self.source / "link").symlink_to(self.home)
        os.mkfifo(self.source / "pipe")

    def test_preview_omissions_and_browsable_copy(self):
        output = self.ame("backup", self.source, self.dest)
        self.assertIn("2 files", output)
        self.assertIn("10 bytes", output)
        self.assertIn("link", output)
        self.assertIn("pipe", output)
        self.assertIn(str(self.dest / "Downloads-"), output)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.ame("backup", self.source, self.dest, "--apply")
        copy, = self.dest.iterdir()
        self.assertFalse(copy.name.endswith(".incomplete"))
        self.assertEqual(sorted(str(p.relative_to(copy)) for p in copy.rglob("*")),
                         [".folder", ".folder/.file", "b", "empty"])
        copied = copy / ".folder/.file"
        self.assertEqual(copied.read_bytes(), b"hello")
        self.assertEqual((copy / "b").read_bytes(), b"world")
        self.assertEqual(copied.stat().st_mtime_ns, self.file.stat().st_mtime_ns)
        self.assertEqual(stat.S_IMODE(copied.stat().st_mode), 0o640)
        self.assertFalse(copied.samefile(self.file))

    def test_single_file_byte_and_omission_in_preview(self):
        folder = self.source / "empty"
        (folder / "file").write_bytes(b"x")
        (folder / "alias").symlink_to("file")
        self.assertIn("1 file, 1 byte, 1 omission\n", self.ame("backup", folder, self.dest))

    def test_resolves_destination_aliases_and_requires_writable_directory(self):
        from ame_toolkit.core.backup import plan_backup
        alias = self.home / "alias"
        alias.symlink_to(self.source / "empty")
        for target in (self.source, self.source / "empty", alias, self.file, self.dest / "absent"):
            with self.subTest(target=target), self.assertRaises((ValueError, OSError)):
                plan_backup(self.source, target)
        with patch("os.access", return_value=False), self.assertRaisesRegex(ValueError, "writable"):
            plan_backup(self.source, self.dest)

    def test_colliding_times_and_incomplete_names_are_reserved(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        with patch("ame_toolkit.core.backup.datetime") as clock:
            clock.now.return_value = datetime(2026, 6, 1, 8, 12, 30)
            first = plan_backup(self.source, self.dest)
            self.assertIsNone(apply_backup(first).error)
            second = plan_backup(self.source, self.dest)
            self.assertNotEqual(first.target, second.target)
            second.incomplete.mkdir()
            third = plan_backup(self.source, self.dest)
            self.assertNotEqual(second.target, third.target)
            self.assertIsNone(apply_backup(third).error)
            self.assertEqual((first.target / "b").read_bytes(), b"world")

    def test_cancel_keeps_one_file_in_incomplete_directory(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        from ame_toolkit.core.jobs import Job
        plan = plan_backup(self.source, self.dest)
        job = Job(lambda n, total, path: job.cancelled.set() if total and n == 1 else None)
        result = apply_backup(plan, job)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.copied, 1)
        self.assertEqual(result.location, plan.incomplete)
        self.assertTrue((result.location / ".folder/.file").is_file())
        self.assertFalse(plan.target.exists())

    def test_write_failure_retains_path_and_count(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        plan = plan_backup(self.source, self.dest)
        with patch("shutil.copyfileobj", side_effect=OSError("out of space")):
            result = apply_backup(plan)
        self.assertIn("out of space", result.error)
        self.assertEqual(result.copied, 0)
        self.assertEqual(result.location, plan.incomplete)
        self.assertTrue(result.location.is_dir())
        self.assertFalse(plan.target.exists())
        self.assertEqual(self.file.read_bytes(), b"hello")

    def test_source_changed_before_or_during_copy_is_never_published(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        from ame_toolkit.core.jobs import Job
        plan = plan_backup(self.source, self.dest)
        self.file.write_bytes(b"other")
        os.utime(self.file, (1000, 1000))
        result = apply_backup(plan)
        self.assertIn("changed", result.error)
        self.assertTrue(result.location.is_dir())
        self.assertFalse(plan.target.exists())
        plan = plan_backup(self.source, self.dest)
        job = Job(lambda n, total, path: self.file.unlink() if total and n == 1 else None)
        result = apply_backup(plan, job)
        self.assertIn("changed", result.error)
        self.assertTrue(result.location.is_dir())
        self.assertFalse(plan.target.exists())

    def test_empty_existing_target_never_replaced_even_in_race(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        from ame_toolkit.core.jobs import Job
        plan = plan_backup(self.source, self.dest)
        job = Job(lambda n, total, path: plan.target.mkdir() if total and n == 1 else None)
        result = apply_backup(plan, job)
        self.assertIsNotNone(result.error)
        self.assertEqual(result.location, plan.incomplete)
        self.assertEqual(list(plan.target.iterdir()), [])

    def test_changed_destination_and_concurrent_writer_stop_before_writing(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        from ame_toolkit.core.jobs import writer
        plan = plan_backup(self.source, self.dest)
        with writer():
            self.assertIn("running", apply_backup(plan).error)
        self.dest.rename(self.home / "Old")
        self.dest.mkdir()
        self.assertIn("changed", apply_backup(plan).error)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_stale_target_fails_without_copying(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        plan = plan_backup(self.source, self.dest)
        plan.target.mkdir()
        result = apply_backup(plan)
        self.assertIsNotNone(result.error)
        self.assertEqual(result.copied, 0)
        self.assertEqual(list(plan.target.iterdir()), [])

    def test_destination_filesystem_change_rejected_at_preview_and_copy(self):
        from ame_toolkit.core.backup import apply_backup, destination_id, plan_backup

        identity = destination_id(self.dest)
        plan = plan_backup(self.source, self.dest, expected_destination=identity)
        changed = SimpleNamespace(f_fsid=identity[2] + 1)
        with patch("os.fstatvfs", return_value=changed):
            with self.assertRaisesRegex(ValueError, "changed"):
                plan_backup(self.source, self.dest, expected_destination=identity)
            result = apply_backup(plan)
        self.assertIn("changed", result.error)
        self.assertIsNone(result.location)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_insufficient_destination_space_stops_before_creating_folder(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup

        with patch("shutil.disk_usage", return_value=(100, 95, 5)):
            plan = plan_backup(self.source, self.dest)
            self.assertFalse(plan.has_space)
            self.assertEqual(plan.destination_available, 5)
            self.assertEqual(plan.destination_total, 100)
            result = apply_backup(plan)
        self.assertIn("Not enough available space", result.error)
        self.assertEqual(result.copied, 0)
        self.assertIsNone(result.location)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_disconnected_destination_during_copy_stops_safely(self):
        from ame_toolkit.core.backup import plan_backup, apply_backup
        from ame_toolkit.core.jobs import Job

        plan = plan_backup(self.source, self.dest)
        moved = self.home / "Detached"

        def detach(n, total, _path):
            if total and n == 1:
                self.dest.rename(moved)
                self.dest.mkdir()

        result = apply_backup(plan, Job(detach))
        self.assertIn("disconnected", result.error)
        self.assertEqual(result.copied, 1)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertTrue((moved / plan.incomplete.name).is_dir())
        self.assertFalse((moved / plan.target.name).exists())
