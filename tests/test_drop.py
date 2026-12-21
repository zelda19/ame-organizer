import errno
import os
from unittest.mock import patch

from .support import Sandbox

from ame_toolkit.core.drop import compatible_actions, inspect_input


class SelectionTests(Sandbox):
    def input(self, name, content=b"sample"):
        path = self.home / name
        path.write_bytes(content)
        return path

    def actions(self, *sources, pdfunite=True, pillow=True):
        return compatible_actions([inspect_input(source) for source in sources],
                                  pdfunite=pdfunite, pillow=pillow)

    def test_pdf_merge_preserves_order_and_requires_two_inputs(self):
        first = self.input("résumé 5.PDF")
        second = self.input("résumé 1.pdf")
        self.assertEqual(self.actions(first), {"archive": (first,)})
        self.assertEqual(self.actions(first, second), {"merge": (first, second), "archive": (first, second)})
        self.assertEqual(self.actions(first, second, pdfunite=False), {"archive": (first, second)})

    def test_multiple_images_use_same_ordered_inputs_for_all_actions(self):
        photos = (self.input("last.WebP"), self.input("first.jpg"), self.input("second.png"))
        self.assertEqual(self.actions(*photos),
                         dict.fromkeys(("convert", "resize", "strip", "images", "archive"), photos))
        self.assertEqual(self.actions(*photos, pillow=False), {"archive": photos})

    def test_mixed_selection_excludes_unavailable_and_offers_subsets(self):
        folder = self.home / "archive.pdf"
        folder.mkdir()
        missing = self.home / "missing.png"
        pdfs = self.input("a.pdf"), self.input("b.pdf")
        photo = self.input("photo.jpg")
        unknown = self.input("data.bin")
        selection = (pdfs[0], folder, missing, photo, unknown, pdfs[1])
        actions = self.actions(*selection)
        self.assertEqual(actions["merge"], pdfs)
        self.assertEqual(actions["resize"], (photo,))
        self.assertEqual(actions["archive"], (pdfs[0], folder, photo, unknown, pdfs[1]))

    def test_multiple_folders_are_archivable(self):
        folders = self.home / "first folder", self.home / "猫"
        for folder in folders:
            folder.mkdir()
        self.assertEqual(self.actions(*folders), {"archive": folders})

    def test_reports_missing_inaccessible_and_unsupported_inputs(self):
        reading = self.input("unreadable.pdf")
        with patch("ame_toolkit.core.drop.os.open", side_effect=PermissionError(errno.EACCES, "denied")):
            self.assertEqual(inspect_input(reading).problem, "Could not read this item.")
        self.assertEqual(inspect_input(reading.with_name("missing")).problem, "Path not found.")
        pipe = self.home / "pipe.png"
        os.mkfifo(pipe)
        link = self.home / "link.pdf"
        link.symlink_to(reading)
        self.assertTrue(inspect_input(pipe).problem)
        self.assertTrue(inspect_input(link).problem)
        self.assertTrue(inspect_input("sftp://example.test/report.pdf").problem)
        self.assertEqual(self.actions(pipe, link), {})

    def test_duplicate_path_spellings_normalize_and_report_byte_size(self):
        path = self.input("file with spaces.png", b"12345")
        folder = self.home / "folder"
        folder.mkdir()
        alias = folder / ".." / path.name
        self.assertEqual(inspect_input(alias), inspect_input(path))
        self.assertEqual(inspect_input(path).size, 5)
