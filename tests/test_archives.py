import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import tarfile
import unittest
from unittest.mock import patch
import zipfile

from tests.support import TemporaryHome

from ame_toolkit import cli
from ame_toolkit.core import archives


class ArchivesTests(TemporaryHome):
    def test_create_inspect_and_extract_zip_with_skip_dev_caches(self):
        proj = self.home / "proj"
        (proj / "src").mkdir(parents=True)
        (proj / "node_modules").mkdir()
        (proj / ".git").mkdir()
        (proj / "src/app.py").write_text("print('ok')\n", encoding="utf-8")
        (proj / "node_modules/junk.js").write_text("x", encoding="utf-8")
        (proj / ".git/HEAD").write_text("ref", encoding="utf-8")

        out_zip = self.home / "proj.zip"
        archives.create_archive([proj], out_zip, fmt="zip", skip_dev_caches=True)
        info = archives.inspect_archive(out_zip)
        names = {e.name for e in info.entries}
        self.assertIn("proj/src/app.py", names)
        self.assertFalse(any("node_modules" in n or ".git" in n for n in names))
        self.assertEqual(info.file_count, 1)

        dest = self.home / "out"
        dest.mkdir()
        extracted_dir, count = archives.extract_archive(out_zip, dest, subfolder=True)
        self.assertEqual(count, 1)
        self.assertEqual(extracted_dir, dest / "proj")
        self.assertTrue((extracted_dir / "proj/src/app.py").is_file())

    def test_create_archives_with_duplicate_basenames_and_overlapping_folders(self):
        first = self.home / "first" / "project"
        second = self.home / "second" / "project"
        nested = first / "project"
        nested.mkdir(parents=True)
        second.mkdir(parents=True)
        (first / "readme.txt").write_text("first", encoding="utf-8")
        (second / "readme.txt").write_text("second", encoding="utf-8")
        (nested / "readme.txt").write_text("nested", encoding="utf-8")
        reserved = self.home / "project-2"
        reserved.write_text("original name", encoding="utf-8")

        for fmt in ("zip", "tar.gz"):
            with self.subTest(fmt=fmt):
                archive = self.home / f"multiple.{fmt}"
                archives.create_archive(
                    [first, second, nested, reserved, first / "readme.txt", second / "readme.txt"],
                    archive,
                    fmt=fmt,
                )
                dest = self.home / f"output-{fmt}"
                dest.mkdir()
                extracted, count = archives.extract_archive(archive, dest)
                self.assertEqual(count, 7)
                for member, expected in (
                    ("project/readme.txt", "first"),
                    ("project/project/readme.txt", "nested"),
                    ("project-3/readme.txt", "second"),
                    ("project-4/readme.txt", "nested"),
                    ("project-2", "original name"),
                    ("readme.txt", "first"),
                    ("readme-2.txt", "second"),
                ):
                    self.assertEqual((extracted / member).read_text(encoding="utf-8"), expected)

    def test_create_archives_with_empty_folders(self):
        folder = self.home / "empty"
        folder.mkdir()
        sample = self.home / "sample.txt"
        sample.write_text("data", encoding="utf-8")

        for fmt in ("zip", "tar.gz"):
            for sources, expected_count in (([folder], 0), ([sample, folder], 1)):
                with self.subTest(fmt=fmt, file_count=expected_count):
                    archive = self.home / f"empty-{expected_count}.{fmt}"
                    archives.create_archive(sources, archive, fmt=fmt)
                    dest = self.home / f"output-{expected_count}-{fmt}"
                    dest.mkdir()
                    extracted, count = archives.extract_archive(archive, dest)
                    self.assertEqual(count, expected_count)
                    self.assertTrue((extracted / "empty").is_dir())

    def test_zip_slip_and_symlink_escape_blocked(self):
        bad_zip = self.home / "evil.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../escape.txt", "boom")
        dest = self.home / "dest"
        dest.mkdir()
        with self.assertRaisesRegex(ValueError, "traversal"):
            archives.extract_archive(bad_zip, dest)

        abs_zip = self.home / "abs.zip"
        with zipfile.ZipFile(abs_zip, "w") as zf:
            zf.writestr("/etc/passwd", "boom")
        with self.assertRaisesRegex(ValueError, "absolute"):
            archives.extract_archive(abs_zip, dest)

        bad_tar = self.home / "evil.tar.gz"
        with tarfile.open(bad_tar, "w:gz") as tf:
            link = tarfile.TarInfo("link")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../outside"
            tf.addfile(link)
        with self.assertRaisesRegex(ValueError, "escapes"):
            archives.extract_archive(bad_tar, dest)

    def test_create_tar_gz_and_tar_zst_and_cli(self):
        sample = self.home / "hello.txt"
        sample.write_text("hello archive", encoding="utf-8")
        tgz = self.home / "hello.tar.gz"
        archives.create_archive([sample], tgz, fmt="tar.gz")
        info = archives.inspect_archive(tgz)
        self.assertEqual(info.format, "tar.gz")
        self.assertEqual(info.file_count, 1)

        out_buf = io.StringIO()
        with patch.object(sys, "argv", ["ame", "archive", "list", str(tgz)]), \
                contextlib.redirect_stdout(out_buf):
            code = cli.main()
        self.assertEqual(code, 0)
        self.assertIn("hello.txt", out_buf.getvalue())

        if shutil.which("zstd") and (shutil.which("bsdtar") or shutil.which("tar")):
            tzst = self.home / "hello.tar.zst"
            archives.create_archive([sample], tzst, fmt="tar.zst")
            zinfo = archives.inspect_archive(tzst)
            self.assertEqual(zinfo.format, "tar.zst")
            self.assertTrue(any("hello.txt" in e.name for e in zinfo.entries))
            zdest = self.home / "zout"
            zdest.mkdir()
            folder, count = archives.extract_archive(tzst, zdest)
            self.assertEqual(count, 1)
            self.assertTrue((folder / "hello.txt").is_file())

    def test_missing_external_tools_raise_actionable_errors(self):
        fake = self.home / "a.7z"
        fake.write_bytes(b"placeholder")
        with patch.object(shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "7z"):
                archives.inspect_archive(fake)
            fake_rar = self.home / "a.rar"
            fake_rar.write_bytes(b"placeholder")
            with self.assertRaisesRegex(ValueError, "unrar"):
                archives.inspect_archive(fake_rar)
            fake_zst = self.home / "a.tar.zst"
            fake_zst.write_bytes(b"placeholder")
            with self.assertRaisesRegex(ValueError, "zstd"):
                archives.inspect_archive(fake_zst)

    def test_free_space_check_rejects_large_archive(self):
        sample = self.home / "a.txt"
        sample.write_text("data", encoding="utf-8")
        zpath = self.home / "a.zip"
        archives.create_archive([sample], zpath, fmt="zip")
        dest = self.home / "d"
        dest.mkdir()
        with patch.object(shutil, "disk_usage", return_value=os.statvfs_result((4096, 4096, 1, 0, 0, 0, 0, 0, 0, 255))):
            with patch("ame_toolkit.core.archives.shutil.disk_usage") as du:
                du.return_value.free = 0
                with self.assertRaisesRegex(ValueError, "Not enough free space"):
                    archives.extract_archive(zpath, dest)


if __name__ == "__main__":
    unittest.main()
