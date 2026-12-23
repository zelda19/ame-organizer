import json
import os
from pathlib import Path

from .support import Sandbox


class SettingsTests(Sandbox):
    def test_preferences_reject_linked_config_ancestor_without_writing(self):
        from ame_toolkit.settings import Settings, load, save

        config = self.home / "config"
        selected = self.downloads / "ame-toolkit"
        selected.mkdir()
        target = selected / "settings.json"
        target.write_text('{"appearance":"light"}')
        config.symlink_to(self.downloads)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            load()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            save(Settings(appearance="dark"))
        self.assertEqual(target.read_text(), '{"appearance":"light"}')

    def test_umask_0002_state_is_readable_and_tightened_on_save(self):
        from ame_toolkit.settings import Settings, load, save

        directory = self.home / "config/ame-toolkit"
        directory.mkdir(parents=True)
        path = directory / "settings.json"
        path.write_text('{"appearance":"light"}')
        for item, mode in ((self.home / "config", 0o775), (directory, 0o775), (path, 0o664)):
            os.chown(item, -1, os.getegid())
            os.chmod(item, mode)
        self.assertEqual(load().appearance, "light")
        self.assertEqual(path.stat().st_mode & 0o777, 0o664)
        save(Settings(appearance="dark"))
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load().appearance, "dark")

        os.chmod(path, 0o666)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            load()
        os.chmod(path, 0o600)
        os.chmod(directory, 0o777)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            load()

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
