from contextlib import closing
import sqlite3

from .support import Sandbox


class ActivityTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.database = self.home / ".local/state/ame-organizer/history.sqlite3"

    def test_viewing_history_and_previewing_does_not_create_state(self):
        (self.downloads / "item.pdf").touch()
        dest = self.home / "Backups"
        dest.mkdir()
        self.legacy(self.downloads)
        self.ame("backup", self.downloads, dest)
        self.ame("organize", self.downloads, "--select", answers="n\n")
        self.assertIn("No activity", self.command("-S", "-m", "ame_toolkit", "history"))
        self.assertFalse(self.database.parent.exists())

    def test_mixed_legacy_history_is_grouped_and_read_only(self):
        self.database.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE moves (
                id INTEGER PRIMARY KEY, batch TEXT NOT NULL, source TEXT NOT NULL,
                destination TEXT NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL,
                size INTEGER NOT NULL, mtime INTEGER NOT NULL, digest TEXT NOT NULL,
                state TEXT NOT NULL)""")
            for batch, name, state in (("a", "one", "undone"), ("b", "two", "moved"),
                                       ("b", "three", "pending"), ("b", "four", "failed")):
                db.execute("INSERT INTO moves VALUES(NULL, ?, ?, ?, 1, 2, 3, 4, 'd', ?)",
                           (batch, str(self.downloads / name), str(self.home / name), state))
        original = self.database.read_bytes()
        output = self.ame("history", "--details", "--limit", "1")
        self.assertIn("Date unknown", output)
        self.assertIn("pending", output)
        self.assertIn("failed", output)
        self.assertIn(str(self.downloads / "two"), output)
        self.assertNotIn(str(self.downloads / "one"), output)
        self.assertEqual(original, self.database.read_bytes())
        self.assertIn("undone", self.ame("history", "--details"))

    def test_moves_undo_and_backup_persist_in_order_without_changing_undo(self):
        from ame_toolkit.core.activity import history
        from ame_toolkit.core.organizer import plan_undo
        source = self.downloads / "notes.txt"
        source.write_text("notes")
        self.legacy(self.downloads, "--apply")
        self.assertEqual(len(plan_undo()), 1)
        self.ame("organize", "--undo", answers="yes\n")
        dest = self.home / "Copies"
        dest.mkdir()
        (self.downloads / "link").symlink_to(source)
        self.ame("backup", self.downloads, dest, "--apply")
        events = history()
        self.assertEqual([event.kind for event in events], ["backup", "undo", "organize"])
        self.assertEqual(events[0].skipped, 1)
        self.assertEqual(events[0].target, str(next(dest.iterdir())))
        self.assertTrue(all(item.timestamp and item.completed == 1 for item in events))
        self.assertEqual(events[1].batch, events[2].batch)
        self.assertEqual(history(1), events[:1])
        self.assertEqual(plan_undo(), ())
        self.assertEqual(history(kind="organize"), events[2:])
        self.assertIn("undone", self.ame("history", "--kind", "organize", "--details"))
        self.assertIn("positive", self.ame("history", "--limit", "0", status=2))

    def test_cancelled_moves_and_failed_backups_keep_progress(self):
        from ame_toolkit.core.activity import history
        from ame_toolkit.core.jobs import Job
        from ame_toolkit.core.organizer import apply_moves, plan_moves
        from ame_toolkit.core.backup import apply_backup, plan_backup
        for name in ("one.txt", "two.txt"):
            (self.downloads / name).touch()
        job = Job(lambda n, *_: job.cancelled.set() if n else None)
        apply_moves(plan_moves(self.downloads), job)
        dest = self.home / "Copies"
        dest.mkdir()
        plan = plan_backup(self.downloads, dest)
        (self.downloads / "new").touch()
        result = apply_backup(plan)
        backup, move = history()
        self.assertEqual((move.status, move.completed, move.total), ("Cancelled", 1, 2))
        self.assertEqual((backup.status, backup.completed), ("Failed", 0))
        self.assertEqual(backup.target, str(result.location))
        self.assertIn("changed", backup.error)
        self.assertIn(".incomplete", self.ame("history", "--kind", "backup"))

    def test_logging_cannot_change_a_backup_source_containing_the_database(self):
        from ame_toolkit.core.backup import apply_backup, plan_backup
        source = self.home / ".local"
        source.mkdir()
        (source / "file").touch()
        result = apply_backup(plan_backup(source, self.downloads))
        self.assertIsNone(result.error)
        self.assertIn("inside", result.warning)
        self.assertEqual([p.name for p in source.iterdir()], ["file"])

    def test_history_failure_is_separate_from_a_successful_copy(self):
        from ame_toolkit.core.backup import apply_backup, plan_backup
        (self.home / ".local").symlink_to(self.downloads)
        dest = self.home / "Copies"
        dest.mkdir()
        result = apply_backup(plan_backup(self.downloads, dest))
        self.assertIsNone(result.error)
        self.assertIn("Could not save activity", result.warning)
        self.assertFalse(result.location.name.endswith(".incomplete"))
        self.assertEqual(list(self.downloads.iterdir()), [])
        self.assertIn("Unsafe", self.ame("history", status=1))
