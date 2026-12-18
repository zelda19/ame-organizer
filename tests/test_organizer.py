import hashlib
import os
import sqlite3

from .support import Sandbox


class LegacyTests(Sandbox):
    def test_preview_routes_by_name_and_leaves_disk_untouched(self):
        routes = {
            "my_CV.PDF": "Documents/jobs", "resume.docx": "Documents/jobs",
            "cvs.csv": "Documents", "ScreenShot-wallpaper.PNG": "Pictures/Screenshots",
            "wallPaper.jpg": "Pictures/Wallpapers", "01.webp": "Pictures/Photos",
            "clip.MOV": "Videos", "song.flac": "Music",
        }
        for name in [*routes, ".private.txt", "app.zip"]:
            (self.downloads / name).touch()
        (self.downloads / "nested").mkdir()
        (self.downloads / "nested/item.pdf").touch()
        (self.downloads / "link.txt").symlink_to("cvs.csv")
        output = self.legacy(self.downloads)
        self.assertEqual(output.splitlines(), [
            *(f"{name} -> {self.home / routes[name] / name}" for name in sorted(routes)),
            "Preview: 8 file(s). Nothing changed.",
        ])
        self.assertEqual(list(self.home.iterdir()), [self.downloads])
        self.assertTrue(all((self.downloads / name).is_file() for name in routes))

    def test_selection_defers_all_moves_until_last_answer(self):
        for name in ("a.txt", "b.txt"):
            (self.downloads / name).touch()
        for answers, code in (("y\n", 0), ("y\nmaybe\n", 1)):
            self.assertIn("Nothing changed", self.legacy(
                self.downloads, "--select", answers=answers, status=code))
            self.assertFalse((self.home / "Documents").exists())
        self.legacy(self.downloads, "--select", answers="y\n\n")
        self.assertTrue((self.home / "Documents/a.txt").is_file())
        self.assertTrue((self.downloads / "b.txt").is_file())

    def test_collision_hardlink_and_confirmed_undo(self):
        target = self.home / "Documents"
        target.mkdir()
        (target / "a.txt").write_text("old")
        (target / "a (1).txt").symlink_to("missing")
        source = self.downloads / "a.txt"
        source.write_text("new")
        inode = source.stat().st_ino
        self.legacy(self.downloads, "--apply")
        moved = target / "a (2).txt"
        self.assertEqual(moved.stat().st_ino, inode)
        self.assertEqual((target / "a.txt").read_text(), "old")
        self.assertIn("Cancelled", self.legacy("--undo", answers="n\n"))
        self.assertFalse(source.exists())
        self.legacy("--undo", answers="yes\n")
        self.assertEqual(source.stat().st_ino, inode)
        self.assertFalse(moved.exists())
        self.assertIn("No cleanup", self.legacy("--undo"))

    def test_undo_detects_same_size_change_even_with_preserved_mtime(self):
        source = self.downloads / "data.txt"
        source.write_text("good")
        timestamp = source.stat().st_mtime_ns
        self.legacy(self.downloads, "--apply")
        moved = self.home / "Documents/data.txt"
        moved.write_text("evil")
        os.utime(moved, ns=(timestamp, timestamp))
        self.assertIn("changed", self.legacy("--undo", answers="y\n", status=1))
        self.assertFalse(source.exists())
        self.assertEqual(moved.read_text(), "evil")

    def test_symlinked_destination_is_rejected(self):
        (self.downloads / "a.txt").touch()
        (self.home / "Documents").symlink_to(self.home)
        self.assertIn("Unsafe", self.legacy(self.downloads, "--apply", status=1))
        self.assertTrue((self.downloads / "a.txt").exists())

    def test_original_schema_recovers_interrupted_moves(self):
        db = self.home / ".local/state/ame-organizer/history.sqlite3"
        db.parent.mkdir(parents=True)
        dest = self.home / "Documents"
        dest.mkdir()
        history = sqlite3.connect(db)
        self.addCleanup(history.close)
        with history:
            history.execute("""CREATE TABLE moves (
                id INTEGER PRIMARY KEY, batch TEXT NOT NULL, source TEXT NOT NULL,
                destination TEXT NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL,
                size INTEGER NOT NULL, mtime INTEGER NOT NULL, digest TEXT NOT NULL,
                state TEXT NOT NULL)""")
            for step in ("before-link", "both-names", "after-unlink", "complete"):
                source = self.downloads / step
                target = dest / step
                source.write_bytes(b"original")
                info = source.stat()
                history.execute("INSERT INTO moves VALUES(NULL, 'old', ?, ?, ?, ?, ?, ?, ?, ?)", (
                    str(source), str(target), info.st_dev, info.st_ino, info.st_size,
                    info.st_mtime_ns, hashlib.sha256(b"original").hexdigest(),
                    "moved" if step == "complete" else "pending"))
                if step != "before-link":
                    os.link(source, target)
                if step in ("after-unlink", "complete"):
                    source.unlink()
        self.assertIn("Undone: 4", self.legacy("--undo", answers="y\n"))
        self.assertEqual(list(dest.iterdir()), [])
        self.assertEqual([f.read_bytes() for f in self.downloads.iterdir()], [b"original"] * 4)


class ToolkitTests(Sandbox):
    def test_both_entry_points_work_without_site_packages_or_display(self):
        (self.downloads / "file.pdf").touch()
        self.assertEqual(self.command("-S", "-m", "ame_toolkit", "organize", self.downloads),
                         self.legacy(self.downloads))
        self.ame("organize", self.downloads, "--apply")
        self.assertIn("Undone: 1", self.ame("organize", "--undo", answers="y\n"))

    def test_stale_selection_rejects_whole_batch_before_writing(self):
        from ame_toolkit.core.organizer import apply_moves, plan_moves
        first, second = self.downloads / "a.txt", self.downloads / "b.txt"
        first.write_text("one")
        second.write_text("two")
        moves = plan_moves(self.downloads)
        second.write_text("modified")
        result = apply_moves(moves)
        self.assertIn("changed", result.error)
        self.assertEqual(result.completed, ())
        self.assertTrue(first.exists())
        moves = plan_moves(self.downloads)
        moves[1].destination.parent.mkdir()
        moves[1].destination.write_text("occupied")
        self.assertIn("occupied", apply_moves(moves).error)
        self.assertTrue(first.exists())
        self.assertEqual(moves[1].destination.read_text(), "occupied")

    def test_cancel_after_one_move_and_undo(self):
        from ame_toolkit.core.jobs import Job
        from ame_toolkit.core.organizer import apply_moves, latest_batch, plan_moves
        for name in ("a.pdf", "b.pdf"):
            (self.downloads / name).touch()
        job = Job(lambda done, total, path: job.cancelled.set() if done == 1 else None)
        moves = plan_moves(self.downloads)
        result = apply_moves(moves, job)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.completed, moves[:1])
        self.assertEqual(latest_batch().moved, 1)
        self.ame("organize", "--undo", answers="y\n")
        self.assertEqual(latest_batch().undone, 1)
        self.assertTrue(all(move.source.exists() for move in moves))

    def test_original_path_occupied_after_undo_prompt(self):
        from ame_toolkit.core.organizer import plan_undo, undo_moves
        source = self.downloads / "a.pdf"
        source.write_text("old")
        self.legacy(self.downloads, "--apply")
        plan = plan_undo()
        source.write_text("new")
        self.assertIn("occupied", undo_moves(plan).error)
        self.assertEqual(plan[0].destination.read_text(), "old")
        self.assertEqual(source.read_text(), "new")

    def test_linked_siblings_survive_move_and_undo(self):
        a, b = self.downloads / "a.pdf", self.downloads / "b.pdf"
        a.write_text("shared")
        os.link(a, b)
        self.assertIn("Applied: 2", self.legacy(self.downloads, "--apply"))
        self.assertIn("Undone: 2", self.legacy("--undo", answers="y\n"))
        self.assertTrue(a.samefile(b))

    def test_ctrl_c_during_link_finishes_just_that_file(self):
        import contextlib
        import io
        import signal
        import sys
        from unittest.mock import patch
        from ame_toolkit.cli import legacy

        for name in ("a.txt", "b.txt"):
            (self.downloads / name).touch()
        link = os.link

        def interrupt(*args, **kwargs):
            link(*args, **kwargs)
            signal.raise_signal(signal.SIGINT)

        output = io.StringIO()
        with patch("os.link", interrupt), patch.object(sys, "argv", ["organizer.py", str(self.downloads), "--apply"]):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                self.assertEqual(legacy(), 130)
        self.assertIn("Applied: 1", output.getvalue())
        self.assertFalse((self.downloads / "a.txt").exists())
        self.assertTrue((self.downloads / "b.txt").exists())
        self.assertIn("Undone: 1", self.legacy("--undo", answers="y\n"))

    def test_replaced_destination_during_verification_keeps_original(self):
        from unittest.mock import patch
        from ame_toolkit.core.organizer import apply_moves, plan_moves
        source = self.downloads / "report.pdf"
        source.write_text("original")
        plan = plan_moves(self.downloads)
        target = plan[0].destination
        digest = hashlib.file_digest

        def replace_during_hash(stream, *args, **kwargs):
            result = digest(stream, *args, **kwargs)
            if target.exists():
                target.rename(target.with_suffix(".old"))
                target.write_text("replacement")
            return result

        with patch("hashlib.file_digest", replace_during_hash):
            result = apply_moves(plan)
        self.assertTrue(result.error)
        self.assertEqual(source.read_text(), "original")
        self.assertEqual(target.read_text(), "replacement")

    def test_replaced_destination_directory_invalidates_preview(self):
        from ame_toolkit.core.organizer import apply_moves, plan_moves
        folder = self.home / "Documents"
        folder.mkdir()
        source = self.downloads / "report.pdf"
        source.touch()
        plan = plan_moves(self.downloads)
        folder.rename(self.home / "old")
        folder.mkdir()
        result = apply_moves(plan)
        self.assertIn("changed", result.error)
        self.assertTrue(source.exists())
        self.assertEqual(list(folder.iterdir()), [])
