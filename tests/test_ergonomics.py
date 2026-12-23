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

    def test_cli_open_flag_routes_every_target_in_order(self):
        from ame_toolkit.cli import main

        remote = "file://server/tmp/remote.pdf"
        for argv in (
            ["--open", "file:///tmp/First%20File.pdf", "-second.pdf", remote],
            ["--open=file:///tmp/First%20File.pdf", "-second.pdf", remote],
            ["--open", "--", "file:///tmp/First%20File.pdf", "-second.pdf", remote],
        ):
            with self.subTest(argv=argv), patch("ame_toolkit.gui.run", return_value=0) as mock_run:
                self.assertEqual(main(argv), 0)
                mock_run.assert_called_once_with(initial_paths=(
                    Path("/tmp/First File.pdf"), Path("-second.pdf"), remote,
                ))

    def test_desktop_launcher_advertises_supported_archive_and_video_types(self):
        from gi.repository import Gio, GLib

        app_id = "io.github.zelda19.AmeToolkit"
        desktop = Path(__file__).resolve().parents[1] / "data" / f"{app_id}.desktop"
        entry = GLib.KeyFile()
        entry.load_from_file(str(desktop), GLib.KeyFileFlags.NONE)
        self.assertEqual(entry.get_string("Desktop Entry", "Exec"), "ame --open %U")
        self.assertEqual(entry.get_string("Desktop Entry", "Icon"), app_id)
        mime_types = {
            Gio.content_type_from_mime_type(mime)
            for mime in entry.get_string_list("Desktop Entry", "MimeType")
        }
        for mime in (
            "application/pdf", "application/zip", "application/vnd.rar",
            "application/x-compressed-tar", "application/x-xz-compressed-tar",
            "application/x-bzip2-compressed-tar", "application/x-zstd-compressed-tar",
            "video/mp4", "video/x-matroska", "video/quicktime", "video/webm", "video/x-msvideo",
        ):
            with self.subTest(mime=mime):
                self.assertIn(Gio.content_type_from_mime_type(mime), mime_types)

    def test_application_open_preserves_native_file_list(self):
        from ame_toolkit.gui import Application, Gio

        remote = "sftp://server/documents/item.pdf"
        files = [Gio.File.new_for_path("/tmp/a.pdf"), Gio.File.new_for_uri(remote)]
        application = Mock(spec=Application)
        Application.do_open(application, files, 2, "")
        application._open_inputs.assert_called_once_with((Path("/tmp/a.pdf"), remote))

    def test_application_command_line_resolves_paths_in_callers_directory(self):
        from ame_toolkit.gui import Application

        command = Mock()
        command.get_arguments.return_value = [
            "ame", "--", "./-a.pdf", "file://server/tmp/b.pdf", "/tmp/c.pdf",
        ]
        command.get_cwd.return_value = "/tmp/caller"
        application = Mock(spec=Application)
        self.assertEqual(Application.do_command_line(application, command), 0)
        application._open_inputs.assert_called_once_with((
            Path("/tmp/caller/-a.pdf"), "file://server/tmp/b.pdf", Path("/tmp/c.pdf"),
        ))

    def test_clipboard_lists_keep_local_and_remote_uris_in_order(self):
        from ame_toolkit.core.inputs import clipboard_file_inputs

        uri_list = (
            b"# copied files\r\nfile:///tmp/a%20b.pdf\r\n"
            b"\r\nsftp://server/photos/c.jpg\r\nfile://server/tmp/d.pdf"
        )
        expected = (Path("/tmp/a b.pdf"), "sftp://server/photos/c.jpg", "file://server/tmp/d.pdf")
        self.assertEqual(clipboard_file_inputs(uri_list, gnome=False), expected)
        self.assertEqual(clipboard_file_inputs(b"cut\n" + uri_list, gnome=True), expected)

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
