import json
import os
from pathlib import Path
import unittest

from .support import Sandbox


class RegistryTests(Sandbox):
    def test_search_matches_titles_categories_and_keywords(self):
        from ame_toolkit.registry import TOOLS, search_tools, shortcut_label, tools_by_category

        self.assertEqual(search_tools(""), TOOLS)
        self.assertEqual(search_tools("   "), TOOLS)
        pdf_hits = [tool.id for tool in search_tools("pdf")]
        self.assertIn("Documents", pdf_hits)
        exif_hits = [tool.id for tool in search_tools("exif")]
        self.assertEqual(exif_hits[0], "Images")
        jwt_hits = [tool.id for tool in search_tools("jwt decode")]
        self.assertEqual(jwt_hits, ["Dev Tools"])
        self.assertEqual(search_tools("no-such-tool-xyz"), ())
        grouped = dict(tools_by_category())
        self.assertEqual(
            set(grouped),
            {"Files & Storage", "Documents & Media", "Dev & Security", "Workspace & System"},
        )
        self.assertEqual(sum(len(items) for items in grouped.values()), len(TOOLS))
        self.assertEqual(shortcut_label(next(t for t in TOOLS if t.id == "Settings")), "Ctrl+,")
        self.assertIsNone(shortcut_label(next(t for t in TOOLS if t.id == "Dev Tools")))

    def test_pinned_tools_persist_and_filter_unknown_ids(self):
        from ame_toolkit.registry import DEFAULT_PINNED
        from ame_toolkit.settings import Settings, load, save

        self.assertEqual(load().pinned_tools, DEFAULT_PINNED)
        custom = Settings(pinned_tools=("Documents", "Dev Tools", "Images"))
        save(custom)
        self.assertEqual(load().pinned_tools, ("Documents", "Dev Tools", "Images"))

        path = Path(os.environ["XDG_CONFIG_HOME"]) / "ame-toolkit/settings.json"
        raw = json.loads(path.read_text())
        raw["pinned_tools"] = ["Documents", "RemovedTool", "Documents", "Settings", "Backup"]
        path.write_text(json.dumps(raw))
        self.assertEqual(load().pinned_tools, ("Documents", "Backup"))

        raw["pinned_tools"] = "invalid"
        path.write_text(json.dumps(raw))
        with self.assertRaises(ValueError):
            load()


if __name__ == "__main__":
    unittest.main()
