import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from .support import Sandbox


class ErgonomicsTests(Sandbox):
    def test_subtool_palette_search_and_resolve(self):
        from ame_toolkit.registry import resolve_launch_target, search_palette

        hits = search_palette("merge pdf")
        self.assertEqual(hits[0].id, "sub:docs:merge")
        self.assertEqual(resolve_launch_target("sub:docs:merge"), ("Documents", "merge"))
        self.assertEqual(resolve_launch_target("sub:dev:encode"), ("Dev Tools", "encode"))
        self.assertEqual(resolve_launch_target("Storage"), ("Storage", None))
        self.assertIsNone(resolve_launch_target("missing:id"))
        self.assertEqual(search_palette("no-such-xyz"), ())

    def test_recent_tools_persist_dedupe_cap_and_validate(self):
        from ame_toolkit.settings import Settings, load, save

        self.assertEqual(load().recent_tools, ())
        items = (
            "sub:docs:merge",
            "sub:docs:compress",
            "sub:images:strip",
            "sub:dev:hash",
            "Storage",
            "Backup",
        )
        save(Settings(recent_tools=items))
        self.assertEqual(load().recent_tools, items[:5])

        path = Path(os.environ["XDG_CONFIG_HOME"]) / "ame-toolkit/settings.json"
        raw = json.loads(path.read_text())
        raw["recent_tools"] = ["sub:docs:merge", "removed", "sub:docs:merge", "Storage"]
        path.write_text(json.dumps(raw))
        self.assertEqual(load().recent_tools, ("sub:docs:merge", "Storage"))

        raw["recent_tools"] = "bad"
        path.write_text(json.dumps(raw))
        with self.assertRaises(ValueError):
            load()

    def test_tarbomb_top_level_count(self):
        from ame_toolkit.core.archives import ArchiveEntry, ArchiveInfo, count_top_level_items

        single_root = (
            ArchiveEntry("proj/a.txt", 1, False),
            ArchiveEntry("proj/sub/b.txt", 2, False),
        )
        flat = (
            ArchiveEntry("./a.txt", 1, False),
            ArchiveEntry("b.txt", 2, False),
            ArchiveEntry("dir/c.txt", 3, False),
        )
        self.assertEqual(count_top_level_items(single_root), 1)
        self.assertEqual(count_top_level_items(flat), 3)
        info = ArchiveInfo(Path("/tmp/flat.zip"), "zip", 10, 6, 3, flat)
        self.assertEqual(info.top_level_count, 3)

    def test_cli_open_flag_routes_initial_path(self):
        from ame_toolkit.cli import main

        target = self.home / "sample.pdf"
        with patch("ame_toolkit.gui.run", return_value=0) as mock_run:
            code = main(["--open", str(target)])
        self.assertEqual(code, 0)
        mock_run.assert_called_once_with(initial_path=target)

    def test_cli_open_flag_without_path_launches_gui(self):
        from ame_toolkit.cli import main

        with patch("ame_toolkit.gui.run", return_value=0) as mock_run:
            self.assertEqual(main(["--open"]), 0)
        mock_run.assert_called_once_with()

    def test_cli_open_flag_accepts_file_uri_and_equals_form(self):
        from ame_toolkit.cli import main

        for argv, target in (
            (["--open", "file:///tmp/My%20Resume.pdf"], Path("/tmp/My Resume.pdf")),
            (["--open=/tmp/foo.pdf"], Path("/tmp/foo.pdf")),
        ):
            with self.subTest(argv=argv), patch("ame_toolkit.gui.run", return_value=0) as mock_run:
                self.assertEqual(main(argv), 0)
                mock_run.assert_called_once_with(initial_path=target)

    def test_missing_open_path_reports_error_without_building_picker(self):
        from ame_toolkit.gui import Window

        target = self.home / "missing.pdf"
        window = Mock(spec=Window)
        Window.route_dropped_path(window, target)
        window.error.assert_called_once_with(f"Path not found: {target}")
        window.drop_actions_for.assert_not_called()

    def test_size_delta_info(self):
        from ame_toolkit.widgets import size_delta_info

        smaller, cls = size_delta_info(1000, 260)
        self.assertIn("-74%", smaller)
        self.assertEqual(cls, "delta-smaller")
        larger, cls = size_delta_info(1000, 1250)
        self.assertIn("+25%", larger)
        self.assertEqual(cls, "delta-larger")
        same, cls = size_delta_info(1000, 1000)
        self.assertIn("(0%)", same)
        self.assertEqual(cls, "delta-same")
        zero, cls = size_delta_info(0, 50)
        self.assertEqual(cls, "delta-same")
        self.assertIn("→", zero)


if __name__ == "__main__":
    unittest.main()
