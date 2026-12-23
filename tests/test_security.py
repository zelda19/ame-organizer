from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.support import TemporaryHome

from ame_toolkit.core import archives, imagetools, mediatools, pdftools, sandbox


class SecurityHardeningTests(TemporaryHome):
    def test_sandbox_command_fails_closed_without_bubblewrap(self):
        src = self.home / "in.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        with patch.object(sandbox, "bwrap_path", return_value=None):
            with self.assertRaisesRegex(ValueError, "Install.*bubblewrap"):
                sandbox.sandbox_command(["gs", str(src)], ro_paths=(src,))
        with patch.object(sandbox, "bwrap_path", return_value="/usr/bin/bwrap"), \
                patch.object(sandbox, "is_bwrap_available", return_value=False):
            with self.assertRaisesRegex(ValueError, "user namespaces"):
                sandbox.sandbox_command(["gs", str(src)], ro_paths=(src,))

    def test_sandbox_command_wraps_when_available(self):
        src = self.home / "in.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        out_dir = self.home / "out"
        out_dir.mkdir(mode=0o700)

        with patch.object(sandbox, "is_bwrap_available", return_value=True), \
                patch.object(sandbox, "bwrap_path", return_value="/usr/bin/bwrap"), \
                patch.object(sandbox, "system_tool", side_effect=lambda name: f"/usr/bin/{name}"):
            wrapped = sandbox.sandbox_command(["gs", str(src)], ro_paths=(src,), rw_dirs=(out_dir,))
            self.assertEqual(wrapped[0], "/usr/bin/bwrap")
            for flag in ("--die-with-parent", "--unshare-net", "--clearenv", "--cap-drop", "ALL", "--ro-bind", "--bind"):
                self.assertIn(flag, wrapped)
            home_idx = wrapped.index("HOME")
            self.assertEqual(wrapped[home_idx + 1], "/tmp")
            self.assertNotEqual(wrapped[home_idx + 1], str(out_dir))
            self.assertEqual(wrapped[-2:], ["/usr/bin/gs", str(src)])
            self.assertNotIn("/etc", wrapped)

        with self.assertRaisesRegex(ValueError, "ro_paths or rw_dirs"):
            pdftools._run_tool(["true"], "true", "coreutils", pdftools.Job())

        sandbox.reset_sandbox_cache()
        with patch.object(sandbox, "bwrap_path", return_value=None):
            self.assertFalse(sandbox.is_bwrap_available())
        sandbox.reset_sandbox_cache()

    def test_live_bwrap_pdf_and_archive_integration(self):
        import subprocess
        from tests.test_media import _make_text_pdf

        sandbox.reset_sandbox_cache()
        if not sandbox.is_bwrap_available():
            self.skipTest("bwrap user namespaces unavailable in this environment")

        out_dir = self.home / "out"
        out_dir.mkdir()

        if all(shutil.which(cmd) for cmd in ("pdfseparate", "pdfunite", "pdftotext", "pdftoppm", "pdfimages", "gs")):
            p1 = _make_text_pdf(self.home / "p1.pdf", "One")
            p2 = _make_text_pdf(self.home / "p2.pdf", "Two")
            merged = pdftools.merge_pdfs([p1, p2], out_dir / "merged.pdf")
            split = pdftools.split_pdf(merged, out_dir / "split.pdf", "2")
            self.assertIn("Two", pdftools.extract_text(split))
            rotated = pdftools.rotate_pdf(p1, out_dir / "rot.pdf", 90)
            self.assertTrue(rotated.is_file())
            imgs_dir = out_dir / "imgs"
            imgs_dir.mkdir()
            pages = pdftools.pdf_to_images(merged, imgs_dir, fmt="png", dpi=72)
            self.assertEqual(len(pages), 2)
            emb_dir = out_dir / "emb"
            emb_dir.mkdir()
            pdftools.extract_pdf_images(merged, emb_dir)
            self.assertFalse((out_dir / ".cache").exists())
            self.assertFalse((out_dir / ".config").exists())

        sample = self.home / "hello.txt"
        sample.write_text("bwrap test", encoding="utf-8")
        if shutil.which("zstd") and (shutil.which("bsdtar") or shutil.which("tar")):
            tzst = out_dir / "sample.tar.zst"
            archives.create_archive([sample], tzst, fmt="tar.zst")
            info = archives.inspect_archive(tzst)
            self.assertTrue(any("hello.txt" in e.name for e in info.entries))
            ext_dir = out_dir / "tzst_ext"
            ext_dir.mkdir()
            folder, count = archives.extract_archive(tzst, ext_dir)
            self.assertEqual(count, 1)
            self.assertTrue((folder / "hello.txt").is_file())

        if shutil.which("7z"):
            arc7z = out_dir / "sample.7z"
            subprocess.run(["7z", "a", "-y", str(arc7z), str(sample)], check=True, stdout=subprocess.DEVNULL)
            info7z = archives.inspect_archive(arc7z)
            self.assertTrue(any("hello.txt" in e.name for e in info7z.entries))
            ext7z = out_dir / "7z_ext"
            ext7z.mkdir()
            folder7z, count7z = archives.extract_archive(arc7z, ext7z)
            self.assertEqual(count7z, 1)
            self.assertTrue((folder7z / "hello.txt").is_file())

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

        with patch.object(pdftools, "system_tool", side_effect=only_gs), \
                patch.object(pdftools, "_run_tool", side_effect=fake_run):
            pdftools.protect_pdf(src, out_prot, secret)
            pdftools.unlock_pdf(src, out_open, secret)

        def only_qpdf(name):
            return "/usr/bin/qpdf" if name == "qpdf" else None

        with patch.object(pdftools, "system_tool", side_effect=only_qpdf), \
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

        with patch.object(pdftools, "system_tool", return_value="/usr/bin/ffmpeg"), \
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

    def test_publish_loops_retry_only_on_output_exists(self):
        from unittest.mock import MagicMock
        from ame_toolkit.core import workflows

        out_dir = self.home / "out"
        out_dir.mkdir()
        src = self.home / "in.txt"
        src.write_text("x")
        image = MagicMock()
        image.save.side_effect = lambda path, **_: Path(path).write_bytes(b"img")
        # A second call means the loop retried a non-collision error; fail loudly instead of hanging.
        retried = AssertionError("retried a non-collision error")
        cases = (
            (imagetools, lambda: imagetools._save_new(image, out_dir, "a", ".png", "PNG", {})),
            (workflows, lambda: workflows._publish_temp_to_dest(src, out_dir, set())),
        )
        for module, publish in cases:
            with self.subTest(module=module.__name__):
                with patch.object(module, "publish_new", side_effect=[ValueError("unsafe output"), retried]) as mock:
                    with self.assertRaisesRegex(ValueError, "unsafe output"):
                        publish()
                self.assertEqual(mock.call_count, 1)
                done = out_dir / f"{module.__name__}.done"
                with patch.object(module, "publish_new", side_effect=[pdftools.OutputExists("taken"), done]) as mock:
                    self.assertEqual(publish(), done)
                self.assertEqual(mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
