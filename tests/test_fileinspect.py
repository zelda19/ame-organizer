import contextlib
import hashlib
import io
import sys
import unittest
from unittest.mock import patch

from tests.support import TemporaryHome

from ame_toolkit import cli
from ame_toolkit.core import fileinspect


class FileInspectTests(TemporaryHome):
    def test_detects_magic_bytes_and_extension_mismatch(self):
        disguised = self.home / "photo.jpg"
        disguised.write_bytes(b"%PDF-1.4\nfake pdf")
        info = fileinspect.inspect_file(disguised)
        self.assertEqual(info.detected_type, "PDF document")
        self.assertEqual(info.mime_type, "application/pdf")
        self.assertTrue(info.extension_mismatch)
        self.assertIn("does not match", info.mismatch_note)
        self.assertEqual(info.sha256, hashlib.sha256(b"%PDF-1.4\nfake pdf").hexdigest())

        real_png = self.home / "ok.png"
        real_png.write_bytes(b"\x89PNG\r\n\x1a\ncontent")
        png_info = fileinspect.inspect_file(real_png)
        self.assertEqual(png_info.detected_type, "PNG image")
        self.assertFalse(png_info.extension_mismatch)

        script = self.home / "run.sh"
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        self.assertEqual(fileinspect.inspect_file(script).detected_type, "Script (shebang)")

    def test_verify_checksum_file_and_traversal_block(self):
        good = self.home / "good.txt"
        bad = self.home / "bad.txt"
        good.write_bytes(b"hello")
        bad.write_bytes(b"tampered")
        good_sum = hashlib.sha256(b"hello").hexdigest()
        wrong_sum = "0" * 64
        missing_sum = "1" * 64
        sums = self.home / "SHA256SUMS"
        sums.write_text(
            f"{good_sum}  good.txt\n{wrong_sum}  bad.txt\n{missing_sum}  gone.txt\n",
            encoding="utf-8",
        )
        entries = fileinspect.verify_checksum_file(sums)
        by_name = {e.filename: e.status for e in entries}
        self.assertEqual(by_name, {"good.txt": "ok", "bad.txt": "mismatch", "gone.txt": "missing"})

        evil = self.home / "evil.sums"
        evil.write_text(f"{good_sum}  ../escape.txt\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsafe path"):
            fileinspect.verify_checksum_file(evil)

    def test_cli_inspect_and_verify_sums(self):
        f = self.home / "doc.pdf"
        f.write_bytes(b"%PDF-1.7\n")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["ame", "inspect", str(f)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main()
        self.assertEqual(code, 0)
        self.assertIn("PDF document", out.getvalue())

        digest = hashlib.sha256(b"%PDF-1.7\n").hexdigest()
        sums = self.home / "SHA256SUMS"
        sums.write_text(f"{digest}  doc.pdf\n", encoding="utf-8")
        out = io.StringIO()
        with patch.object(sys, "argv", ["ame", "hash", "--verify-sums", str(sums)]), \
                contextlib.redirect_stdout(out):
            code = cli.main()
        self.assertEqual(code, 0)
        self.assertIn("doc.pdf: OK", out.getvalue())


if __name__ == "__main__":
    unittest.main()
