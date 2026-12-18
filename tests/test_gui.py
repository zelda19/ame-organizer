import os
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from .support import TemporaryHome


@unittest.skipUnless(os.getenv("AME_TEST_GUI") == "1", "requires a disposable GTK display")
class WindowTests(TemporaryHome):
    @classmethod
    def setUpClass(cls):
        from ame_toolkit.gui import Application
        cls.app = Application()
        cls.app.register()

    def setUp(self):
        from gi.repository import GLib
        super().setUp()
        self.context = GLib.MainContext.default()
        for name in ("Pictures", "Documents", "Copies"):
            (self.home / name).mkdir()
        self.app.activate()
        self.window = self.app.get_active_window()
        self.addCleanup(self.window.destroy)
        self.wait(lambda: self.window.get_mapped() and self.window.job is None)

    def wait(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.context.iteration(False)
            if predicate():
                return
            time.sleep(0.002)
        self.fail("The GTK operation timed out")

    def test_navigation_and_settings(self):
        from ame_toolkit.settings import load
        for name in ("Organizer", "Recent Files", "Storage", "Backup", "Settings"):
            self.window.navigate(name)
            self.wait(lambda: self.window.job is None)
            self.assertEqual(self.window.stack.get_visible_child_name(), name)
        self.window.pages["Settings"].appearance.set_selected(2)
        self.assertEqual(load().appearance, "dark")
        self.window.set_default_size(360, 620)
        self.wait(lambda: self.window.split.get_collapsed())
        self.assertTrue(self.window.toggle.get_visible())

    def widgets(self, parent, kind):
        if isinstance(parent, kind):
            yield parent
        child = parent.get_first_child()
        while child:
            yield from self.widgets(child, kind)
            child = child.get_next_sibling()

    def activate_row(self, parent, title):
        from gi.repository import Adw
        for item in self.widgets(parent, Adw.ActionRow):
            if item.get_title() == title:
                item.activate()
                return
        self.fail(f"Missing row {title}")

    def click(self, parent, text):
        from gi.repository import Gtk
        buttons = list(self.widgets(parent, Gtk.Button))
        for item in buttons:
            if (item.get_label() or item.get_tooltip_text() or "").replace("_", "") == text:
                self.assertTrue(item.is_sensitive())
                item.emit("clicked")
                return
        self.fail(f"Missing {text} in {[item.get_label() for item in buttons]}")

    def respond(self, text):
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.click(self.window.get_visible_dialog(), text)
        self.wait(lambda: self.window.get_visible_dialog() is None and self.window.job is None)

    def test_preview_cancel_approve_and_undo(self):
        file = self.home / "Downloads/one & two.txt"
        file.write_text("keep")
        self.window.navigate("Organizer")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Organizer"]
        self.click(page, "Select all")
        self.click(page, "Move 1 selected…")
        self.respond("Cancel")
        self.assertTrue(file.exists())
        self.click(page, "Move 1 selected…")
        self.respond("Move")
        self.assertFalse(file.exists())
        self.click(page, "Undo last file batch…")
        self.respond("Restore")
        self.assertEqual(file.read_text(), "keep")

    def test_confirm_backup(self):
        file = self.home / "Downloads/document.txt"
        file.write_text("copy")
        self.window.navigate("Backup")
        page = self.window.pages["Backup"]
        page.choose_source(file.parent)
        destination = self.home / "Copies"
        page.choose_destination(destination)
        self.click(page, "Preview backup")
        self.wait(lambda: self.window.job is None)
        self.assertEqual(list(destination.iterdir()), [])
        self.click(page, "Create backup…")
        self.respond("Create")
        target, = destination.iterdir()
        self.assertEqual((target / file.name).read_text(), "copy")

    def test_cancel_scan_from_window(self):
        for n in range(3000):
            (self.home / f"Downloads/{n}.txt").touch()
        self.window.navigate("Organizer")
        self.assertIsNotNone(self.window.job)
        self.click(self.window.activity, "Cancel")
        self.wait(lambda: self.window.job is None)
        self.assertFalse(self.window.activity.get_visible())
        self.assertEqual(len(list((self.home / "Downloads").iterdir())), 3000)

    def page_text(self, widget):
        from gi.repository import Gtk
        return "\n".join(label.get_text() for label in self.widgets(widget, Gtk.Label))

    def test_notes_save_search_discard_edit_and_delete(self):
        from ame_toolkit.core.workspace import notes
        from gi.repository import Adw, Gtk

        self.window.navigate("Quick Notes")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Quick Notes"]
        self.click(page, "New note")
        dialog = self.window.get_visible_dialog()
        buffer = next(self.widgets(dialog, Gtk.TextView)).get_buffer()
        buffer.set_text("Review & edit\nSecond line")
        self.assertFalse(dialog.get_can_close())
        self.respond("Save")
        self.assertIn("Review & edit", self.page_text(page.results))
        page.search.set_text("missing")
        self.wait(lambda: "No matching" in self.page_text(page.results))
        page.search.set_text("SECOND")
        self.wait(lambda: "Review & edit" in self.page_text(page.results))
        self.activate_row(page.results, "Review & edit")
        dialog = self.window.get_visible_dialog()
        next(self.widgets(dialog, Gtk.TextView)).get_buffer().set_text("Discard this")
        dialog.close()
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), Adw.AlertDialog))
        self.respond("Discard")
        self.assertEqual(notes()[0].title, "Review & edit")
        self.activate_row(page.results, "Review & edit")
        dialog = self.window.get_visible_dialog()
        next(self.widgets(dialog, Gtk.TextView)).get_buffer().set_text("Edited")
        self.respond("Save")
        self.assertEqual(notes()[0].body, "Edited")
        self.activate_row(page.results, "Edited")
        self.click(self.window.get_visible_dialog(), "Delete note")
        self.respond("Delete")
        self.assertEqual(notes(), ())

    @unittest.skipUnless(shutil.which("git"), "Git is optional")
    def test_project_shortcut_status_and_removal(self):
        from gi.repository import Adw

        project = self.home / "Documents"
        subprocess.run(["git", "init", "-q", "-b", "draft", project], check=True)
        file = project / "untouched.txt"
        file.write_text("keep")
        self.window.navigate("Projects")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Projects"]
        page.add(project)
        self.wait(lambda: self.window.job is None)
        next(self.widgets(page.results, Adw.ExpanderRow)).set_expanded(True)
        self.activate_row(page.results, "Check Git status")
        self.wait(lambda: self.window.job is None)
        self.assertIn("draft", self.page_text(page.results))
        self.assertIn("1 untracked", self.page_text(page.results))
        self.activate_row(page.results, "Remove shortcut…")
        self.respond("Remove")
        self.assertIn("Your saved projects", self.page_text(page.results))
        self.assertEqual(file.read_text(), "keep")

    def test_duplicate_groups_reveal_both_paths_and_clear_after_options_change(self):
        from gi.repository import Adw

        for name in ("original", "copy"):
            (self.home / "Downloads" / name).write_text("identical")
        self.window.navigate("Duplicates")
        page = self.window.pages["Duplicates"]
        self.click(page, "Find duplicates")
        self.wait(lambda: self.window.job is None)
        item, = self.widgets(page.results, Adw.ExpanderRow)
        self.assertIn("1 group ·", self.page_text(page.results))
        self.assertIn("2 copies", item.get_subtitle())
        item.set_expanded(True)
        self.assertIn("original", self.page_text(item))
        self.assertIn("copy", self.page_text(item))
        page.hidden.set_active(True)
        self.assertIsNone(page.results.get_first_child())

    def test_selection_keeps_preview_order_across_pages(self):
        from gi.repository import Adw, Gtk

        for index in range(52):
            (self.downloads / f"{index:02}.txt").touch()
        self.window.navigate("Organizer")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Organizer"]
        self.click(page, "Select all")
        self.click(page, "Show more (2 left)")
        checks = list(self.widgets(page.results, Gtk.CheckButton))
        self.assertEqual(len(checks), 52)
        self.assertTrue(all(check.get_active() for check in checks))
        self.click(page, "Clear")
        self.assertFalse(any(check.get_active() for check in checks))
        checks[-1].set_active(True)
        checks[0].set_active(True)
        self.click(page, "Move 2 selected…")
        dialog = self.window.get_visible_dialog()
        titles = [item.get_title() for item in self.widgets(dialog, Adw.ActionRow)]
        self.assertEqual(titles, ["00.txt", "51.txt"])
        self.respond("Move")
        self.assertEqual(len(list(self.downloads.iterdir())), 50)

    def test_batch_rename_skips_conflicts_and_requires_approval(self):
        folder = self.home / "Downloads"
        for name in ("draft A", "draft B", "final B"):
            (folder / name).write_text(name)
        self.window.navigate("Batch Rename")
        page = self.window.pages["Batch Rename"]
        page.fields[0].set_text("draft")
        page.fields[1].set_text("final")
        self.click(page, "Preview names")
        self.wait(lambda: self.window.job is None)
        self.assertIn("Name already in use", self.page_text(page.results))
        self.assertIn("1 available · 1 conflict\n", self.page_text(page.results))
        self.click(page, "Select all available")
        self.click(page, "Rename 1 selected…")
        self.respond("Cancel")
        self.assertFalse((folder / "final A").exists())
        self.click(page, "Rename 1 selected…")
        self.respond("Rename")
        self.assertEqual((folder / "final A").read_text(), "draft A")
        self.assertEqual((folder / "final B").read_text(), "final B")
        self.click(page, "Undo last file batch…")
        self.respond("Restore")
        self.assertEqual((folder / "draft A").read_text(), "draft A")
        self.assertFalse((folder / "final A").exists())

    def test_services_read_only_filters_and_failure(self):
        from .test_services import SERVICES
        import json
        from subprocess import CompletedProcess

        with patch("subprocess.run", return_value=CompletedProcess([], 0, json.dumps(SERVICES), "")) as run:
            self.window.navigate("Services")
            self.wait(lambda: self.window.job is None)
            page = self.window.pages["Services"]
            self.assertIn("Network & sync", self.page_text(page.results))
            self.assertIn("Updated", page.header.get_text())
            page.search.set_text("music")
            self.wait(lambda: "alpha.service" not in self.page_text(page.results))
            self.assertIn("zeta.service", self.page_text(page.results))
            self.assertEqual(run.call_count, 1)
            page.state.set_selected(3)
            self.assertIn("No matching", self.page_text(page.results))
            run.return_value = CompletedProcess([], 1, "", "Manager unavailable")
            page.scope.set_selected(1)
            self.wait(lambda: self.window.job is None)
            self.assertIn("--user", run.call_args.args[0])
            self.assertIn("Manager unavailable", self.page_text(page.results))
            self.assertNotIn("Updated", page.header.get_text())

    def test_cancelled_service_refresh_clears_busy_message(self):
        from ame_toolkit.core.jobs import Cancelled

        with patch("ame_toolkit.monitor.services", side_effect=Cancelled):
            self.window.navigate("Services")
            self.wait(lambda: self.window.job is None)
        header = self.window.pages["Services"].header.get_text()
        self.assertNotIn("Reading", header)
        self.assertNotIn("Updated", header)

    def test_activity_shows_moves_and_details(self):
        from ame_toolkit.core.organizer import apply_moves, plan_moves
        source = self.home / "Downloads/notes & ideas.txt"
        source.write_text("test")
        apply_moves(plan_moves(source.parent))
        self.window.navigate("Activity")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Activity"]
        self.assertIn("1 of 1 moved", self.page_text(page.results))
        page.results.get_first_child().get_first_child().get_row_at_index(0).activate()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        self.assertIn(source.name, self.page_text(dialog))
        dialog.close()
        self.wait(lambda: self.window.get_visible_dialog() is None)
        page.kind.set_selected(3)
        self.wait(lambda: self.window.job is None)
        self.assertIn("No activity", self.page_text(page.results))
