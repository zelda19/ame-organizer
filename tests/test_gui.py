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

    def wait_for_paint(self, widget):
        self.wait(widget.get_mapped)
        clock = widget.get_frame_clock()
        painted = []
        handler = clock.connect("after-paint", lambda *_: painted.append(True))
        try:
            widget.queue_draw()
            self.wait(lambda: painted and widget.get_width() > 0 and widget.get_mapped())
        finally:
            clock.disconnect(handler)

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

    def test_replaced_destination_is_rejected_before_preview(self):
        self.window.navigate("Backup")
        page = self.window.pages["Backup"]
        page.choose_source(self.downloads)
        destination = self.home / "Copies"
        page.choose_destination(destination)
        destination.rename(self.home / "Detached")
        destination.mkdir()
        self.click(page, "Preview backup")
        self.wait(lambda: self.window.job is None)
        self.assertNotIn("Backup preview", self.page_text(page.results))
        self.assertIn("changed", self.window.get_visible_dialog().get_body())
        self.assertEqual(list(destination.iterdir()), [])

    def test_backup_settings_pin_the_destination_at_selection(self):
        from ame_toolkit.settings import load

        destination = self.home / "Copies"
        self.window.pages["Settings"].update(backup_destination=destination)
        self.assertIsNotNone(load().backup_destination_id)
        destination.rename(self.home / "Detached")
        destination.mkdir()
        self.window.navigate("Backup")
        page = self.window.pages["Backup"]
        page.choose_source(self.downloads)
        self.click(page, "Preview backup")
        self.wait(lambda: self.window.job is None)
        self.assertIn("changed", self.window.get_visible_dialog().get_body())
        self.assertEqual(list(destination.iterdir()), [])

    def test_backup_error_before_creation_has_no_incomplete_folder_message(self):
        from ame_toolkit.core.backup import BackupResult

        page = self.window.pages["Backup"]
        page.finished(BackupResult(error="Destination drive changed."))
        text = self.page_text(page.results)
        self.assertIn("Destination drive changed.", text)
        self.assertNotIn("Incomplete files", text)

    def test_cancel_scan_from_window(self):
        for n in range(3000):
            (self.home / f"Downloads/{n}.txt").touch()
        self.window.navigate("Organizer")
        self.assertIsNotNone(self.window.job)
        self.click(self.window.activity, "Cancel")
        self.wait(lambda: self.window.job is None)
        self.assertFalse(self.window.content_view.get_reveal_bottom_bars())
        self.assertFalse(self.window.spinner.get_spinning())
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

    def test_home_and_storage_show_drives_warnings_empty_state_and_actions(self):
        from pathlib import Path
        from gi.repository import Gtk
        from ame_toolkit.core.storage import Drive

        internal_only = (
            Drive(
                id="/", name="System", device="/dev/nvme0n1p2", parent="nvme0n1",
                filesystem="ext4", mountpoint=Path("/"), connection="Internal SSD",
                internal=True, removable=False, mounted=True, read_only=False,
                encrypted=False, accessible=True, total=1000, used=900, available=100,
                status="ready", error=None, can_open=True, can_mount=False,
                can_unmount=False, can_eject=False,
            ),
            Drive(
                id="/home", name="Home", device="/dev/nvme0n1p3", parent="nvme0n1",
                filesystem="ext4", mountpoint=Path("/home"), connection="Internal SSD",
                internal=True, removable=False, mounted=True, read_only=False,
                encrypted=False, accessible=True, total=1000, used=970, available=30,
                status="ready", error=None, can_open=True, can_mount=False,
                can_unmount=False, can_eject=False,
            ),
        )
        external = Drive(
            id="usb-1", name="GamesAme", device="/dev/sda1", parent="sda",
            filesystem="ext4", mountpoint=Path("/run/media/ame/GamesAme"),
            connection="External SSD", internal=False, removable=True, mounted=True,
            read_only=False, encrypted=False, accessible=True, total=2000, used=500,
            available=1500, status="ready", error=None, can_open=True,
            can_mount=False, can_unmount=True, can_eject=True,
        )

        home = self.window.pages["Home"]
        home.set_drives(internal_only)
        home_text = self.page_text(home.drive_strip)
        self.assertIn("System", home_text)
        self.assertIn("Home", home_text)
        bars = list(self.widgets(home.drive_strip, Gtk.ProgressBar))
        self.assertTrue(bars[0].has_css_class("low"))
        self.assertTrue(bars[1].has_css_class("critical"))

        self.window.navigate("Storage")
        storage = self.window.pages["Storage"]
        storage.set_drives(internal_only)
        text = self.page_text(storage.drives_box)
        self.assertIn("Internal storage", text)
        self.assertIn("External storage", text)
        self.assertIn("No external drives connected", text)

        storage.set_drives((*internal_only, external))
        text = self.page_text(storage.drives_box)
        self.assertIn("GamesAme", text)
        self.assertIn("External SSD", text)
        labels = [item.get_label() for item in self.widgets(storage.drives_box, Gtk.Button)]
        for expected in ("Open", "Inspect", "Unmount", "Eject"):
            self.assertIn(expected, labels)

        self.window.set_default_size(360, 620)
        self.wait(lambda: self.window.split.get_collapsed())
        self.assertTrue(self.window.toggle.get_visible())

    def test_backup_shows_capacity_blocks_low_space_and_opens_drive_picker(self):
        from pathlib import Path
        from gi.repository import Gtk
        from ame_toolkit.core.storage import Drive

        file = self.home / "Downloads/big.txt"
        file.write_bytes(b"0123456789")
        self.window.navigate("Backup")
        page = self.window.pages["Backup"]
        page.choose_source(file.parent)
        page.choose_destination(self.home / "Copies")
        with patch("shutil.disk_usage", return_value=(100, 95, 5)):
            self.click(page, "Preview backup")
            self.wait(lambda: self.window.job is None)
        text = self.page_text(page.results)
        self.assertIn("Destination capacity", text)
        self.assertIn("Not enough available space", text)
        create = next(b for b in self.widgets(page.results, Gtk.Button)
                      if (b.get_label() or "").replace("_", "") == "Create backup…")
        self.assertFalse(create.is_sensitive())

        self.window.drives = (
            Drive(
                id="usb-1", name="BackupUSB", device="/dev/sda1", parent="sda",
                filesystem="ext4", mountpoint=Path("/run/media/ame/BackupUSB"),
                connection="USB Drive", internal=False, removable=True, mounted=True,
                read_only=False, encrypted=False, accessible=True, total=1000, used=100,
                available=900, status="ready", error=None, can_open=True,
                can_mount=False, can_unmount=True, can_eject=True,
            ),
        )
        self.click(page, "Choose from drives…")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        self.assertIn("BackupUSB", self.page_text(dialog))
        self.activate_row(dialog, "BackupUSB")
        self.wait(lambda: (self.window.get_visible_dialog() is not None
                           and self.window.get_visible_dialog() is not dialog))
        self.assertIn("unmounted", self.window.get_visible_dialog().get_body())

    def test_home_preview_uses_current_folder_and_keeps_shortcuts(self):
        self.window.navigate("Home")
        self.wait(lambda: self.window.job is None)
        self.assertNotIn("All Tools", self.window.pages)
        self.assertEqual(set(self.window.rows.keys()), {"Home", "Workflows", "Recent Files", "Activity", "Settings"})
        self.assertEqual(set(self.window.tool_group_rows.keys()),
                         {"Organizer", "Archives", "Documents", "Images", "Media",
                          "Dev Tools", "File Inspector", "Job Tracker", "Quick Notes", "Services"})
        self.assertFalse(self.window.back_btn.get_visible())

        self.window.activate_action("win.page2", None)
        self.wait(lambda: self.window.job is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Organizer")
        self.assertTrue(self.window.back_btn.get_visible())

        self.window.activate_action("win.home_back", None)
        self.wait(lambda: self.window.job is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Home")
        self.assertFalse(self.window.back_btn.get_visible())

        self.window.activate_action("win.page4", None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Storage")
        self.assertFalse(self.window.back_btn.get_visible())
        self.window.rows["Settings"].activate()
        self.assertEqual(self.window.stack.get_visible_child_name(), "Settings")
        self.assertIsNone(self.window.nav.get_selected_row())
        self.window.activate_action("win.page5", None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Backup")
        self.assertIsNone(self.window.footer.get_selected_row())
        self.assertTrue(self.window.toggle.get_active())
        self.window.toggle_sidebar()
        self.assertFalse(self.window.split.get_show_sidebar())

        from ame_toolkit.settings import load
        before = load().appearance
        self.window.toggle_theme()
        self.assertNotEqual(load().appearance, before)

    def test_storage_inspect_reveals_results_without_restarting_scan(self):
        (self.downloads / "report.txt").write_text("test")
        self.window.navigate("Storage")
        page = self.window.pages["Storage"]
        page.scan(self.downloads)
        self.wait(lambda: self.window.job is None)
        self.assertEqual(page.views.get_visible_child_name(), "analyzer")
        self.assertIn("report.txt", self.page_text(page.results))
        self.window.navigate("Backup")
        self.window.navigate("Storage")
        self.assertEqual(page.views.get_visible_child_name(), "drives")
        self.assertIsNone(self.window.job)

    def test_motion_transitions_and_css_parse_cleanly(self):
        from pathlib import Path
        from gi.repository import Gtk
        import ame_toolkit

        errors = []
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda _p, _s, err: errors.append(err.message))
        provider.load_from_path(str(Path(ame_toolkit.__file__).with_name("style.css")))
        self.assertEqual(errors, [])

        self.assertEqual(self.window.stack.get_transition_type(), Gtk.StackTransitionType.NONE)
        storage_views = self.window.pages["Storage"].views
        self.assertEqual(storage_views.get_transition_type(), Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.assertEqual(storage_views.get_transition_duration(), 170)

        self.window.activate_action("win.page5", None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Backup")
        self.assertFalse(self.window.stack.get_transition_running())
        self.assertFalse(self.window.content_view.get_reveal_bottom_bars())
        self.assertFalse(self.window.spinner.get_spinning())

    def test_command_palette_and_all_tools_pinning(self):
        from gi.repository import Gtk

        self.window.activate_action("win.palette", None)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        search = next(self.widgets(dialog, Gtk.SearchEntry))
        search.set_text("jwt")
        self.wait(lambda: True)
        search.emit("activate")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Dev Tools")
        self.assertTrue(self.window.back_btn.get_visible())

        expected_tabs = {
            "Archives": ["Inspect & Extract", "Create"],
            "Documents": ["Merge", "Compress", "Images → PDF", "Extract text",
                          "Office", "Split & Rotate", "PDF → Images", "Protect"],
            "Images": ["Extract Frames", "Convert Images", "Target Size", "Strip Metadata"],
            "Media": ["Extract Audio", "Trim & Compress", "Video → GIF"],
            "Dev Tools": ["Hash", "Format", "Encode", "Diff", "Generate", "CSV", "Regex", "Text"],
            "File Inspector": ["Magic Bytes", "Verify SHA256SUMS"],
        }
        for name, expected in expected_tabs.items():
            self.window.navigate(name)
            self.wait(lambda: self.window.job is None)
            self.assertEqual(self.window.stack.get_visible_child_name(), name)
            self.assertTrue(self.window.back_btn.get_visible())
            page = self.window.pages[name]
            tab_labels = [
                b.get_label() for b in self.widgets(page, Gtk.ToggleButton)
                if b.has_css_class("tab-pill")
            ]
            self.assertEqual(tab_labels, expected)

        self.window.navigate("Home")
        self.wait(lambda: self.window.job is None)
        home = self.window.pages["Home"]
        compress_chip = next(
            b for b in self.widgets(home.quick_grid, Gtk.Button)
            if b.get_tooltip_text() == "Compress PDF"
        )
        compress_chip.emit("clicked")
        self.wait(lambda: self.window.job is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Documents")
        self.assertEqual(self.window.pages["Documents"].views.get_visible_child_name(), "compress")

        self.window.navigate("Home")
        self.wait(lambda: self.window.job is None)
        fmt_chip = next(
            b for b in self.widgets(home.quick_grid, Gtk.Button)
            if b.get_tooltip_text() == "JSON / TOML"
        )
        fmt_chip.emit("clicked")
        self.wait(lambda: self.window.job is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Dev Tools")
        self.assertEqual(self.window.pages["Dev Tools"].views.get_visible_child_name(), "format")

        pdf = self.home / "doc.pdf"
        pdf.write_bytes(b"%PDF")
        png = self.home / "photo.png"
        png.write_bytes(b"PNG")
        js = self.home / "data.json"
        js.write_text("{}")
        folder = self.home / "sub"
        folder.mkdir()
        misc = self.home / "notes.bin"
        misc.write_bytes(b"123")
        self.assertIn("Compress PDF", [a[0] for a in self.window.drop_actions_for(pdf)])
        self.assertIn("Strip EXIF", [a[0] for a in self.window.drop_actions_for(png)])
        self.assertIn("Format / Validate in Dev Tools", [a[0] for a in self.window.drop_actions_for(js)])
        self.assertIn("Organize Files", [a[0] for a in self.window.drop_actions_for(folder)])
        self.assertIn("Verify SHA-256 Hash in Dev Tools", [a[0] for a in self.window.drop_actions_for(misc)])

    def test_notes_tag_filtering(self):
        from ame_toolkit.core.workspace import save_note
        from gi.repository import Gtk

        save_note("Prompt notes #prompt #ai")
        save_note("Resume checklist #job")
        self.window.navigate("Quick Notes")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Quick Notes"]
        text = self.page_text(page.results)
        self.assertIn("Prompt notes", text)
        self.assertIn("Resume checklist", text)
        tag_btn = next(
            b for b in self.widgets(page, Gtk.ToggleButton) if b.get_label() == "#job"
        )
        tag_btn.set_active(True)
        filtered = self.page_text(page.results)
        self.assertIn("Resume checklist", filtered)
        self.assertNotIn("Prompt notes", filtered)
        self.assertIs(page._tag_buttons["job"], tag_btn)
        tag_btn.set_active(False)
        self.assertIn("Prompt notes", self.page_text(page.results))
        self.assertIs(page._tag_buttons["job"], tag_btn)

        export_path = self.home / "notes-export.md"
        class FakeFile:
            def get_path(self):
                return str(export_path)
        def fake_save(dialog, _win, _cancel, callback):
            callback(dialog, None)
        with patch.object(Gtk.FileDialog, "save", fake_save), \
                patch.object(Gtk.FileDialog, "save_finish", return_value=FakeFile()):
            page.export_markdown()
        self.assertIn("Resume checklist", export_path.read_text(encoding="utf-8"))

    def test_devtools_tabs_paste_and_toml(self):
        from gi.repository import Gtk

        self.window.navigate("Dev Tools")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Dev Tools"]
        for tab in ("hash", "format", "encode", "diff", "generate"):
            page.views.set_visible_child_name(tab)
            self.assertEqual(page.views.get_visible_child_name(), tab)
        self.assertFalse(any(
            w.has_css_class("storage-switcher") for w in self.widgets(page, Gtk.StackSwitcher)
        ))
        labels = [b.get_label().replace("_", "") for b in self.widgets(page, Gtk.Button) if b.get_label()]
        self.assertIn("Paste", labels)
        self.assertIn("Paste before", labels)
        self.assertIn("Paste after", labels)
        page._fmt_input.get_buffer().set_text('name = "ame"\n')
        page._validate_toml()
        self.assertIn("Valid TOML", page._fmt_status.get_text())
        self.assertIn('"name": "ame"', page._fmt_output.get_buffer().get_text(
            page._fmt_output.get_buffer().get_start_iter(),
            page._fmt_output.get_buffer().get_end_iter(),
            True,
        ))

    def test_projects_terminal_and_copy_actions(self):
        from ame_toolkit.core.workspace import add_project

        project = self.home / "repo"
        project.mkdir()
        add_project(project)
        self.window.navigate("Projects")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Projects"]
        with patch("ame_toolkit.workspace.workspace.detect_terminal", return_value=["/usr/bin/kitty"]), \
                patch("ame_toolkit.workspace.subprocess.Popen") as popen:
            self.activate_row(page.results, "Open in Terminal")
            popen.assert_called_once()
            self.assertEqual(popen.call_args.kwargs["cwd"], project)
        self.activate_row(page.results, "Copy path")
        self.wait(lambda: True)

    def test_documents_save_extracted_uses_cached_text(self):
        page = self.window.pages["Documents"]
        page._extract_source = self.home / "sample.pdf"
        page._extracted_text = "cached output"
        out = self.home / "saved.txt"
        with patch("ame_toolkit.media_ui.extract_text") as extract_mock, \
                patch("ame_toolkit.media_ui._save_file", side_effect=lambda _w, _t, _n, _fn, _p, cb, **_kw: cb(out)):
            page._save_extracted()
            self.wait(lambda: self.window.job is None)
            extract_mock.assert_not_called()
        self.assertEqual(out.read_text(encoding="utf-8"), "cached output")

    def test_milestone4_pages_and_drop_routes(self):
        from pathlib import Path

        for name in ("Archives", "File Inspector", "Media"):
            self.window.navigate(name)
            self.wait(lambda: self.window.job is None)
            self.assertEqual(self.window.stack.get_visible_child_name(), name)

        zip_actions = [a[0] for a in self.window.drop_actions_for(Path("/tmp/a.zip"))]
        self.assertIn("Inspect Archive", zip_actions)
        docx_actions = [a[0] for a in self.window.drop_actions_for(Path("/tmp/a.docx"))]
        self.assertIn("Convert to PDF", docx_actions)
        mp4_actions = [a[0] for a in self.window.drop_actions_for(Path("/tmp/a.mp4"))]
        self.assertIn("Extract Audio", mp4_actions)
        csv_actions = [a[0] for a in self.window.drop_actions_for(Path("/tmp/a.csv"))]
        self.assertIn("Format / Validate in Dev Tools", csv_actions)

        dev = self.window.pages["Dev Tools"]
        for tab in ("csv", "regex", "text"):
            dev.views.set_visible_child_name(tab)
            self.assertEqual(dev.views.get_visible_child_name(), tab)
        docs = self.window.pages["Documents"]
        for tab in ("office", "split", "pdf_images", "protect"):
            docs.views.set_visible_child_name(tab)
            self.assertEqual(docs.views.get_visible_child_name(), tab)

    def test_lazy_pages_theme_toggle_and_settings_backends(self):
        from ame_toolkit.core.archives import ArchiveEntry, ArchiveInfo
        from pathlib import Path

        fresh = self.app.get_active_window()
        self.assertEqual(set(fresh.pages.keys()), {"Home"})
        self.assertNotIn("Documents", fresh.pages)
        fresh.navigate("Documents")
        self.wait(lambda: fresh.job is None)
        self.assertIn("Documents", fresh.pages)

        self.window.pages["Settings"].update(appearance="light")
        self.assertTrue(self.window.has_css_class("theme-light"))
        self.assertFalse(self.window.has_css_class("theme-dark"))
        self.window.toggle_theme()
        self.assertTrue(self.window.has_css_class("theme-dark"))
        self.assertFalse(self.window.has_css_class("theme-light"))
        self.window.toggle_theme()
        self.assertTrue(self.window.has_css_class("theme-light"))

        self.window.navigate("Settings")
        self.wait(lambda: self.window.job is None)
        settings_text = self.page_text(self.window.pages["Settings"])
        self.assertIn("Installed backends & sandbox", settings_text)
        self.assertIn("Bubblewrap sandbox (bwrap)", settings_text)

        self.window.navigate("Archives")
        self.wait(lambda: self.window.job is None)
        arch = self.window.pages["Archives"]
        many = tuple(ArchiveEntry(f"file_{i}.txt", 10, False) for i in range(600))
        info = ArchiveInfo(Path("/tmp/big.zip"), "zip", 1000, 6000, 600, many)
        with patch("ame_toolkit.workbench_ui.inspect_archive", return_value=info):
            arch.load_archive(Path("/tmp/big.zip"))
            self.wait(lambda: self.window.job is None)
        self.assertIn("Showing first 500 of 600 entries", self.page_text(arch._extract_result))

    def test_settings_distinguishes_missing_backends_from_unusable_sandbox(self):
        from gi.repository import Adw

        bins = {"bwrap", "7z", "ffmpeg"}
        def fake_tool(name):
            return f"/usr/bin/{name}" if name in bins else None

        with patch("ame_toolkit.core.sandbox.system_tool", side_effect=fake_tool), \
                patch("ame_toolkit.core.pdftools.system_tool", side_effect=fake_tool), \
                patch("ame_toolkit.core.sandbox.bwrap_path", return_value="/usr/bin/bwrap"), \
                patch("ame_toolkit.core.sandbox.is_bwrap_available", return_value=False):
            self.window.navigate("Settings")
            self.click(self.window.pages["Settings"], "Refresh status")

        statuses = {
            row.get_title(): row.get_subtitle()
            for row in self.widgets(self.window.pages["Settings"], Adw.ActionRow)
        }
        self.assertIn("Installed but unavailable", statuses["Bubblewrap sandbox (bwrap)"])
        self.assertEqual(statuses["7-Zip (7z)"], "Installed · requires working Bubblewrap")
        self.assertEqual(statuses["FFmpeg (ffmpeg/ffprobe)"], "Missing (install: ffmpeg)")
        self.assertEqual(statuses["RAR (unrar)"], "Missing (install: unrar)")

    def test_v202_ergonomics_chaining_queues_palette_and_tarbomb(self):
        from pathlib import Path
        from gi.repository import Gtk
        from ame_toolkit.core.archives import ArchiveEntry, ArchiveInfo
        from ame_toolkit.settings import load
        from ame_toolkit.widgets import result_card

        out_pdf = self.home / "report.pdf"
        out_pdf.write_bytes(b"%PDF-1.4")

        self.window.navigate("Documents")
        self.wait(lambda: self.window.job is None)
        docs = self.window.pages["Documents"]
        card = result_card(
            self.window,
            out_pdf,
            title="Saved compressed PDF",
            before_bytes=1000,
            after_bytes=260,
            next_steps=docs._pdf_next_steps(out_pdf, include_compress=False),
        )
        text = self.page_text(card)
        self.assertIn("-74%", text)
        self.assertIn("report.pdf", text)
        self.click(card, "Protect →")
        self.wait(lambda: self.window.job is None)
        self.assertEqual(docs.views.get_visible_child_name(), "protect")
        self.assertEqual(docs._sec_src, out_pdf)

        a = self.home / "a.pdf"
        b = self.home / "b.pdf"
        c = self.home / "c.pdf"
        for f in (a, b, c):
            f.write_bytes(b"%PDF")
        docs._set_merge_sources((a, b, c))
        docs._move_merge_source(2, -1)
        self.assertEqual(docs._merge_sources, (a, c, b))
        docs._remove_merge_source(0)
        self.assertEqual(docs._merge_sources, (c, b))

        arch = self.window.pages["Archives"]
        flat_entries = (ArchiveEntry("one.txt", 10, False), ArchiveEntry("two.txt", 10, False))
        flat_info = ArchiveInfo(self.home / "flat.zip", "zip", 100, 20, 2, flat_entries)
        with patch("ame_toolkit.workbench_ui.inspect_archive", return_value=flat_info):
            arch.load_archive(self.home / "flat.zip")
            self.wait(lambda: self.window.job is None)
        self.assertEqual(arch._extract_dest, self.home)
        self.assertTrue(arch._extract_btn.is_sensitive())
        self.assertIn("Flat archive (2 loose top-level items)", self.page_text(arch._extract_result))

        img_page = self.window.pages["Images"]
        pic = self.home / "pic.png"
        pic.write_bytes(b"PNG")
        img_page._set_sources((pic,))
        self.assertEqual(img_page._output_dir, self.home)

        self.window.activate_action("win.palette", None)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        search = next(self.widgets(dialog, Gtk.SearchEntry))
        search.set_text("merge pdf")
        self.wait(lambda: True)
        search.emit("activate")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Documents")
        self.assertEqual(docs.views.get_visible_child_name(), "merge")
        self.assertEqual(load().recent_tools[0], "sub:docs:merge")

        self.window.activate_action("win.palette", None)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog2 = self.window.get_visible_dialog()
        listbox = next(self.widgets(dialog2, Gtk.ListBox))
        first = listbox.get_row_at_index(0)
        self.assertEqual(first.get_name(), "sub:docs:merge")
        dialog2.force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)

    def test_drop_review_orders_five_pdfs_removes_items_and_retains_selection(self):
        from gi.repository import Gtk
        from ame_toolkit.core.pdftools import extract_text
        from ame_toolkit.selection_ui import SelectionDialog
        from tests.test_media import _make_text_pdf

        docs = self.window.pages["Documents"]
        self.window.navigate_tab("Documents", "compress")
        paths = tuple(self.home / f"Résumé {i}.pdf" for i in range(5))
        for index, path in enumerate(paths):
            _make_text_pdf(path, f"Page {index}")
        originals = [path.read_bytes() for path in paths]
        extra = self.home / "missing.pdf"
        with patch("ame_toolkit.core.sandbox.system_tool", side_effect=lambda name: f"/usr/bin/{name}"), \
                patch("ame_toolkit.core.sandbox.is_bwrap_available", return_value=True):
            self.assertTrue(docs._handle_drop((*paths, extra, paths[0])))
            self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
            review = self.window.get_visible_dialog()
            self.wait(lambda: not review._checking)
        self.assertIsNone(docs._compress_source)
        self.assertIn("6 selected", review.summary.get_text())
        self.assertIn("duplicate", review.notice.get_text())
        row = review.queue.get_last_child().get_first_child().get_row_at_index(5)
        self.assertIn("Path not found", row.get_subtitle())
        next(btn for btn in self.widgets(row, Gtk.Button) if btn.get_tooltip_text() == "Remove").emit("clicked")
        row = review.queue.get_last_child().get_first_child().get_row_at_index(1)
        next(btn for btn in self.widgets(row, Gtk.Button) if btn.get_tooltip_text() == "Move up").emit("clicked")
        self.activate_row(review, "Merge PDFs")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        expected = paths[1], paths[0], *paths[2:]
        self.assertEqual(docs._merge_sources, expected)
        self.assertEqual(docs.views.get_visible_child_name(), "merge")
        if shutil.which("pdfunite") and shutil.which("pdftotext"):
            merged = self.home / "Merged.pdf"
            with patch("ame_toolkit.media_ui._save_file",
                       side_effect=lambda *args, **kwargs: args[5](merged)):
                docs._run_merge()
            self.wait(lambda: self.window.job is None)
            self.assertEqual(extract_text(merged).split(), "Page 1 Page 0 Page 2 Page 3 Page 4".split())
            self.assertEqual([path.read_bytes() for path in paths], originals)
        self.window.selection_btn.emit("clicked")
        self.wait(lambda: self.window.get_visible_dialog() is review)
        self.assertEqual(tuple(item.source for item in review._items), expected)
        self.click(review, "Clear selection")
        self.assertFalse(review.has_selection)

    def test_mixed_drop_shows_subset_counts_and_fits_both_themes(self):
        from gi.repository import Adw, Gtk
        from ame_toolkit.selection_ui import SelectionDialog

        self.window.unmaximize()
        self.window.set_default_size(320, 420)
        self.wait(lambda: self.window.get_width() <= 320)
        photo = self.home / ("A very long photo title with spaces " * 3 + "猫.png")
        photo.write_bytes(b"photo")
        other = self.home / "data.bin"
        other.write_bytes(b"123")
        folders = self.home / "one folder", self.home / "two folders"
        for folder in folders:
            folder.mkdir()
        mix = (photo, folders[0], other, folders[1])
        with patch("ame_toolkit.selection_ui.check_image_tools", return_value=True):
            self.window.route_dropped_paths(mix)
            self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
            review = self.window.get_visible_dialog()
            self.wait(lambda: not review._checking)
        self.assertIn("2 files, 2 folders · 8 B", review.summary.get_text())
        self.assertIn("excludes folder contents", review.notice.get_text())
        subset = next(row for row in self.widgets(review.actions, Adw.ActionRow)
                      if row.get_title() == "Resize images")
        self.assertEqual(subset.get_tooltip_text(), "1 image of 4 selected")
        for theme in ("light", "dark"):
            if not self.window.has_css_class(f"theme-{theme}"):
                self.window.toggle_theme()
            self.wait(lambda: self.window.has_css_class(f"theme-{theme}"))
            self.assertTrue(review.get_mapped())
            scroll = next(self.widgets(review, Gtk.ScrolledWindow))
            self.assertLessEqual(scroll.get_hadjustment().get_upper(),
                                 scroll.get_hadjustment().get_page_size() + 1)
        self.activate_row(review, "Create archive")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(self.window.pages["Archives"]._create_sources, mix)

    def test_drop_photos_resizes_the_whole_batch(self):
        from ame_toolkit.core.imagetools import check_image_tools
        if not check_image_tools():
            self.skipTest("Pillow is required for image processing")
        from PIL import Image
        from ame_toolkit.selection_ui import SelectionDialog

        photos = self.home / "写真 one.png", self.home / "photo two.png"
        for photo in photos:
            Image.new("RGB", (64, 32), "cyan").save(photo)
        output = self.home / "Copies"
        self.window.route_dropped_paths(photos)
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
        review = self.window.get_visible_dialog()
        self.wait(lambda: not review._checking)
        self.activate_row(review, "Resize images")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        images = self.window.pages["Images"]
        self.assertEqual(images._sources, photos)
        images._set_output_dir(output)
        images._max_size.set_value(16)
        images._run_convert()
        self.wait(lambda: self.window.job is None)
        scaled = sorted(output.glob("*.png"))
        self.assertEqual(len(scaled), 2)
        for path in scaled:
            with Image.open(path) as image:
                self.assertEqual(image.size, (16, 8))
        for path in photos:
            with Image.open(path) as image:
                self.assertEqual(image.size, (64, 32))

    def test_large_selection_can_reach_and_edit_later_entries(self):
        from gi.repository import Gtk
        from ame_toolkit.selection_ui import SelectionDialog

        paths = tuple(self.home / f"file{i}.txt" for i in range(24))
        for path in paths:
            path.touch()
        self.window.route_dropped_paths(paths)
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
        review = self.window.get_visible_dialog()
        self.wait(lambda: not review._checking)
        self.click(review.queue, "Next")
        row = review.queue.get_last_child().get_first_child().get_row_at_index(3)
        self.assertEqual(row.get_title(), "file23.txt")
        next(btn for btn in self.widgets(row, Gtk.Button) if btn.get_tooltip_text() == "Remove").emit("clicked")
        self.assertEqual(tuple(item.source for item in review._items), paths[:-1])

    def test_open_with_and_ctrl_v_append_all_local_files_to_review(self):
        from gi.repository import Gdk, Gio, GLib
        from ame_toolkit.selection_ui import SelectionDialog

        paths = tuple(self.home / name for name in ("Résumé 1.pdf", "a file.pdf", "猫.png", "path with spaces.txt"))
        for path in paths:
            path.touch()
        self.app.open([Gio.File.new_for_path(str(path)) for path in paths[:2]], "")
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
        review = self.window.get_visible_dialog()
        self.wait(lambda: not review._checking)
        self.assertEqual(tuple(item.source for item in review._items), paths[:2])

        clipboard = Gdk.Display.get_default().get_clipboard()
        self.addCleanup(clipboard.set_content, None)
        for mime, path in zip(("text/uri-list", "x-special/gnome-copied-files"), paths[2:]):
            prefix = "copy\n" if mime == "x-special/gnome-copied-files" else ""
            data = GLib.Bytes.new(f"{prefix}{path.as_uri()}\n".encode())
            clipboard.set_content(Gdk.ContentProvider.new_for_bytes(mime, data))
            self.assertTrue(self.window._on_window_key(None, Gdk.KEY_v, 0, Gdk.ModifierType.CONTROL_MASK))
            self.wait(lambda: any(item.source == path for item in review._items))
        self.assertEqual(tuple(item.source for item in review._items), paths)

    def test_ctrl_o_requests_multiple_files_and_add_more_can_choose_folders(self):
        from gi.repository import Gio, Gtk
        from ame_toolkit.selection_ui import SelectionDialog

        paths = self.home / "A file.pdf", self.home / "B file.pdf"
        for path in paths:
            path.touch()
        folder = self.home / "A folder"
        folder.mkdir()

        def picker_result(*selected):
            model = Gio.ListStore.new(Gio.File)
            for path in selected:
                model.append(Gio.File.new_for_path(str(path)))
            return model

        with patch.object(Gtk, "FileDialog") as factory:
            picker = factory.return_value
            picker.open_multiple.side_effect = lambda parent, cancel, done: done(picker, None)
            picker.open_multiple_finish.return_value = picker_result(*paths)
            self.window.activate_action("win.open_file", None)
            picker.open_multiple.assert_called_once()
            self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
            review = self.window.get_visible_dialog()
            self.wait(lambda: not review._checking)
            picker.select_multiple_folders.side_effect = lambda parent, cancel, done: done(picker, None)
            picker.select_multiple_folders_finish.return_value = picker_result(folder)
            review.pick_folders()
            picker.select_multiple_folders.assert_called_once()
            self.wait(lambda: not review._checking)

        self.assertEqual(tuple(item.source for item in review._items), (*paths, folder))

    def test_home_drop_target_receives_the_complete_gtk_file_list(self):
        from gi.repository import Gdk, Gio, Gtk
        from ame_toolkit.selection_ui import SelectionDialog

        files = self.home / "one folder", self.home / "two folders"
        for folder in files:
            folder.mkdir()
        card = next(widget for widget in self.widgets(self.window.pages["Home"].hero, Gtk.Box)
                    if widget.has_css_class("drop-card"))
        target = next(controller for controller in card.observe_controllers()
                      if isinstance(controller, Gtk.DropTarget))
        payload = Gdk.FileList.new_from_list([Gio.File.new_for_path(str(path)) for path in files])
        self.assertTrue(target.emit("drop", payload, 0., 0.))
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), SelectionDialog))
        review = self.window.get_visible_dialog()
        self.wait(lambda: not review._checking)
        self.assertEqual(tuple(item.source for item in review._items), files)

    def test_extract_frames_route_preview_navigation_export_and_layout(self):
        from gi.repository import Gdk, Gtk
        from ame_toolkit.core.frames import preview_frame
        from ame_toolkit.core.jobs import Job
        from tests.test_frames import HAVE_VIDEO_TOOLS, make_video

        if not HAVE_VIDEO_TOOLS:
            self.skipTest("FFmpeg and FFprobe are required")
        video = make_video(self.home / "Movie scene.mp4", rate=10, duration=4)
        matches = {action[0]: action for action in self.window.drop_actions_for(video)}
        matches["Extract Frames"][4]()
        images = self.window.pages["Images"]
        panel = images.frames
        self.assertEqual(images.views.get_visible_child_name(), "frames")
        self.assertEqual([images.views.get_page(images.views.get_child_by_name(name)).get_title()
                          for name in ("frames", "convert", "strip")],
                         ["Extract Frames", "Convert Images", "Strip Metadata"])
        self.wait(lambda: panel.index is not None and panel.shown == (0, 0.0))
        self.assertIn("96 × 64", panel.metadata.get_text())
        self.assertIn("40 frames", panel.metadata.get_text())
        self.assertIsInstance(panel.picture.get_paintable(), Gdk.Texture)

        panel._seek(0.3)
        panel._seek(1.2)
        self.wait(lambda: panel.shown == (12, 1.2))
        self.click(panel, "Play preview")
        self.wait(lambda: panel.shown is not None and panel.shown[0] > 12)
        self.click(panel, "Pause preview")

        panel.jump.set_text("2.500")
        self.click(panel, "Jump")
        self.wait(lambda: panel.shown == (25, 2.5))
        self.click(panel, "Previous frame")
        self.wait(lambda: panel.shown == (24, 2.4))
        self.click(panel, "Next frame")
        self.wait(lambda: panel.shown == (25, 2.5))

        self.click(panel, "Save current frame")
        self.wait(lambda: self.window.job is None)
        output = self.home / "Movie scene_frames" / "frame_000001.png"
        data, _ = preview_frame(panel.info, panel.index, 25, 0, Job())
        self.assertEqual(output.read_bytes(), data)
        self.assertIn("1 image", self.page_text(panel.results))

        from ame_toolkit.core.frames import FrameEstimate

        panel.mode.set_selected(1)
        with patch.object(panel, "_estimate", return_value=FrameEstimate(1500, 4096, 10**10)):
            self.click(panel, "Extract frames")
            self.wait(lambda: self.window.get_visible_dialog() is not None)
            dialog = self.window.get_visible_dialog()
            self.assertEqual(dialog.get_heading(), "Start a large extraction?")
            self.click(dialog, "Cancel")
            self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(list(output.parent.glob("*.png")), [output])
        panel.mode.set_selected(0)

        for theme in ("light", "dark"):
            if not self.window.has_css_class(f"theme-{theme}"):
                self.window.toggle_theme()
            self.wait(lambda: self.window.has_css_class(f"theme-{theme}"))
            self.assertTrue(panel.picture.get_mapped())
        left = panel.layout.get_first_child()
        right = left.get_next_sibling()
        self.wait(lambda: right.compute_bounds(panel.layout)[1].get_x() > 0)
        self.window.unmaximize()
        self.window.set_default_size(360, 650)
        self.wait(lambda: self.window.get_width() <= 360)
        self.wait(lambda: right.compute_bounds(panel.layout)[1].get_y() > left.get_height())
        self.wait(lambda: panel.layout.get_width() <= self.window.get_width())
        self.assertFalse(images._image_settings.get_visible())
        self.assertEqual(images.get_policy()[0], Gtk.PolicyType.NEVER)

    def test_frame_playback_waits_through_gap_and_resumes_without_extra_decodes(self):
        from pathlib import Path
        from ame_toolkit import frames_ui
        from tests.test_frames import HAVE_VIDEO_TOOLS, make_video

        if not HAVE_VIDEO_TOOLS:
            self.skipTest("FFmpeg and FFprobe are required")
        video = make_video(self.home / "long gap.mkv", rate=1, duration=20, frames=3, codec="ffv1",
                           filters="setpts='5*N'")
        self.window.navigate_tab("Images", "frames")
        panel = self.window.pages["Images"].frames
        panel.load_video(Path(video))
        self.wait(lambda: panel.index is not None and panel.shown == (0, 0))
        clock = [100.0]
        with patch.object(frames_ui, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(frames_ui, "preview_frame", wraps=frames_ui.preview_frame) as decode:
            self.click(panel, "Play preview")
            clock[0] = 101
            until = time.monotonic() + 0.25
            self.wait(lambda: time.monotonic() >= until)
            self.assertEqual(decode.call_count, 0)
            self.assertEqual(panel.shown, (0, 0))
            self.click(panel, "Pause preview")
            clock[0] = 106
            self.click(panel, "Play preview")
            clock[0] = 109
            until = time.monotonic() + 0.15
            self.wait(lambda: time.monotonic() >= until)
            self.assertEqual(decode.call_count, 0)
            clock[0] = 110
            self.wait(lambda: panel.shown == (1, 5))
            self.assertEqual(decode.call_count, 1)
            panel.stop_playback()

    def test_timeline_decoding_serializes_rapid_requests_and_cancels_on_destroy(self):
        from threading import Event, Lock
        from ame_toolkit import frames_ui
        from tests.test_frames import HAVE_VIDEO_TOOLS, make_video

        if not HAVE_VIDEO_TOOLS:
            self.skipTest("FFmpeg and FFprobe are required")
        video = make_video(self.home / "rapid.mp4", duration=4)
        self.window.navigate_tab("Images", "frames")
        panel = self.window.pages["Images"].frames
        panel.load_video(video)
        self.wait(lambda: panel.index is not None and panel.shown == (0, 0))

        active = peak = 0
        lock = Lock()
        cancelled = Event()
        finished = Event()
        decoder = frames_ui.preview_frame

        def preview(info, index, number, timestamp, job):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if number in (20, 50):
                    job.cancelled.wait(3)
                    cancelled.set()
                    time.sleep(0.12)
                    job.check()
                return decoder(info, index, number, timestamp, job)
            finally:
                with lock:
                    active -= 1
                if number == 50:
                    finished.set()

        with patch.object(frames_ui, "preview_frame", side_effect=preview) as requests:
            panel._request(20, panel.index.time(20), debounce=False)
            self.wait(lambda: requests.call_count == 1)
            panel.timeline.set_value(panel.index.time(30))
            panel.timeline.set_value(panel.index.time(40))
            self.wait(lambda: panel.shown and panel.shown[0] == 40)
            self.assertTrue(cancelled.is_set())
            self.assertEqual([call.args[2] for call in requests.call_args_list], [20, 40])
            self.assertEqual(peak, 1)
            scratch = panel.index.path.parent
            panel._request(50, panel.index.time(50), debounce=False)
            self.wait(lambda: requests.call_count == 3)
            self.window.destroy()
            self.wait(lambda: panel._closed and finished.is_set())
            self.assertTrue(requests.call_args.args[-1].cancelled.is_set())
            self.wait(lambda: not scratch.exists())

    def test_avi_keyboard_steps_to_missing_timestamp_and_stale_source_invalidates_ui(self):
        from gi.repository import Gdk, Gtk
        from tests.test_frames import HAVE_VIDEO_TOOLS, make_video

        if not HAVE_VIDEO_TOOLS:
            self.skipTest("FFmpeg and FFprobe are required")
        video = make_video(self.home / "B frames.avi", frames=20, extra=("-bf", "2"))
        self.window.navigate_tab("Images", "frames")
        page = self.window.pages["Images"]
        self.assertTrue(page._handle_drop((video,)))
        panel = page.frames
        self.wait(lambda: panel.index is not None and panel.shown == (0, 0))
        self.assertFalse(panel.index.timing_exact)
        panel._request(18, panel.index.time(18), debounce=False)
        self.wait(lambda: panel.shown and panel.shown[0] == 18)
        panel.picture.grab_focus()
        keys = next(control for control in panel.picture.get_parent().get_parent().observe_controllers()
                    if isinstance(control, Gtk.EventControllerKey))
        self.assertTrue(keys.emit("key-pressed", Gdk.KEY_Right, 0, Gdk.ModifierType(0)))
        self.wait(lambda: panel.shown and panel.shown[0] == 19)
        self.assertFalse(panel.following.is_sensitive())
        self.assertTrue(keys.emit("key-pressed", Gdk.KEY_Left, 0, Gdk.ModifierType(0)))
        self.wait(lambda: panel.shown and panel.shown[0] == 18)
        twin = self.home / "twin.avi"
        shutil.copy2(video, twin)
        twin.replace(video)
        self.click(panel, "Save current frame")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.assertIn("Reload the video", self.window.get_visible_dialog().get_body())
        self.assertIsNone(panel.index)
        self.assertIsNone(panel.picture.get_paintable())
        self.assertFalse(panel.save.is_sensitive())
        self.assertFalse((self.home / "B frames_frames").exists())

    def test_convert_entry_points_reset_resize_and_tab_edits_are_preserved(self):
        from gi.repository import Gtk

        photo = self.home / "example.png"
        photo.touch()
        page = self.window.pages["Images"]
        page.open_resize((photo,))
        page._width.set_value(320)
        convert = next(action[4] for action in self.window.drop_actions_for(photo) if action[0] == "Convert Format")
        convert()
        self.assertFalse(page._resize_enabled.get_active())
        self.assertEqual(page._width.get_value(), 0)
        self.assertEqual(page._fmt_row.get_selected(), 0)

        page._resize_enabled.set_active(True)
        page._width.set_value(640)
        page.views.set_visible_child_name("strip")
        page.views.set_visible_child_name("convert")
        self.assertTrue(page._resize_enabled.get_active())
        self.assertEqual(page._width.get_value(), 640)

        self.window.open_palette()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        search = next(self.widgets(self.window.get_visible_dialog(), Gtk.SearchEntry))
        search.set_text("convert images")
        self.wait(lambda: any(row.get_name() == "sub:images:convert"
                              for row in self.widgets(self.window.get_visible_dialog(), Gtk.ListBoxRow)))
        search.emit("activate")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertFalse(page._resize_enabled.get_active())

        page.open_resize((photo,))
        other = self.home / "another.png"
        other.touch()
        self.window.route_dropped_paths((photo, other))
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        review = self.window.get_visible_dialog()
        self.wait(lambda: not review._checking)
        self.activate_row(review, "Convert format")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(page._sources, (photo, other))
        self.assertFalse(page._resize_enabled.get_active())

    def test_indexed_long_gap_range_requires_confirmation_in_gtk(self):
        from ame_toolkit.frames_ui import Sampling
        from tests.test_frames import HAVE_VIDEO_TOOLS, make_gap_video

        if not HAVE_VIDEO_TOOLS:
            self.skipTest("FFmpeg and FFprobe are required")
        video = make_gap_video(self.home / "wide gap.mp4")
        self.window.navigate_tab("Images", "frames")
        panel = self.window.pages["Images"].frames
        panel.load_video(video)
        self.wait(lambda: panel.index is not None and panel.shown == (0, 0))
        panel.mode.set_selected(Sampling.RANGE)
        panel.end.set_text("10.5")
        self.assertIn("Images · 1,050", panel.summary.get_text())
        self.click(panel, "Extract frames")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.assertEqual(self.window.get_visible_dialog().get_heading(), "Start a large extraction?")
        self.click(self.window.get_visible_dialog(), "Cancel")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertFalse((self.home / "wide gap_frames").exists())

    def test_workflows_home_palette_and_narrow_themes(self):
        from gi.repository import Gtk

        home = self.window.pages["Home"]
        home.refresh_workflows()
        self.wait(lambda: self.window.job is None)
        labels = [lbl.get_label() for lbl in self.widgets(home.workflows_grid, Gtk.Label)]
        self.assertIn("Prepare Resume", labels)
        self.assertIn("Share Project", labels)

        from gi.repository import Gdk
        from ame_toolkit.core.workflows import BUILTIN_WORKFLOWS, symbolic_icon

        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        for wf in BUILTIN_WORKFLOWS:
            self.assertFalse(wf.icon.endswith("-symbolic"), wf.icon)
            self.assertTrue(theme.has_icon(symbolic_icon(wf.icon)), symbolic_icon(wf.icon))

        self.window.open_palette()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        search = next(self.widgets(dialog, Gtk.SearchEntry))
        search.set_text("gaming clip")
        self.wait(lambda: any(row.get_name() == "workflow:prepare-gaming-clip"
                              for row in self.widgets(dialog, Gtk.ListBoxRow)))
        search.emit("activate")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Workflows")

        page = self.window.pages["Workflows"]
        for appearance in ("dark", "light"):
            if self.window.has_css_class("theme-dark") != (appearance == "dark"):
                self.window.toggle_theme()
            self.window.set_default_size(360, 680)
            self.wait(lambda: self.window.split.get_collapsed())
            self.assertEqual(self.window.stack.get_visible_child_name(), "Workflows")
            self.assertTrue(page.is_visible())

    def test_target_size_compression_ui_and_batch_retry(self):
        from gi.repository import Gtk
        from ame_toolkit.core.jobs import BatchFailure, BatchResult

        self.window.navigate_tab("Documents", "compress")
        docs = self.window.pages["Documents"]
        docs._compress_mode_row.set_selected(1)
        self.wait(lambda: docs._pdf_target_row.get_visible())
        docs._pdf_target_row.set_selected(5)  # Custom
        self.wait(lambda: docs._pdf_custom_val.get_visible())

        self.window.navigate_tab("Images", "target")
        images = self.window.pages["Images"]
        self.wait(lambda: images._img_target_row.get_visible())
        images._img_target_row.set_selected(5)  # Custom
        self.wait(lambda: images._img_custom_val.get_visible())

        retried = []
        failed_src = self.home / "bad.jpg"
        failed_src.write_bytes(b"bad")
        ok_out = self.home / "ok.jpg"
        ok_out.write_bytes(b"ok")
        batch = BatchResult(
            succeeded=((self.home / "good.jpg", (ok_out, 200, 100, False)),),
            failed=(BatchFailure(source=failed_src, error="unreadable image"),),
        )
        images._show_batch_results(
            "Compressed",
            batch,
            retry_callback=lambda fs: retried.extend(fs),
            target_bytes=50,
        )
        texts = [lbl.get_label() for lbl in self.widgets(images.results, Gtk.Label)]
        self.assertTrue(any("could not be reached" in t for t in texts))
        self.click(images.results, "Retry failed items")
        self.assertEqual(retried, [failed_src])

    def test_motion_springs_spatial_stacks_and_instant_shortcuts(self):
        from gi.repository import Adw, Gtk
        from ame_toolkit.widgets import animate_progress, animate_reveal

        gtk_settings = Gtk.Settings.get_default()
        orig_anim = bool(gtk_settings.get_property("gtk-enable-animations"))
        try:
            for enabled in (True, False):
                gtk_settings.set_property("gtk-enable-animations", enabled)
                card = Gtk.Label(label="Preview")
                revealer = animate_reveal(card)
                self.assertIsInstance(revealer, Gtk.Revealer)
                if not enabled:
                    self.assertTrue(revealer.get_reveal_child())
                    self.assertEqual(card.get_opacity(), 1.0)
                else:
                    self.assertEqual(revealer.get_transition_type(), Gtk.RevealerTransitionType.SLIDE_DOWN)
                    self.assertEqual(revealer.get_transition_duration(), 180)
                    # Clear any pending idle/spring cleanly before next iteration
                    if getattr(revealer, "_reveal_spring", None) is not None:
                        revealer._reveal_spring.skip()

                bar = Gtk.ProgressBar(fraction=0.1)
                first = animate_progress(bar, 0.8)
                second = animate_progress(bar, 0.35)
                if enabled:
                    self.assertIsInstance(first, Adw.SpringAnimation)
                    self.assertIsInstance(second, Adw.SpringAnimation)
                    active = getattr(bar, "_progress_spring", None)
                    if active is not None:
                        self.assertIs(active, second)
                        second.skip()
                    else:
                        self.assertAlmostEqual(bar.get_fraction(), 0.35, places=3)
                else:
                    self.assertIsNone(first)
                    self.assertIsNone(second)
                    self.assertAlmostEqual(bar.get_fraction(), 0.35, places=3)
                self.assertIsNone(getattr(bar, "_progress_spring", None))
        finally:
            gtk_settings.set_property("gtk-enable-animations", orig_anim)

        for name in ("Documents", "Images", "Archives", "Media", "Dev Tools", "File Inspector", "Storage"):
            page = self.window.pages[name]
            self.assertEqual(page.views.get_transition_type(), Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
            self.assertEqual(page.views.get_transition_duration(), 170)

        self.window.activate_action("win.page2", None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Organizer")
        self.assertEqual(self.window.stack.get_transition_type(), Gtk.StackTransitionType.NONE)
        self.assertEqual(self.window.stack.get_transition_duration(), 0)
        self.assertFalse(self.window.stack.get_transition_running())
        self.wait(lambda: self.window.job is None)

        self.window.activate_action("win.home_back", None)
        self.assertEqual(self.window.stack.get_visible_child_name(), "Home")
        self.assertEqual(self.window.stack.get_transition_type(), Gtk.StackTransitionType.NONE)
        self.assertEqual(self.window.stack.get_transition_duration(), 0)
        self.assertFalse(self.window.stack.get_transition_running())

    def test_animate_progress_interrupts_smoothly_without_snapping(self):
        from unittest.mock import MagicMock
        from gi.repository import Gtk
        from ame_toolkit.widgets import animate_progress

        gtk_settings = Gtk.Settings.get_default()
        orig_anim = bool(gtk_settings.get_property("gtk-enable-animations"))
        try:
            gtk_settings.set_property("gtk-enable-animations", True)
            bar = Gtk.ProgressBar(fraction=0.25)
            fake_prev = MagicMock()
            fake_prev.get_velocity.return_value = 1.75
            bar._progress_spring = fake_prev

            next_spring = animate_progress(bar, 0.8)
            fake_prev.get_velocity.assert_called_once()
            fake_prev.pause.assert_called_once()
            fake_prev.skip.assert_not_called()
            self.assertIsNotNone(next_spring)
            self.assertAlmostEqual(next_spring.get_value_from(), 0.25, places=3)
            self.assertAlmostEqual(next_spring.get_value_to(), 0.8, places=3)
            self.assertAlmostEqual(next_spring.get_initial_velocity(), 1.75, places=3)
            self.assertAlmostEqual(bar.get_fraction(), 0.8, places=3)
        finally:
            gtk_settings.set_property("gtk-enable-animations", orig_anim)

    def test_opaque_pages_stable_stack_and_skip_redundant_rebuilds(self):
        from unittest.mock import patch
        from gi.repository import Gtk

        home = self.window.pages["Home"]
        self.assertTrue(home.has_css_class("wb-page"))
        self.assertTrue(self.window.stack.get_hhomogeneous())
        self.assertTrue(self.window.stack.get_vhomogeneous())

        self.window.navigate("Workflows")
        wf_page = self.window.pages["Workflows"]
        self.assertTrue(wf_page.has_css_class("wb-page"))
        self.wait(lambda: self.window.job is None)

        with patch.object(wf_page, "_render_workflow_list") as render_list, \
                patch.object(wf_page, "_render_editor") as render_editor:
            wf_page.enter()
            render_list.assert_not_called()
            render_editor.assert_not_called()

        home.refresh_workflows()
        first_chip = home.workflows_grid.get_first_child()
        home.refresh_workflows()
        self.assertIs(home.workflows_grid.get_first_child(), first_chip)

        home.set_drives(self.window.drives)
        with patch.object(home, "set_drives") as set_drives:
            home.enter()
            set_drives.assert_not_called()
        self.wait(lambda: self.window.job is None)

        self.window.navigate("Home", instant=True)
        self.wait(lambda: self.window.job is None)
        with patch.object(self.window, "_animations_active", return_value=True), \
                patch.object(self.window.stack, "set_visible_child_full", wraps=self.window.stack.set_visible_child_full) as switch:
            self.window.navigate("Workflows")
            switch.assert_called_once_with("Workflows", Gtk.StackTransitionType.CROSSFADE)
            self.assertEqual(self.window.stack.get_transition_duration(), 90)
            self.wait(lambda: self.window.job is None)

    def test_corrupt_workflows_json_resilient_on_home_and_palette(self):
        from gi.repository import Gtk
        from ame_toolkit.core.workflows import workflows_file

        cfg = workflows_file()
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("{not valid json", encoding="utf-8")

        home = self.window.pages["Home"]
        home.refresh_workflows()
        self.assertIsNone(home.workflows_grid.get_first_child())

        self.window.activate_action("win.palette", None)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        listbox = next(self.widgets(dialog, Gtk.ListBox))
        self.assertIsNotNone(listbox.get_row_at_index(0))
        dialog.force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)

    def test_images_batch_results_passes_all_outputs_to_pdf_action(self):
        from ame_toolkit.core.jobs import BatchResult

        src1 = self.home / "one.jpg"
        src2 = self.home / "two.jpg"
        out1 = self.home / "one-out.jpg"
        out2 = self.home / "two-out.jpg"
        for p in (src1, src2, out1, out2):
            p.write_bytes(b"img")

        self.window.navigate("Images")
        self.wait(lambda: self.window.job is None)
        img_page = self.window.pages["Images"]
        batch = BatchResult(
            succeeded=((src1, (out1, 100, 50, True)), (src2, (out2, 100, 50, True))),
            failed=(),
        )
        img_page._show_batch_results("Compressed", batch, include_strip=False)
        self.click(img_page.results, "Images → PDF →")
        self.wait(lambda: self.window.job is None)
        docs = self.window.pages["Documents"]
        self.assertEqual(docs._image_sources, (out1, out2))

    def test_workflow_preview_and_crud_ui(self):
        from ame_toolkit.core import workflows

        src = self.home / "cv.docx"
        src.write_bytes(b"docx")
        self.window.navigate("Workflows")
        self.wait(lambda: self.window.job is None)
        wf_page = self.window.pages["Workflows"]
        wf_page.select_workflow("prepare-resume")
        wf_page._set_inputs((src,))
        wf_page._run_preview()
        self.wait(lambda: "Intermediate:" in self.page_text(wf_page._preview_box))
        preview_text = self.page_text(wf_page._preview_box)
        self.assertIn("Intermediate:", preview_text)
        self.assertIn("not saved to output folder", preview_text)

        dup = workflows.duplicate_workflow("prepare-resume", "Resume Copy")
        wf_page._reload_workflows(keep_selection=False, preferred_id=dup.id)
        self.assertEqual(wf_page._selected_id, dup.id)
        workflows.delete_workflow(dup.id)
        wf_page._reload_workflows(keep_selection=False)
        self.assertNotIn(dup.id, {w.id for w in wf_page._workflows})

    def test_job_tracker_empty_browse_add_filter_followup_stats_and_themes(self):
        from datetime import date
        from gi.repository import Adw, Gtk
        from ame_toolkit.core import jobtracker as jt

        # Browsing empty Job Tracker creates zero DB files on disk
        self.window.navigate("Job Tracker")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Job Tracker"]
        self.assertFalse(jt.jobs_path().exists())
        self.wait(lambda: page.pipeline_list.get_mapped() and page.pipeline_list.get_width() > 0)
        self.wait(lambda: "Track your job hunt privately" in self.page_text(page.pipeline_list))
        self.assertIn("Track your job hunt privately", self.page_text(page.pipeline_list))
        self.assertEqual(page._active_filter, "Active")

        self.click(page.tabs, "Statistics")
        self.wait(lambda: "No platform data yet" in self.page_text(page.platform_box))
        self.assertEqual(page.stat_cards["total"].get_text(), "0")
        for chart in (page.platform_box, page.resume_box, page.setup_box):
            self.assertFalse(list(self.widgets(chart, Gtk.ProgressBar)))
        self.assertIn("No platform data yet", self.page_text(page.platform_box))
        self.assertIn("No resume version data yet", self.page_text(page.resume_box))
        self.assertIn("No work setup data yet", self.page_text(page.setup_box))
        self.click(page.tabs, "Pipeline")

        # Palette exposes all Job Tracker entries
        self.window.open_palette()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        palette = self.window.get_visible_dialog()
        search = next(self.widgets(palette, Gtk.SearchEntry))
        search.set_text("job")
        self.wait(lambda: True)
        row_names = {r.get_name() for r in self.widgets(palette, Gtk.ListBoxRow) if r.get_child_visible()}
        for expected_id in ("Job Tracker", "sub:jobs:pipeline", "sub:jobs:add", "sub:jobs:followups", "sub:jobs:stats"):
            self.assertIn(expected_id, row_names)
        palette.force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)

        # Add a recent application via the normal form, alongside overdue and closed fixtures.
        today = date.today()
        self.click(page, "+ Add Application")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        add = self.window.get_visible_dialog()
        fields = {field.get_title(): field for field in self.widgets(add, Adw.EntryRow)}
        fields["Company *"].set_text("Initech")
        fields["Role *"].set_text("SOC Analyst")
        self.click(add, "Add")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(jt.list_applications()[0].company, "Initech")
        a1 = jt.add_application(
            "Globex Corp", "IT Support Specialist",
            platform="JobStreet", work_setup="Onsite", resume_version="CV-Support.pdf",
            applied_at=date.fromordinal(today.toordinal() - 16).isoformat(),
            follow_up_at=date.fromordinal(today.toordinal() - 1).isoformat(),
            today=today,
        )
        jt.add_application("Declined Ltd", "IT", status="Rejected", platform="Indeed")
        jt.add_application("Silent Ltd", "IT", status="Ghosted", platform="Indeed")
        page.reload()
        self.wait(lambda: page.summary_btns["total"].get_label() == "4 total")
        self.assertEqual(page.summary_btns["total"].get_label(), "4 total")
        self.assertEqual(page.summary_btns["active"].get_label(), "2 active")
        # Globex Corp is BOTH overdue and likely ghosted: must count as 1 unique follow-up, not 2
        self.assertEqual(page.summary_btns["followup"].get_label(), "1 need follow-up")
        # Default filter is Active (2 apps, no controls row inside GridView)
        self.assertEqual(page.pipeline_list.get_model().get_n_items(), 2)
        self.assertEqual(page._filter_buttons["Closed"].get_label(), "Closed (2)")
        page._filter_buttons["Closed"].emit("clicked")
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 2)
        self.assertIn("Declined Ltd", self.page_text(page.pipeline_list))
        self.assertIn("Silent Ltd", self.page_text(page.pipeline_list))
        page._filter_buttons["All"].emit("clicked")
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 4)

        # Resume dropdown filter
        res_idx = page._resume_options.index("CV-Support.pdf")
        page.resume_dropdown.set_selected(res_idx)
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 1)
        self.assertIn("Globex Corp", self.page_text(page.pipeline_list))
        page.resume_dropdown.set_selected(0)
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 4)

        # Debounced search
        page.search_entry.set_text("globex")
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 1)
        text = self.page_text(page.pipeline_list)
        self.assertIn("Globex Corp", text)
        self.assertNotIn("Initech", text)
        page.search_entry.set_text("")
        self.wait(lambda: "Initech" in self.page_text(page.pipeline_list))

        # Follow-Ups tab renders overdue + likely ghosted and inline follow-up works
        self.click(page.tabs, "Follow-Ups")
        self.wait(lambda: "Globex Corp" in self.page_text(page.followup_list))
        self.assertIn("Follow-up due", self.page_text(page.followup_list))
        self.click(page.followup_list, "Log Follow-Up")
        self.assertTrue(any(event.event_type == "follow_up" for event in jt.list_events(a1.id)))
        self.wait(lambda: page.summary_btns["followup"].get_label() == "0 need follow-up")
        self.assertEqual(page.summary_btns["followup"].get_label(), "0 need follow-up")

        # Wide Master-Detail side inspector updates status without opening a modal dialog
        self.window.set_default_size(1024, 740)
        self.wait(lambda: self.window.get_width() >= 900)
        self.click(page.tabs, "Pipeline")
        page.search_entry.set_text("globex")
        self.wait(lambda: any(b.get_mapped() and (b.get_tooltip_text() or "").startswith("Open details for Globex")
                              for b in self.widgets(page.pipeline_list, Gtk.Button)))
        self.click(page.pipeline_list, "Open details for Globex Corp — IT Support Specialist")
        self.wait(lambda: page.inspector_pane.get_visible())
        self.assertIsNone(self.window.get_visible_dialog())
        self.click(page.inspector_pane, "Interview")
        self.wait(lambda: jt.get_application(a1.id).status == "Interview")
        self.wait(lambda: page.summary_btns["interviews"].get_label() == "1 interview")
        self.assertEqual(page.summary_btns["interviews"].get_label(), "1 interview")
        page.close_inspector()
        self.assertFalse(page.inspector_pane.get_visible())

        self.click(page.tabs, "Statistics")
        self.wait(lambda: page.stat_cards["total"].get_text() == "4")
        self.assertEqual(page.stat_cards["total"].get_text(), "4")
        self.assertEqual(page.stat_cards["response"].get_text(), "50.0%")
        funnel_text = self.page_text(page.funnel_box)
        for heading in ("Applied", "Replied", "Interview", "Offer", "Rejected", "Ghosted"):
            self.assertIn(heading, funnel_text)
        funnel_bars = list(self.widgets(page.funnel_box, Gtk.ProgressBar))
        self.assertEqual(len(funnel_bars), 6)
        self.assertAlmostEqual(funnel_bars[0].get_fraction(), 1.0)
        self.assertAlmostEqual(funnel_bars[1].get_fraction(), 0.5)
        self.assertAlmostEqual(funnel_bars[3].get_fraction(), 0.0)
        self.assertAlmostEqual(funnel_bars[4].get_fraction(), 0.25)
        self.assertAlmostEqual(funnel_bars[5].get_fraction(), 0.25)
        natural_height = lambda bar: bar.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self.assertEqual(natural_height(funnel_bars[3]), natural_height(funnel_bars[0]))
        for chart, fractions in ((page.platform_box, [0.5, 0.5]), (page.resume_box, [1 / 3, 1.0]),
                                 (page.setup_box, [0.5])):
            self.assertEqual([bar.get_fraction() for bar in self.widgets(chart, Gtk.ProgressBar)], fractions)
            for text in ("applied", "interview", "% ghosted", "Reply rate · 0–100%"):
                self.assertIn(text, self.page_text(chart))
        self.assertIn("CV-Support.pdf", self.page_text(page.resume_box))
        self.assertIn("50% ghosted", self.page_text(page.platform_box))

        self.window.set_default_size(360, 680)
        self.wait(lambda: self.window.split.get_collapsed())

        # Narrow modal fallback works
        self.click(page.tabs, "Pipeline")
        self.wait(lambda: page.pipeline_list.get_mapped())
        self.click(page.pipeline_list, "Open details for Globex Corp — IT Support Specialist")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.window.get_visible_dialog().force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)

        # Home Quick actions stays at 12 tiles (4x3) and narrow <=560sp breakpoint still fires
        self.window.navigate("Home")
        self.wait(lambda: self.window.job is None)
        home = self.window.pages["Home"]
        self.assertEqual(len(list(self.widgets(home.quick_grid, Gtk.Button))), 12)
        self.assertFalse(self.window.offline_pill.get_visible())
        self.assertFalse(home.mascot.get_visible())

    def test_job_tracker_bounds_keyboard_and_motion(self):
        from gi.repository import Gdk, Gtk
        from ame_toolkit.core import jobtracker as jt

        gtk = Gtk.Settings.get_default()
        self.addCleanup(gtk.set_property, "gtk-enable-animations", gtk.get_property("gtk-enable-animations"))
        gtk.set_property("gtk-enable-animations", False)
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        self.wait(lambda: page._data_revision > 0)

        for count in (0, 200):
            if count:
                for index in range(count):
                    jt.add_application(
                        f"Example {index} — {'LongCompanyName' * 6}", "Customer Support Specialist",
                        applied_at="2026-01-01", follow_up_at="2026-01-02",
                        resume_version="Senior-Technical-Support-Specialist-January-2026.pdf",
                    )
                page.reload()
                self.wait(lambda: len(page.apps) == count)
            for width, height in ((980, 720), (360, 680), (900, 700), (300, 340)):
                self.window.set_default_size(width, height)
                self.wait(lambda: self.window.get_width() == width and self.window.get_height() == height)
                for dark in (True, False):
                    if self.window.has_css_class("theme-dark") != dark:
                        self.window.toggle_theme()
                    for tab in ("Pipeline", "Follow-Ups", "Statistics"):
                        with self.subTest(count=count, width=width, height=height, dark=dark, tab=tab):
                            self.click(page.tabs, tab)
                            visible = page.views.get_visible_child()
                            self.wait_for_paint(visible)
                            self.assertFalse(page.views.get_transition_running())
                            self.assertLessEqual(page.get_width(), self.window.get_width())
                            self.assertLessEqual(page.body.get_width(), page.get_width())
                            self.assertLessEqual(self.window.overlay.get_height(), height)
                            self.assertLessEqual(page.get_height(), height)

        self.click(page.tabs, "Pipeline")
        self.wait_for_paint(page.pipeline_list)
        self.assertTrue(page._on_page_key(None, Gdk.KEY_slash, 0, Gdk.ModifierType(0)))
        self.assertTrue(self.window.get_focus().is_ancestor(page.search_entry))
        self.assertTrue(page.next_page_btn.grab_focus())

        def pagination_in_view():
            ok, bounds = page.next_page_btn.compute_bounds(page)
            return ok and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= page.get_height()

        self.wait(pagination_in_view)
        # Default pagination is 25 / page
        self.assertEqual(page.pipeline_list.get_model().get_n_items(), 25)
        self.assertIn("Showing 1–25 of 200", page.page_info_label.get_text())
        page.next_page_btn.emit("clicked")
        self.wait(lambda: "Showing 26–50 of 200" in page.page_info_label.get_text())
        page.page_size_dropdown.set_selected(2)  # All
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 200)
        page.page_size_dropdown.set_selected(0)  # Back to 25
        self.wait(lambda: page.pipeline_list.get_model().get_n_items() == 25)

        # Inline status popover changes stage in 1 click without opening a dialog
        first_row = next(w for w in self.widgets(page.pipeline_list, Gtk.Box) if w.has_css_class("job-row"))
        first_id = first_row.application.id
        status_btn = next(w for w in self.widgets(first_row, Gtk.MenuButton) if w.has_css_class("job-status-btn"))
        interview_stage = next(b for b in self.widgets(status_btn.get_popover(), Gtk.Button) if b.get_label() == "Interview")
        interview_stage.emit("clicked")
        self.wait(lambda: jt.get_application(first_id).status == "Interview")
        self.assertIsNone(self.window.get_visible_dialog())

        gtk.set_property("gtk-enable-animations", True)
        self.assertEqual(page.views.get_transition_type(), Gtk.StackTransitionType.CROSSFADE)
        self.click(page.tabs, "Follow-Ups")
        self.assertTrue(page.views.get_transition_running())
        self.click(page.tabs, "Pipeline")
        self.assertEqual(page.views.get_visible_child_name(), "pipeline")
        self.wait(lambda: not page.views.get_transition_running())
        gtk.set_property("gtk-enable-animations", False)

        # Follow-Ups batch ghost triage
        self.click(page.tabs, "Follow-Ups")
        self.wait(lambda: page.mark_all_stale_btn.get_mapped())
        self.assertTrue(page.mark_all_stale_btn.is_sensitive())
        page.mark_all_stale_btn.emit("clicked")
        self.respond("Mark Ghosted")
        self.wait(lambda: page.summary_btns["active"].get_label() == "1 active")

    def test_job_tracker_shows_duplicate_and_threshold_failures(self):
        from gi.repository import Adw, Gtk
        from ame_toolkit.core import jobtracker as jt

        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        jt.add_application("Acme", "Dev")
        page.reload()
        self.wait(lambda: len(page.apps) == 1)
        self.click(page, "+ Add Application")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        fields = {field.get_title(): field for field in self.widgets(dialog, Adw.EntryRow)}
        fields["Company *"].set_text("Acme")
        fields["Role *"].set_text("dev")
        # In-memory duplicate check warns without opening SQLite per keystroke
        with patch.object(jt, "find_duplicates", side_effect=AssertionError("should check in memory")):
            self.wait(lambda: "Possible duplicate" in self.page_text(dialog))
        dialog.force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.click(page.tabs, "Follow-Ups")
        self.wait(lambda: page.applied_days_spin.get_mapped())
        old = page.applied_days_spin.get_value()
        with patch("ame_toolkit.settings.save", side_effect=OSError("read-only preferences")):
            page.applied_days_spin.emit("change-value", Gtk.ScrollType.STEP_UP)
        self.assertEqual(page.applied_days_spin.get_value(), old)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.assertIn("Could not save thresholds", self.page_text(self.window.get_visible_dialog()))

    def test_job_tracker_calendar_date_picker(self):
        from datetime import date, timedelta
        from gi.repository import GLib, Gtk
        from ame_toolkit.core import jobtracker as jt
        from ame_toolkit.jobs_ui import _DatePicker, _format_display_date

        today = date.today()
        self.window.navigate("Job Tracker")
        self.wait(lambda: self.window.job is None)
        page = self.window.pages["Job Tracker"]
        page._today_override = today

        def open_calendar(picker):
            # Visibility alone can precede the Wayland parent surface's first commit.
            self.wait_for_paint(picker)
            picker.popup()
            self.wait_for_paint(picker.popover)

        # Open Add dialog and verify both date pickers exist (no manual YYYY-MM-DD entries)
        page.open_add_dialog()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dialog = self.window.get_visible_dialog()
        pickers = list(self.widgets(dialog, _DatePicker))
        self.assertEqual(len(pickers), 2)
        applied_picker, followup_picker = pickers
        self.assertEqual(applied_picker.get_iso(), today.isoformat())
        self.assertIsNone(followup_picker.get_iso())
        self.assertEqual(followup_picker._label.get_text(), "None")

        # Open Follow-Up popover, select a specific day, verify stored ISO + readable label
        open_calendar(followup_picker)
        target_gdt = GLib.DateTime.new_local(2026, 12, 28, 0, 0, 0)
        followup_picker.calendar.select_day(target_gdt)
        followup_picker.calendar.emit("day-selected")
        self.wait(lambda: not followup_picker.popover.is_visible())
        self.assertEqual(followup_picker.get_iso(), "2026-12-28")
        self.assertEqual(followup_picker._label.get_text(), _format_display_date("2026-12-28"))

        # Click Today quick-select button
        open_calendar(followup_picker)
        followup_picker.today_btn.emit("clicked")
        self.wait(lambda: not followup_picker.popover.is_visible())
        self.assertEqual(followup_picker.get_iso(), today.isoformat())

        # Click Clear button for optional Follow-Up date
        open_calendar(followup_picker)
        followup_picker.clear_btn.emit("clicked")
        self.wait(lambda: not followup_picker.popover.is_visible())
        self.assertIsNone(followup_picker.get_iso())
        self.assertEqual(followup_picker._label.get_text(), "None")
        dialog.force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)

        # Detail dialog Follow-Up picker updates DB directly, clears cleanly, and Edit sees updated app
        app = jt.add_application(
            "Calendar Co", "QA",
            platform="CustomBoard", work_setup="Hybrid-Flex", shift="Graveyard",
            applied_at=today.isoformat(), follow_up_at="2026-12-29", today=today,
        )
        page.reload()
        page.open_detail_dialog(app)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        detail = self.window.get_visible_dialog()
        detail_picker = next(self.widgets(detail, _DatePicker))
        self.assertEqual(detail_picker.get_iso(), "2026-12-29")
        detail_picker.clear_btn.emit("clicked")
        self.assertIsNone(jt.get_application(app.id).follow_up_at)

        # Clicking Edit after clearing Follow-Up keeps follow_up=None and preserves custom CLI values
        self.click(detail, "Edit")
        self.wait(lambda: self.window.get_visible_dialog() is not None and self.window.get_visible_dialog() is not detail)
        edit_dlg = self.window.get_visible_dialog()
        edit_pickers = list(self.widgets(edit_dlg, _DatePicker))
        self.assertIsNone(edit_pickers[1].get_iso())
        corrected = today - timedelta(days=3)
        open_calendar(edit_pickers[0])
        edit_pickers[0].calendar.select_day(GLib.DateTime.new_local(corrected.year, corrected.month, corrected.day, 0, 0, 0))
        self.wait(lambda: not edit_pickers[0].popover.is_visible())
        self.click(edit_dlg, "Save")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        saved_app = jt.get_application(app.id)
        self.assertIsNone(saved_app.follow_up_at)
        self.assertEqual(saved_app.applied_at, corrected.isoformat())
        self.assertEqual(saved_app.last_contact_at, corrected.isoformat())
        self.assertEqual(saved_app.platform, "CustomBoard")
        self.assertEqual(saved_app.work_setup, "Hybrid-Flex")
        self.assertEqual(saved_app.shift, "Graveyard")

        # Switching months/years in _DatePicker must not emit day-selected, close popover, or write to SQLite
        page.open_detail_dialog(saved_app)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        detail = self.window.get_visible_dialog()
        detail_picker = next(self.widgets(detail, _DatePicker))
        open_calendar(detail_picker)
        nav_buttons = [b for b in self.widgets(detail_picker.calendar, Gtk.Button)
                       if b.get_tooltip_text() in ("Previous Month", "Next Month", "Previous Year", "Next Year")]
        self.assertEqual(len(nav_buttons), 4)
        for btn in nav_buttons:
            btn.emit("clicked")
        self.assertTrue(detail_picker.popover.is_visible())
        self.assertIsNone(detail_picker.get_iso())
        self.assertIsNone(jt.get_application(saved_app.id).follow_up_at)
        detail_picker.popover.popdown()
        detail.force_close()
        self.wait(lambda: self.window.get_visible_dialog() is None)

    def test_job_tracker_timeline_notes_multiline_resume_clear_and_applied_revert(self):
        from gi.repository import Gtk
        from ame_toolkit.core import jobtracker as jt

        app = jt.add_application(
            "Notes Co", "IT Support",
            status="Screening",
            resume_path="/tmp/cv-support.pdf",
            resume_version="cv-support.pdf",
            notes="Line 1\nLine 2\nLine 3",
        )
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        page.reload()

        # Stats tab is lazy-rendered when entering on Pipeline
        self.assertTrue(page._stats_dirty)
        self.click(page.tabs, "Statistics")
        self.wait(lambda: not page._stats_dirty)
        self.assertFalse(page._stats_dirty)
        self.assertEqual(page.stat_cards["total"].get_text(), "1")
        self.click(page.tabs, "Pipeline")

        # Detail dialog has Applied button to revert stage and inline timeline note input
        page.open_detail_dialog(app)
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        detail = self.window.get_visible_dialog()
        note_entry = next(e for e in self.widgets(detail, Gtk.Entry) if "timeline note" in (e.get_placeholder_text() or "").lower())
        note_entry.set_text("Spoke with hiring manager")
        self.click(detail, "Add")
        self.wait(lambda: any(e.event_type == "note" and "hiring manager" in e.detail for e in jt.list_events(app.id)))
        self.wait(lambda: "Spoke with hiring manager" in self.page_text(detail))

        # Revert Screening -> Applied in 1 click
        self.click(detail, "Applied")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        self.assertEqual(jt.get_application(app.id).status, "Applied")

        # Edit dialog preserves multiline notes and Clear removes attached resume path
        page.open_add_dialog(jt.get_application(app.id))
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        edit_dlg = self.window.get_visible_dialog()
        text_view = next(self.widgets(edit_dlg, Gtk.TextView))
        buf = text_view.get_buffer()
        self.assertEqual(buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False), "Line 1\nLine 2\nLine 3")
        buf.set_text("Updated line 1\nUpdated line 2")
        clear_resume_btn = next(
            b for b in self.widgets(edit_dlg, Gtk.Button)
            if b.get_tooltip_text() == "Remove attached resume file"
        )
        clear_resume_btn.emit("clicked")
        self.click(edit_dlg, "Save")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        updated = jt.get_application(app.id)
        self.assertEqual(updated.notes, "Updated line 1\nUpdated line 2")
        self.assertEqual(updated.resume_path, "")

        # Closed filter pill exists and includes Withdrawn
        jt.update_status(app.id, "Withdrawn")
        page.reload()
        page._filter_buttons["Closed"].emit("clicked")
        self.wait(lambda: "Notes Co" in self.page_text(page.pipeline_list))
        self.assertEqual(page.pipeline_list.get_model().get_n_items(), 1)

    def test_job_tracker_inspector_copy_preserve_scroll_and_custom_platform(self):
        from gi.repository import Adw, Gtk
        from ame_toolkit.core import jobtracker as jt

        app = jt.add_application(
            "Inspector Co", "SOC Analyst",
            contact="sec@inspector.test",
            job_url="https://example.com/soc",
            salary_range="45k-55k",
            notes="Selectable detail check",
        )
        self.window.set_default_size(1100, 760)
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        page.reload()
        self.wait(lambda: len(page.apps) == 1 and page._is_wide())

        # Select app into wide inspector
        page._select_application(app)
        self.wait(lambda: page.inspector_pane.get_visible())
        body_before = page.inspector_viewport.get_child()
        self.assertIn("Copy Contact", self.page_text(page.inspector_pane))
        self.assertIn("Copy Job Link", self.page_text(page.inspector_pane))
        selectable_notes = [
            lbl for lbl in self.widgets(page.inspector_pane, Gtk.Label)
            if lbl.get_text() == "Selectable detail check"
        ]
        self.assertTrue(selectable_notes and selectable_notes[0].get_selectable())

        # Inline timeline note does NOT rebuild/teardown the inspector body
        note_entry = next(
            e for e in self.widgets(page.inspector_pane, Gtk.Entry)
            if "timeline note" in (e.get_placeholder_text() or "").lower()
        )
        note_entry.set_text("Kept inspector widget alive")
        self.click(page.inspector_pane, "Add")
        self.wait(lambda: any(e.event_type == "note" for e in jt.list_events(app.id)))
        self.assertIs(page.inspector_viewport.get_child(), body_before)

        # Import button is exposed in header
        self.assertIn("Import…", self.page_text(page))

        # Custom platform field works in Add dialog when Other is chosen
        page.open_add_dialog()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        dlg = self.window.get_visible_dialog()
        rows = {r.get_title(): r for r in self.widgets(dlg, Adw.EntryRow)}
        rows["Company *"].set_text("CustomPlat Co")
        rows["Role *"].set_text("IT Specialist")
        plat_combo = next(r for r in self.widgets(dlg, Adw.ComboRow) if r.get_title() == "Platform")
        plat_combo.set_selected(list(jt.PLATFORMS).index("Other"))
        self.wait(lambda: rows["Custom Platform"].get_visible())
        rows["Custom Platform"].set_text("Wellfound")
        self.click(dlg, "Add")
        self.wait(lambda: self.window.get_visible_dialog() is None)
        saved = [a for a in jt.list_applications() if a.company == "CustomPlat Co"]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].platform, "Wellfound")

    def test_job_tracker_undo_preserves_last_contact_enter_and_rapid_resize(self):
        from datetime import date
        from gi.repository import Gdk
        from ame_toolkit.core import jobtracker as jt

        today = date(2026, 1, 20)
        stale = jt.add_application(
            "Stale Screening Co", "IT Support",
            status="Screening", applied_at="2026-01-01", last_contact_at="2026-01-01", today=today,
        )
        self.window.set_default_size(1100, 760)
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        page._today_override = today
        page.reload()
        self.wait(lambda: len(page.apps) == 1 and page._is_wide())

        # Quick status change to Ghosted followed by undo restores both status and last_contact_at
        page._quick_status(stale.id, "Ghosted")
        self.assertEqual(jt.get_application(stale.id).status, "Ghosted")
        page._undo_statuses({stale.id: (stale.status, stale.last_contact_at)})
        restored = jt.get_application(stale.id)
        self.assertEqual(restored.status, "Screening")
        self.assertEqual(restored.last_contact_at, "2026-01-01")
        flag = jt.detect_followups([restored], today=today)[0]
        self.assertTrue(flag.likely_ghosted)
        self.assertEqual(flag.days_silent, 19)

        # Rapid wide -> narrow -> wide allocate does not freeze _wide_mode at False
        from unittest.mock import patch
        page._select_application(restored)
        self.wait(lambda: page.inspector_pane.get_visible())
        with patch.object(self.window, "get_width", return_value=600):
            page.do_size_allocate(600, 700, -1)
        with patch.object(self.window, "get_width", return_value=1100):
            page.do_size_allocate(1100, 700, -1)
        self.wait(lambda: page._layout_sync_idle is None)
        self.assertTrue(page._wide_mode)
        self.assertTrue(page.inspector_pane.get_visible())

        # Narrow mode + Enter opens detail dialog for selected row
        page._wide_mode = False
        page.inspector_pane.set_visible(False)
        page._selected_app_id = stale.id
        self.window.set_focus(None)
        with patch.object(self.window, "get_width", return_value=700):
            opened = page._on_page_key(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0))
            self.assertTrue(opened)
            self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.assertIn("Stale Screening Co", self.window.get_visible_dialog().get_title())
        self.window.get_visible_dialog().force_close()

    def test_home_background_refresh_keeps_nav_and_palette_usable_and_coalesces(self):
        from threading import Event
        from unittest.mock import patch
        from ame_toolkit import pages as pages_mod

        started = Event()
        release = Event()

        def slow_latest_batch():
            started.set()
            self.assertTrue(release.wait(timeout=8))
            return None

        self.wait(lambda: "home-overview" not in self.window._bg_running)
        with patch.object(pages_mod, "latest_batch", side_effect=slow_latest_batch):
            self.window.pages["Home"].enter()
            self.assertTrue(started.wait(timeout=1.0))
            # Sidebar and palette remain usable while Home activity read is pending
            self.assertIsNone(self.window.job)
            self.assertTrue(self.window.nav.get_sensitive())
            self.window.open_palette()
            self.wait(lambda: self.window.get_visible_dialog() is not None)
            self.window.get_visible_dialog().force_close()
            self.wait(lambda: self.window.get_visible_dialog() is None)
            # Navigating away invalidates the pending Home refresh
            self.window.navigate("Activity")
            release.set()

        # Verify coalescing: 10 rapid calls keep at most 1 running + 1 pending
        gate = Event()
        done_values = []
        win = self.window
        win.run_background("coalesce-test", lambda: (gate.wait(timeout=2.0), "first")[1], done_values.append)
        for i in range(9):
            win.run_background("coalesce-test", lambda v=f"v{i}": v, done_values.append)
        self.assertIn("coalesce-test", win._bg_pending)
        gate.set()
        self.wait(lambda: "v8" in done_values)
        self.assertEqual(done_values, ["v8"])

    def test_home_undo_restores_a_real_move_and_refreshes_activity(self):
        from ame_toolkit.core.organizer import apply_moves, latest_batch, plan_moves

        home = self.window.pages["Home"]
        self.wait(lambda: home._overview_loaded)
        self.assertNotIn("Latest file batch", self.page_text(home.activity_box))
        files = [self.downloads / name for name in ("report.txt", "notes.txt", "draft.txt")]
        for file in files:
            file.write_text(file.name)
        result = apply_moves(plan_moves(self.downloads))
        self.assertEqual(len(result.completed), 3, result.error)
        home.refresh_overview()
        self.wait(lambda: "3 moved" in self.page_text(home.activity_box))
        self.assertEqual(home._overview_batch_id, latest_batch().batch)
        self.click(home.activity_box, "Undo")
        self.respond("Restore")
        self.assertEqual(self.window.stack.get_visible_child_name(), "Home")
        self.wait(lambda: "3 undone" in self.page_text(home.activity_box))
        for file in files:
            self.assertEqual(file.read_text(), file.name)
        self.assertNotIn("Undo", self.page_text(home.activity_box))

    def test_home_partial_and_failed_history_show_correct_undo_availability(self):
        from gi.repository import Gtk
        from ame_toolkit.core.organizer import Batch

        home = self.window.pages["Home"]
        self.wait(lambda: home._overview_loaded)
        for batch, summary, undo in (
            (Batch("partial", 1, 0, 2, 0), "1 moved · 2 undone", True),
            (Batch("failed", 0, 0, 0, 3), "3 failed", False),
        ):
            with self.subTest(summary=summary):
                home.show_overview((batch, ()))
                self.assertIn(summary, self.page_text(home.activity_box))
                self.assertEqual(
                    any(button.get_label() == "Undo" for button in self.widgets(home.activity_box, Gtk.Button)),
                    undo,
                )

    def test_home_undo_rejects_a_different_latest_batch(self):
        from ame_toolkit.core.organizer import apply_moves, plan_moves

        home = self.window.pages["Home"]
        first = self.downloads / "first.txt"
        first.write_text("first")
        self.assertEqual(len(apply_moves(plan_moves(self.downloads)).completed), 1)
        home.refresh_overview()
        self.wait(lambda: "1 moved" in self.page_text(home.activity_box))
        second = self.downloads / "second.txt"
        second.write_text("second")
        self.assertEqual(len(apply_moves(plan_moves(self.downloads)).completed), 1)
        self.click(home.activity_box, "Undo")
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.assertIn("Activity changed", self.window.get_visible_dialog().get_body())
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())

    def test_home_leaving_and_mutation_cannot_deliver_an_old_batch(self):
        from threading import Event
        from ame_toolkit import pages
        from ame_toolkit.core.organizer import Batch, apply_moves, plan_moves

        home = self.window.pages["Home"]
        self.wait(lambda: home._overview_loaded)
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = pages.latest_batch

        def delayed():
            if not started.is_set():
                started.set()
                self.assertTrue(release.wait(8))
                return Batch("obsolete", 999, 0, 0, 0)
            return original()

        deliveries = []
        with (patch.object(pages, "latest_batch", side_effect=delayed),
              patch.object(home, "show_overview", wraps=home.show_overview) as show):
            home.refresh_overview()
            self.assertTrue(started.wait(2))
            self.window.navigate("Activity")
            file = self.downloads / "fresh.txt"
            file.write_text("new")
            self.assertEqual(len(apply_moves(plan_moves(self.downloads)).completed), 1)
            self.wait(lambda: self.window.job is None)
            self.window.navigate("Home")
            release.set()
            self.wait(lambda: "1 moved" in self.page_text(home.activity_box))
            deliveries.extend(call.args[0][0].batch for call in show.call_args_list)
        self.assertEqual(deliveries, [home._overview_batch_id])
        self.assertNotIn("obsolete", deliveries)

    def test_job_tracker_discards_delayed_statistics_after_newer_reload(self):
        from threading import Event
        from ame_toolkit.core import jobtracker as jt

        jt.add_application("Alpha Corp", "IT Support")
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        self.wait(lambda: len(page.apps) == 1)
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = jt.read_snapshot

        def delayed_snapshot():
            result = original()
            started.set()
            self.assertTrue(release.wait(8))
            return result

        with patch.object(jt, "read_snapshot", side_effect=delayed_snapshot):
            self.click(page.tabs, "Statistics")
            self.assertTrue(started.wait(2))
            jt.add_application("Beta Corp", "SOC Analyst")
            self.click(page.tabs, "Pipeline")
            page.reload()
            release.set()
            self.wait(lambda: "jobs-reload" not in self.window._bg_running)
        self.assertEqual({a.company for a in page.apps}, {"Alpha Corp", "Beta Corp"})
        self.click(page.tabs, "Statistics")
        self.wait(lambda: page.stat_cards["total"].get_text() == "2")
        self.assertEqual(set(page._flags_by_id), {a.id for a in page.apps})

    def test_job_tracker_refreshes_after_external_cli_edit_during_read(self):
        import sys
        from threading import Event
        from .support import ROOT
        from ame_toolkit.core import jobtracker as jt

        app = jt.add_application("Original", "Engineer")
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        self.wait(lambda: len(page.apps) == 1)
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = jt.list_applications

        def delayed_read():
            result = original()
            started.set()
            self.assertTrue(release.wait(8))
            return result

        with patch.object(jt, "list_applications", side_effect=delayed_read):
            page.reload()
            self.assertTrue(started.wait(2))
            subprocess.run(
                [sys.executable, "-m", "ame_toolkit", "jobs", "update", str(app.id), "--company", "External"],
                env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, check=True, capture_output=True, timeout=10,
            )
            release.set()
            self.wait(lambda: page.apps[0].company == "External")

    def check_job_tracker_timeline_during(self, action):
        from threading import Event
        from gi.repository import Gtk
        from ame_toolkit.core import jobtracker as jt
        from ame_toolkit.jobs_ui import _DatePicker

        app = jt.add_application("Timeline Co", "Engineer", follow_up_at="2026-12-30")
        jt.add_note_event(app.id, "Existing event")
        self.window.set_default_size(980, 720)
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        self.wait(lambda: len(page.apps) == 1 and page._is_wide())
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = jt.list_events

        def delayed(app_id):
            result = original(app_id)
            started.set()
            self.assertTrue(release.wait(8))
            return result

        with patch.object(jt, "list_events", side_effect=delayed):
            page._select_application(app)
            self.assertTrue(started.wait(2))
            body = page.inspector_viewport.get_child()
            entry = next(self.widgets(body, Gtk.Entry))
            entry.set_text("Draft")
            if action == "note":
                entry.emit("activate")
            elif action == "follow-up":
                next(self.widgets(body, _DatePicker)).clear_btn.emit("clicked")
                self.assertIsNone(jt.get_application(app.id).follow_up_at)
            else:
                self.click(page.tabs, "Statistics")
                self.wait(lambda: page.stat_cards["total"].get_text() == "1")
            release.set()
            self.wait(lambda: "Existing event" in self.page_text(body) and not body.timeline_pending)
            self.assertIs(page.inspector_viewport.get_child(), body)
            self.assertNotIn("Loading timeline", self.page_text(body))
            if action == "note":
                self.assertEqual(self.page_text(body).count("Draft"), 1)
            else:
                self.assertEqual(entry.get_text(), "Draft")

    def test_job_tracker_note_during_timeline_read(self):
        self.check_job_tracker_timeline_during("note")

    def test_job_tracker_followup_date_during_timeline_read(self):
        self.check_job_tracker_timeline_during("follow-up")

    def test_job_tracker_statistics_during_timeline_read(self):
        self.check_job_tracker_timeline_during("statistics")

    def test_job_tracker_rapid_selection_resize_and_delete_rejects_old_timeline(self):
        from threading import Event
        from ame_toolkit.core import jobtracker as jt

        first = jt.add_application("First", "Engineer")
        second = jt.add_application("Second", "Engineer")
        jt.add_note_event(first.id, "Old first timeline")
        jt.add_note_event(second.id, "Current second timeline")
        self.window.set_default_size(980, 720)
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        self.wait(lambda: len(page.apps) == 2 and page._is_wide())
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = jt.list_events

        def delayed(app_id):
            result = original(app_id)
            if app_id == first.id:
                started.set()
                self.assertTrue(release.wait(8))
            return result

        with patch.object(jt, "list_events", side_effect=delayed):
            page._select_application(first)
            self.assertTrue(started.wait(2))
            page._select_application(second)
            self.window.set_default_size(360, 680)
            self.wait(lambda: not page._is_wide() and not page.inspector_pane.get_visible())
            self.assertTrue(page._delete_app(first.id))
            self.window.set_default_size(980, 720)
            release.set()
            self.wait(lambda: page.inspector_pane.is_visible()
                      and "Current second timeline" in self.page_text(page.inspector_pane))
        self.assertNotIn("Old first timeline", self.page_text(page.inspector_pane))
        self.assertEqual(page._selected_app_id, second.id)

    def test_job_tracker_large_pipeline_reuses_order_for_selection_density_and_pages(self):
        import sqlite3
        from ame_toolkit.core import jobtracker as jt

        jt.add_application("Seed", "Engineer")
        with sqlite3.connect(jt.jobs_path()) as db:
            db.execute("""
                WITH RECURSIVE data(i) AS (VALUES(2) UNION ALL SELECT i + 1 FROM data WHERE i < 10000)
                INSERT INTO applications (company, role, applied_at, last_contact_at, created_ns, updated_ns)
                SELECT 'Company ' || i, 'Engineer', '2026-01-01', '2026-01-01', i, i FROM data
            """)
        self.window.set_default_size(360, 680)
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        self.wait(lambda: len(page.apps) == 10000 and not page._is_wide())
        order = page._filtered_apps
        with patch.object(jt, "filter_applications", wraps=jt.filter_applications) as filtering:
            page._move_selection(1)
            page._change_page(1)
            page.density_btn.set_active(not page.density_btn.get_active())
            self.assertIs(page._filtered_apps, order)
            filtering.assert_not_called()
            page.search_entry.set_text("Company 10000")
            self.wait(lambda: len(page._filtered_apps) == 1)
            self.assertEqual(page._filtered_apps[0].company, "Company 10000")
            self.assertEqual(filtering.call_count, 1)

    def test_job_tracker_threshold_change_supersedes_delayed_reload(self):
        from datetime import date
        from threading import Event
        from ame_toolkit.core import jobtracker as jt

        app = jt.add_application("Threshold Co", "Engineer", today="2026-01-01")
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        page._today_override = date(2026, 1, 21)
        self.wait(lambda: app.id in page._flags_by_id)
        self.assertTrue(page._flags_by_id[app.id].likely_ghosted)
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = jt.list_applications

        def delayed():
            result = original()
            started.set()
            self.assertTrue(release.wait(8))
            return result

        with patch.object(jt, "list_applications", side_effect=delayed):
            page.reload()
            self.assertTrue(started.wait(2))
            page.applied_days_spin.set_value(30)
            release.set()
            self.wait(lambda: "jobs-reload" not in self.window._bg_running)
        self.assertFalse(page._flags_by_id[app.id].likely_ghosted)
        self.assertEqual(page.summary_btns["followup"].get_label(), "0 need follow-up")

    def test_job_tracker_export_duplicate_failure_and_recovery(self):
        from threading import Event
        from gi.repository import Gio, Gtk
        from ame_toolkit.core import jobtracker as jt

        jt.add_application("Export Co", "Engineer")
        self.window.navigate("Job Tracker")
        page = self.window.pages["Job Tracker"]
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = jt.export_jobs
        first, duplicate, failed, recovered = (self.home / f"{name}.csv" for name in (
            "first", "duplicate", "failed", "recovered",
        ))
        destinations = iter((first, duplicate, failed, recovered))
        toasts = []

        class FileDialog:
            def save(self, parent, cancellable, callback):
                callback(self, next(destinations))

            def save_finish(self, result):
                return Gio.File.new_for_path(str(result))

        def export(apps, events, target, *args, **kwargs):
            if target == first:
                started.set()
                self.assertTrue(release.wait(8))
            if target == failed:
                raise OSError("Controlled export failure")
            return original(apps, events, target, *args, **kwargs)

        with (patch.object(Gtk, "FileDialog", return_value=FileDialog()),
              patch.object(jt, "export_jobs", side_effect=export) as calls,
              patch.object(self.window, "toast", side_effect=toasts.append)):
            page.export_to("csv")
            self.assertTrue(started.wait(2))
            page.export_to("csv")
            self.assertTrue(any("already in progress" in text for text in toasts))
            self.assertTrue(page._export_in_progress)
            self.assertFalse(first.exists())
            release.set()
            self.wait(lambda: not page._export_in_progress)
            self.assertIn("Export Co", first.read_text())
            self.assertFalse(duplicate.exists())
            self.assertEqual(calls.call_count, 1)
            page.export_to("csv")
            self.wait(lambda: not page._export_in_progress)
            self.assertIn("Controlled export failure", self.window.get_visible_dialog().get_body())
            self.window.get_visible_dialog().force_close()
            self.assertFalse(failed.exists())
            page.export_to("csv")
            self.wait(lambda: not page._export_in_progress)
            self.assertEqual(first.read_bytes(), recovered.read_bytes())
            self.assertEqual(calls.call_count, 3)

    def test_workflow_preview_invalidation_and_paginated_failures(self):
        from threading import Event
        from unittest.mock import patch
        from ame_toolkit.core import workflows
        from ame_toolkit.core.jobs import BatchFailure

        src = self.home / "doc.docx"
        src.write_bytes(b"docx")
        self.window.navigate("Workflows")
        wf_page = self.window.pages["Workflows"]
        wf_page.select_workflow("prepare-resume")
        wf_page._set_inputs((src,))

        # Late preview callback rejected after step edit
        started = Event()
        release = Event()

        def slow_plan(wf, paths, out_dir=None):
            started.set()
            release.wait(timeout=2.0)
            return (workflows.WorkflowPlanItem(0, "office_to_pdf", tuple(paths), (self.home / "late.pdf",), "STALE"),)

        with patch.object(workflows_ui_mod := __import__("ame_toolkit.workflows_ui", fromlist=["plan_workflow"]),
                          "plan_workflow", side_effect=slow_plan):
            wf_page._run_preview()
            self.assertTrue(started.wait(timeout=1.0))
            wf_page._remove_step(0)
            release.set()
            self.wait(lambda: "workflow-preview" not in self.window._bg_running)
        self.assertNotIn("STALE", self.page_text(wf_page._preview_box))

        # Failures beyond 20 are paginated and every failure remains accessible
        failures = tuple(
            BatchFailure(source=self.home / f"bad-{i:02d}.docx", error=f"Error detail {i:02d}")
            for i in range(25)
        )
        res = workflows.WorkflowResult(outputs=(), failed=failures, notes=(), before_bytes={})
        wf_page._render_results(res)
        text_p1 = self.page_text(wf_page._results_box)
        self.assertIn("Error detail 00", text_p1)
        self.assertIn("Showing failures 1–20 of 25", text_p1)
        self.click(wf_page._results_box, "Next failures")
        text_p2 = self.page_text(wf_page._results_box)
        self.assertIn("Error detail 24", text_p2)
        self.assertIn("Showing failures 21–25 of 25", text_p2)
        self.assertIn("Retry failed items", text_p2)

    def test_workflow_restarts_interrupted_preview_and_pages_all_paths(self):
        from threading import Event
        from ame_toolkit import workflows_ui
        from ame_toolkit.core.workflows import WorkflowPlanItem

        self.window.navigate("Workflows")
        page = self.window.pages["Workflows"]
        page.select_workflow("prepare-resume")
        inputs = (self.home / "resume.docx",)
        page._set_inputs(inputs)
        paths = tuple(self.home / f"planned-{i:04d}.pdf" for i in range(21))
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def delayed(*_):
            started.set()
            self.assertTrue(release.wait(8))
            return (WorkflowPlanItem(0, "office_to_pdf", inputs, paths, "Preview"),)

        with patch.object(workflows_ui, "plan_workflow", side_effect=delayed) as plan:
            page._run_preview()
            self.assertTrue(started.wait(2))
            for _ in range(2):
                self.window.navigate("Home")
                self.window.navigate("Workflows")
            release.set()
            self.wait(lambda: "planned-0019.pdf" in self.page_text(page._preview_box))
            self.assertEqual(plan.call_count, 2)
        self.assertNotIn("Planning steps", self.page_text(page._preview_box))
        self.click(page._preview_box, "Next paths")
        self.assertIn("planned-0020.pdf", self.page_text(page._preview_box))

    def test_workflow_restores_result_metadata_and_pages_1000_outputs_and_failures(self):
        from threading import Event
        from ame_toolkit import workflows_ui
        from ame_toolkit.core.jobs import BatchFailure
        from ame_toolkit.core.workflows import WorkflowResult

        self.window.navigate("Workflows")
        page = self.window.pages["Workflows"]
        paths = tuple(self.home / f"out-{i:04d}.pdf" for i in range(1000))
        failures = tuple(BatchFailure(path, f"Failure {i:04d}") for i, path in enumerate(paths))
        result = WorkflowResult(outputs=paths, failed=failures, notes=("Result note",), before_bytes={})
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = type(paths[0]).stat

        def delayed(path, *args, **kwargs):
            if path == paths[0]:
                started.set()
                self.assertTrue(release.wait(8))
            return original(path, *args, **kwargs)

        with (patch.object(type(paths[0]), "stat", delayed),
              patch.object(workflows_ui, "run_workflow") as run):
            page._render_results(result)
            self.assertTrue(started.wait(2))
            for _ in range(2):
                self.window.navigate("Home")
                self.window.navigate("Workflows")
            release.set()
            self.wait(lambda: "out-0019.pdf" in self.page_text(page._results_box)
                      and page._load_result_cards is None)
            for _ in range(49):
                self.click(page._results_box, "Next")
                self.click(page._results_box, "Next failures")
            self.wait(lambda: page._load_result_cards is None)
            run.assert_not_called()
        text = self.page_text(page._results_box)
        self.assertIn("out-0999.pdf", text)
        self.assertIn("Failure 0999", text)
        self.assertNotIn("out-0000.pdf", text)
        self.assertIn("Result note", text)
        self.assertIn("Retry failed items", text)

    def test_closed_window_discards_pending_passive_callbacks(self):
        from threading import Event

        started, release, finished = Event(), Event(), Event()
        self.addCleanup(release.set)
        deliveries = []

        def task():
            started.set()
            self.assertTrue(release.wait(8))
            finished.set()
            return "running"

        self.window.run_background("shutdown-test", task, deliveries.append)
        self.assertTrue(started.wait(2))
        self.window.run_background("shutdown-test", lambda: deliveries.append("queued"), deliveries.append)
        self.window.close()
        self.wait(lambda: self.window._bg_closed)
        release.set()
        self.wait(finished.is_set)
        self.assertEqual(deliveries, [])
