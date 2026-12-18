"""Opt-in GTK checks. Use a disposable display and a private D-Bus session."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from . import support  # Make the checkout importable during discovery.


@unittest.skipUnless(os.getenv("AME_TEST_GUI") == "1", "requires a disposable GTK display")
class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ame_toolkit.gui import Application
        cls.app = Application()
        cls.app.register()

    def setUp(self):
        from gi.repository import GLib
        self.context = GLib.MainContext.default()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, {
            "HOME": tmp.name, "XDG_CONFIG_HOME": str(self.home / "config"),
        }))
        for name in ("Downloads", "Pictures", "Documents", "Copies"):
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

    def click(self, parent, text):
        from gi.repository import Gtk

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        buttons = [item for item in descendants(parent) if isinstance(item, Gtk.Button)]
        for item in buttons:
            if (item.get_label() or "").replace("_", "") == text:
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
        self.click(page, "Undo last cleanup…")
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
