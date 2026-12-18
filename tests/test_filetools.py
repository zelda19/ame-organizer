import os
from unittest.mock import patch

from .support import Sandbox
from ame_toolkit.core.activity import history, history_path
from ame_toolkit.core.duplicates import duplicates
from ame_toolkit.core.jobs import Cancelled, Job
from ame_toolkit.core.organizer import plan_undo, undo_moves
from ame_toolkit.core.rename import RenameRule, apply_renames, plan_renames
from ame_toolkit.core.workspace import save_note, workspace_path
from ame_toolkit.settings import Settings, config_file, save


class DuplicateTests(Sandbox):
    def test_equal_size_alone_is_not_a_match_and_linked_names_count_once(self):
        nested = self.downloads / "nested"
        nested.mkdir()
        for path in (self.downloads / "a", nested / "b", nested / ".hidden"):
            path.write_bytes(b"same")
        (nested / "linked").hardlink_to(self.downloads / "a")
        (nested / "loop").symlink_to(self.downloads)
        (nested / "alias").symlink_to(nested / "b")
        (nested / "other").write_bytes(b"diff")
        (nested / "empty").touch()
        (nested / "empty too").touch()
        result = duplicates(self.downloads)
        self.assertEqual((result.scanned, result.extra_bytes, result.warnings), (3, 4, ()))
        group, = result.groups
        self.assertEqual(group.files, (self.downloads / "a", nested / "b"))
        self.assertEqual(duplicates(self.downloads, hidden=True).extra_bytes, 8)
        self.assertIn(".hidden", self.ame("duplicates", self.downloads, "--hidden"))
        self.assertEqual((nested / "linked").read_bytes(), b"same")
        self.assertFalse(history_path().exists())

    def test_partial_results_if_a_candidate_changes_and_cancellation_between_files(self):
        for name in ("a", "b", "c"):
            (self.downloads / name).write_text("copy")

        def change_one(done, total, path):
            if total and not done:
                path.write_text("changed")

        result = duplicates(self.downloads, job=Job(progress=change_one))
        self.assertEqual(result.extra_bytes, 4)
        self.assertIn("Changed during scan", result.warnings[0])
        job = Job()
        job.progress = lambda done, total, path: job.cancelled.set() if total else None
        with self.assertRaises(Cancelled):
            duplicates(self.downloads, job=job)

    def test_unique_sizes_do_not_require_reading_contents(self):
        (self.downloads / "unique").write_bytes(b"unique")
        with patch("ame_toolkit.core.duplicates.file_signature") as read:
            self.assertFalse(duplicates(self.downloads).groups)
            read.assert_not_called()


class RenameTests(Sandbox):
    def test_preview_literal_rules_apply_history_and_legacy_undo(self):
        first = self.downloads / "draft & 手.tar.gz"
        first.write_text("keep")
        original = first.stat().st_ino
        (self.downloads / "draft2.txt").touch()
        (self.downloads / "no-match.txt").touch()
        (self.downloads / ".draft").touch()
        (self.downloads / "draft link").symlink_to(first)
        (self.downloads / "draft subfolder").mkdir()
        args = ("rename", self.downloads, "--replace", "draft", "final", "--prefix", "P-",
                "--suffix=-done", "--number")
        target = self.downloads / "P-01-final & 手.tar-done.gz"
        preview = self.ame(*args)
        self.assertIn(target.name, preview)
        self.assertIn("P-02-final2-done.txt", preview)
        self.assertIn("Preview: 2", preview)
        self.assertTrue(first.exists())
        self.assertFalse(history_path().exists())
        self.assertIn("Renamed: 2", self.ame(*args, "--apply"))
        self.assertEqual(target.stat().st_ino, original)
        self.assertEqual([event.kind for event in history()], ["rename"])
        self.assertIn(str(target), self.ame("history", "--kind", "rename", "--details"))
        self.assertIn("Undone: 2", self.legacy("--undo", answers="y\n"))
        self.assertEqual(first.stat().st_ino, original)
        self.assertEqual(first.read_text(), "keep")
        self.assertFalse(target.exists())
        self.assertEqual([event.kind for event in history()], ["undo", "rename"])

    def test_occupied_paths_and_colliding_rules_reject_the_entire_cli_batch(self):
        for name in ("a.txt", "b.txt"):
            (self.downloads / name).write_text(name)
        (self.downloads / "new-b.txt").symlink_to(self.home / "missing")
        self.assertIn("conflicts", self.ame("rename", self.downloads, "--prefix", "new-",
                                             "--apply", status=1))
        self.assertFalse((self.downloads / "new-a.txt").exists())
        self.assertTrue((self.downloads / "new-b.txt").is_symlink())
        for name in ("xfoo", "foox"):
            (self.downloads / name).touch()
        plan = plan_renames(self.downloads, RenameRule(find="x"))
        self.assertEqual(sum(item.conflict == "Multiple files would have this name" for item in plan), 2)
        self.assertFalse(history_path().exists())

    def test_invalid_and_oversized_names_are_never_applied(self):
        (self.downloads / "a.txt").touch()
        for rule in (RenameRule(), RenameRule(prefix="../"), RenameRule(find="a"),
                     RenameRule(suffix="\n"), RenameRule(prefix=".")):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                plan_renames(self.downloads, rule)
        limit = os.pathconf(self.downloads, "PC_NAME_MAX")
        if limit > 0:
            item, = plan_renames(self.downloads, RenameRule(prefix="é" * limit))
            self.assertEqual(item.conflict, "Name too long")

    def test_recheck_whole_selection_before_changing_any_files(self):
        first = self.downloads / "a"
        second = self.downloads / "b"
        first.touch()
        second.touch()
        plan = plan_renames(self.downloads, RenameRule(prefix="new-"))
        second.write_text("changed")
        self.assertIn("changed", apply_renames(plan).error)
        self.assertTrue(first.exists())
        plan = plan_renames(self.downloads, RenameRule(prefix="new-"))
        (self.downloads / "new-b").write_text("reserved")
        self.assertIn("occupied", apply_renames(plan).error)
        self.assertTrue(first.exists())
        self.assertEqual((self.downloads / "new-b").read_text(), "reserved")
        self.assertFalse(plan_undo())

    def test_partial_batch_is_recoverable_and_tampering_blocks_undo(self):
        for name in ("a", "b", "c"):
            (self.downloads / name).write_text(name)
        plan = plan_renames(self.downloads, RenameRule(prefix="new-"))
        job = Job()
        job.progress = lambda done, total, path: job.cancelled.set() if done else None
        result = apply_renames(plan, job)
        self.assertTrue(result.cancelled)
        self.assertEqual(len(result.completed), 1)
        self.assertEqual(history()[0].status, "Cancelled")
        self.assertEqual(len(undo_moves(plan_undo()).completed), 1)
        plan = plan_renames(self.downloads, RenameRule(prefix="new-"))
        self.assertEqual(len(apply_renames(plan).completed), 3)
        (self.downloads / "new-b").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            plan_undo()
        self.assertEqual((self.downloads / "new-b").read_text(), "changed")

    def test_active_toolkit_data_cannot_be_renamed_or_replaced(self):
        (self.downloads / "file").touch()
        apply_renames(plan_renames(self.downloads, RenameRule(prefix="new-")))
        save_note("keep this note")
        save(Settings(appearance="dark"))
        for path in (history_path(), workspace_path(), config_file()):
            with self.subTest(path=path):
                item, = plan_renames(path.parent, RenameRule(prefix="new-"))
                self.assertIsNotNone(item.conflict)
                with self.assertRaises(ValueError):
                    apply_renames((item,))
                self.assertTrue(path.exists())

    def test_reserved_destinations_only_apply_to_active_paths(self):
        target = workspace_path()
        target.parent.mkdir(parents=True)
        (target.parent / "draft.sqlite3").touch()
        item, = plan_renames(target.parent, RenameRule(find="draft", replacement="workspace"))
        self.assertIsNotNone(item.conflict)
        (self.downloads / target.name).touch()
        item, = plan_renames(self.downloads, RenameRule(prefix="copy-"))
        self.assertIsNone(item.conflict)
