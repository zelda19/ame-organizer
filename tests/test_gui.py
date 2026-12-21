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
                          "Dev Tools", "File Inspector", "Quick Notes", "Services"})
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
        with patch("ame_toolkit.selection_ui.which", return_value="/usr/bin/pdfunite"):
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
        preview_text = self.page_text(wf_page._preview_box)
        self.assertIn("Intermediate:", preview_text)
        self.assertIn("not saved to output folder", preview_text)

        dup = workflows.duplicate_workflow("prepare-resume", "Resume Copy")
        wf_page._reload_workflows(keep_selection=False, preferred_id=dup.id)
        self.assertEqual(wf_page._selected_id, dup.id)
        workflows.delete_workflow(dup.id)
        wf_page._reload_workflows(keep_selection=False)
        self.assertNotIn(dup.id, {w.id for w in wf_page._workflows})
