import json
import os
from pathlib import Path

from .support import Sandbox


class SettingsTests(Sandbox):
    def test_xdg_and_home_fallback_save_only_preferences(self):
        from ame_toolkit.settings import Settings, load, save
        self.assertEqual(load(), Settings())
        self.assertFalse((self.home / "config").exists())
        prefs = Settings(self.downloads, self.home / "copies", "dark")
        for config in ("config", ".config"):
            if config == ".config":
                del os.environ["XDG_CONFIG_HOME"]
            save(prefs)
            self.assertEqual(load(), prefs)
            path = self.home / config / "ame-toolkit/settings.json"
            self.assertEqual(set(json.loads(path.read_text())),
                             {"organizer_folder", "backup_destination", "appearance"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_unusable_values_report_error(self):
        from ame_toolkit.settings import load
        path = Path(os.environ["XDG_CONFIG_HOME"]) / "ame-toolkit/settings.json"
        path.parent.mkdir(parents=True)
        for value in ("{", "[]", '{"appearance":"auto-approve"}', '{"organizer_folder":4}'):
            path.write_text(value)
            with self.assertRaises(ValueError):
                load()

    def test_saved_backup_selection_keeps_its_identity_after_replacement(self):
        from ame_toolkit.core.backup import destination_id
        from ame_toolkit.settings import Settings, load, save

        destination = self.home / "Copies"
        destination.mkdir()
        original = Settings(backup_destination=destination, backup_destination_id=destination_id(destination))
        save(original)
        destination.rename(self.home / "Detached")
        destination.mkdir()
        self.assertEqual(load(), original)
        self.assertNotEqual(load().backup_destination_id, destination_id(destination))
