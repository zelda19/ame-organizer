from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.support import TemporaryHome

from ame_toolkit.core import archives, imagetools, mediatools, pdftools, sandbox


class SecurityHardeningTests(TemporaryHome):
    def test_sandbox_command_wraps_when_available_and_falls_back(self):
        src = self.home / "in.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        out_dir = self.home / "out"
        out_dir.mkdir()

        with patch.object(sandbox, "is_bwrap_available", return_value=False):
            self.assertEqual(
                sandbox.sandbox_command(["gs", str(src)], ro_paths=(src,), rw_dirs=(out_dir,)),
                ["gs", str(src)],
            )

        with patch.object(sandbox, "is_bwrap_available", return_value=True), \
                patch.object(sandbox, "bwrap_path", return_value="/usr/bin/bwrap"):
            wrapped = sandbox.sandbox_command(["gs", str(src)], ro_paths=(src,), rw_dirs=(out_dir,))
            self.assertEqual(wrapped[0], "/usr/bin/bwrap")
            for flag in ("--die-with-parent", "--unshare-all", "--cap-drop", "ALL", "--ro-bind", "--bind"):
                self.assertIn(flag, wrapped)
            self.assertEqual(wrapped[-2:], ["gs", str(src)])

        sandbox.reset_sandbox_cache()
        with patch.object(sandbox, "bwrap_path", return_value=None):
            self.assertFalse(sandbox.is_bwrap_available())
        sandbox.reset_sandbox_cache()

    def test_pdf_protect_and_unlock_keep_passwords_out_of_argv(self):
        src = self.home / "plain.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        out_prot = self.home / "prot.pdf"
        out_open = self.home / "open.pdf"
        secret = "SuperSecret!99"
        calls: list[tuple[list[str], str | None]] = []

        def fake_run(cmd, *_args, stdin_data=None, **_kwargs):
            calls.append((list(cmd), stdin_data))
            for item in cmd:
                if item.startswith("@"):
                    arg_path = Path(item[1:])
                    self.assertEqual(arg_path.stat().st_mode & 0o777, 0o600)
                if item.startswith("-sOutputFile="):
                    Path(item.split("=", 1)[1].replace("%%", "%")).write_bytes(b"%PDF-1.4\n")
            if "--decrypt" in cmd or (len(cmd) == 2 and cmd[1].startswith("@")):
                if len(cmd) == 2 and cmd[1].startswith("@"):
                    lines = Path(cmd[1][1:]).read_text(encoding="utf-8").splitlines()
                    Path(lines[-1]).write_bytes(b"%PDF-1.4\n")
                else:
                    Path(cmd[-1]).write_bytes(b"%PDF-1.4\n")
            return "", ""

        def only_gs(name):
            return "/usr/bin/gs" if name == "gs" else None

        with patch.object(shutil, "which", side_effect=only_gs), \
                patch.object(pdftools, "_run_tool", side_effect=fake_run):
            pdftools.protect_pdf(src, out_prot, secret)
            pdftools.unlock_pdf(src, out_open, secret)

        def only_qpdf(name):
            return "/usr/bin/qpdf" if name == "qpdf" else None

        with patch.object(shutil, "which", side_effect=only_qpdf), \
                patch.object(pdftools, "_run_tool", side_effect=fake_run):
            pdftools.protect_pdf(src, self.home / "qprot.pdf", secret)
            pdftools.unlock_pdf(src, self.home / "qopen.pdf", secret)

        self.assertEqual(len(calls), 4)
        for cmd, _stdin in calls:
            for arg in cmd:
                self.assertNotIn(secret, arg)
        self.assertEqual(calls[3][1], secret + "\n")
        self.assertIn("--password-file=-", calls[3][0])

    def test_ffmpeg_uses_nostdin_and_protocol_whitelist(self):
        src = self.home / "clip.mp4"
        src.write_bytes(b"fake")
        recorded: list[list[str]] = []

        def fake_run(cmd, *_args, **_kwargs):
            recorded.append(list(cmd))
            Path(cmd[-1]).write_bytes(b"out")
            return "", ""

        with patch.object(shutil, "which", return_value="/usr/bin/ffmpeg"), \
                patch.object(mediatools, "_run_tool", side_effect=fake_run):
            mediatools.extract_audio(src, self.home / "a.mp3")
            mediatools.trim_or_compress_video(src, self.home / "b.mp4")
            mediatools.video_to_gif(src, self.home / "c.gif")

        self.assertEqual(len(recorded), 4)
        for cmd in recorded:
            self.assertIn("-nostdin", cmd)
            idx = cmd.index("-protocol_whitelist")
            self.assertEqual(cmd[idx + 1], "file,pipe")

    def test_archive_zip_bomb_and_pillow_decompression_bomb(self):
        with self.assertRaisesRegex(ValueError, "exceeding the safe limit"):
            archives._check_zip_bomb(1024, 1024, archives.MAX_ARCHIVE_MEMBERS + 1)
        with self.assertRaisesRegex(ValueError, "zip bomb"):
            archives._check_zip_bomb(1024, 200 * 1024 * 1024, 10)
        archives._check_zip_bomb(1024, 10 * 1024, 5)

        try:
            from PIL import Image
        except ImportError:
            return
        img_path = self.home / "tiny.png"
        out_dir = self.home / "out"
        out_dir.mkdir()
        Image.new("RGB", (8, 8), (1, 2, 3)).save(img_path, format="PNG")
        with patch.object(Image, "open", side_effect=Image.DecompressionBombError("too big")):
            with self.assertRaisesRegex(ValueError, "safe pixel limit"):
                imagetools.convert_images([img_path], out_dir, "PNG")
            with self.assertRaisesRegex(ValueError, "safe pixel limit"):
                imagetools.resize_images([img_path], out_dir, max_size=4)
            with self.assertRaisesRegex(ValueError, "safe pixel limit"):
                imagetools.strip_exif([img_path], out_dir)
            with self.assertRaisesRegex(ValueError, "safe pixel limit"):
                pdftools.images_to_pdf([img_path], self.home / "bomb.pdf")


if __name__ == "__main__":
    unittest.main()
