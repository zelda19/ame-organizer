from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.support import TemporaryHome

from ame_toolkit.core import imagetools, pdftools, sandbox


def _have_sandboxed(*tools: str) -> bool:
    return sandbox.is_bwrap_available() and all(sandbox.system_tool(t) for t in tools)

try:
    from PIL import Image
except ImportError:
    Image = None


def _make_text_pdf(path: Path, text: str) -> Path:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"endstream endobj\n",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(data))
        data.extend(obj)
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode("latin-1"))
    data.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("latin-1")
    )
    path.write_bytes(data)
    return path


class PdfToolsTests(TemporaryHome):
    def test_check_pdf_tools_returns_booleans(self):
        status = pdftools.check_pdf_tools()
        self.assertEqual(
            set(status),
            {"pdfunite", "pdftotext", "pdfseparate", "pdftoppm", "pdfimages",
             "gs", "soffice", "qpdf", "pdf2docx", "pillow"},
        )
        for value in status.values():
            self.assertIsInstance(value, bool)

    def test_merge_rejects_fewer_than_two_pdfs(self):
        one = _make_text_pdf(self.home / "one.pdf", "Only one")
        with self.assertRaisesRegex(ValueError, "at least two"):
            pdftools.merge_pdfs([one], self.home / "merged.pdf")

    def test_compress_rejects_invalid_preset(self):
        src = _make_text_pdf(self.home / "src.pdf", "Hello")
        with self.assertRaisesRegex(ValueError, "Unknown preset"):
            pdftools.compress_pdf(src, self.home / "out.pdf", preset="ultra")

    def test_non_overwrite_existing_and_symlink(self):
        one = _make_text_pdf(self.home / "one.pdf", "One")
        two = _make_text_pdf(self.home / "two.pdf", "Two")
        existing = self.home / "existing.pdf"
        existing.write_bytes(b"keep")
        link = self.home / "link.pdf"
        link.symlink_to(self.home / "target.pdf")

        for target in (existing, link):
            with self.assertRaisesRegex(ValueError, "already exists"):
                pdftools.merge_pdfs([one, two], target)
            with self.assertRaisesRegex(ValueError, "already exists"):
                pdftools.compress_pdf(one, target)
            with self.assertRaisesRegex(ValueError, "already exists"):
                pdftools.extract_text(one, output=target)
            with self.assertRaisesRegex(ValueError, "already exists"):
                pdftools.images_to_pdf([one], target)

        self.assertEqual(existing.read_bytes(), b"keep")

    def test_missing_tools_raise_actionable_errors(self):
        one = _make_text_pdf(self.home / "one.pdf", "One")
        two = _make_text_pdf(self.home / "two.pdf", "Two")
        with patch.object(shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "pdfunite"):
                pdftools.merge_pdfs([one, two], self.home / "m.pdf")
            with self.assertRaisesRegex(ValueError, "gs"):
                pdftools.compress_pdf(one, self.home / "c.pdf")
            with self.assertRaisesRegex(ValueError, "pdftotext"):
                pdftools.extract_text(one)

        img = self.home / "sample.png"
        img.write_bytes(b"placeholder")
        with patch.object(pdftools, "_load_pillow", return_value=None):
            with self.assertRaisesRegex(ValueError, "Pillow"):
                pdftools.images_to_pdf([img], self.home / "img.pdf")

    @unittest.skipUnless(_have_sandboxed("pdfunite", "pdftotext"), "poppler and usable bubblewrap required")
    def test_merge_and_extract_text(self):
        one = _make_text_pdf(self.home / "one.pdf", "First page text")
        two = _make_text_pdf(self.home / "two.pdf", "Second page text")
        merged = self.home / "merged.pdf"
        out = pdftools.merge_pdfs([one, two], merged)
        self.assertEqual(out, merged)
        self.assertTrue(merged.is_file())

        txt_out = self.home / "extracted.txt"
        text = pdftools.extract_text(merged, output=txt_out)
        self.assertIn("First page text", text)
        self.assertIn("Second page text", text)
        self.assertEqual(txt_out.read_text(encoding="utf-8"), text)

    @unittest.skipUnless(_have_sandboxed("gs"), "ghostscript and usable bubblewrap required")
    def test_compress_pdf(self):
        src = _make_text_pdf(self.home / "src.pdf", "Compress me please")
        dest = self.home / "compressed.pdf"
        out, before, after = pdftools.compress_pdf(src, dest, preset="ebook")
        self.assertEqual(out, dest)
        self.assertTrue(dest.is_file())
        self.assertEqual(before, src.stat().st_size)
        self.assertEqual(after, dest.stat().st_size)
        self.assertGreater(after, 0)

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_images_to_pdf_handles_rgba(self):
        rgb = self.home / "rgb.jpg"
        rgba = self.home / "rgba.png"
        Image.new("RGB", (60, 40), (200, 100, 50)).save(rgb, format="JPEG")
        Image.new("RGBA", (60, 40), (20, 120, 220, 128)).save(rgba, format="PNG")
        out = self.home / "bundle.pdf"
        result = pdftools.images_to_pdf([rgb, rgba], out)
        self.assertEqual(result, out)
        self.assertTrue(out.read_bytes().startswith(b"%PDF-"))
        if _have_sandboxed("pdftotext"):
            pdftools.extract_text(out)


class ImageToolsTests(TemporaryHome):
    def test_check_image_tools(self):
        self.assertIsInstance(imagetools.check_image_tools(), bool)

    def test_missing_pillow_raises_value_error(self):
        src = self.home / "a.png"
        src.write_bytes(b"fake")
        out_dir = self.home / "out"
        out_dir.mkdir()
        with patch.object(imagetools, "_load_pillow", return_value=None):
            with self.assertRaisesRegex(ValueError, "Pillow"):
                imagetools.convert_images([src], out_dir, "JPEG")
            with self.assertRaisesRegex(ValueError, "Pillow"):
                imagetools.resize_images([src], out_dir, max_size=100)
            with self.assertRaisesRegex(ValueError, "Pillow"):
                imagetools.strip_exif([src], out_dir)

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_convert_images_rgba_to_jpeg_and_collision(self):
        src = self.home / "logo.png"
        out_dir = self.home / "converted"
        out_dir.mkdir()
        Image.new("RGBA", (80, 60), (10, 80, 200, 128)).save(src, format="PNG")

        first = imagetools.convert_images([src], out_dir, "JPG", quality=80)[0]
        second = imagetools.convert_images([src], out_dir, "JPEG", quality=80)[0]
        webp = imagetools.convert_images([src], out_dir, "webp", quality=80)[0]

        self.assertEqual(first.name, "logo.jpg")
        self.assertEqual(second.name, "logo-1.jpg")
        self.assertEqual(webp.name, "logo.webp")
        with Image.open(first) as img:
            self.assertEqual(img.format, "JPEG")
            self.assertEqual(img.mode, "RGB")
        with Image.open(webp) as img:
            self.assertEqual(img.format, "WEBP")

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_resize_images_preserves_aspect_ratio(self):
        src = self.home / "wide.png"
        out_dir = self.home / "resized"
        out_dir.mkdir()
        Image.new("RGB", (400, 200), (100, 150, 200)).save(src, format="PNG")

        by_max = imagetools.resize_images([src], out_dir, max_size=100)[0]
        with Image.open(by_max) as img:
            self.assertEqual(img.size, (100, 50))

        by_height = imagetools.resize_images([src], out_dir, height=50)[0]
        with Image.open(by_height) as img:
            self.assertEqual(img.size, (100, 50))

        with self.assertRaisesRegex(ValueError, "Specify a max size"):
            imagetools.resize_images([src], out_dir)

    @unittest.skipUnless(_have_sandboxed("gs"), "ghostscript and usable bubblewrap required")
    def test_compress_pdf_percent_dir_and_mode(self):
        src = _make_text_pdf(self.home / "src.pdf", "Percent dir test")
        target_dir = self.home / "100% done"
        target_dir.mkdir()
        dest = target_dir / "out.pdf"
        out, before, after = pdftools.compress_pdf(src, dest, preset="ebook")
        self.assertEqual(out, dest)
        self.assertGreater(after, 0)
        self.assertEqual(before, src.stat().st_size)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o644)

    @unittest.skipUnless(_have_sandboxed("pdfunite", "pdftotext"), "poppler and usable bubblewrap required")
    def test_leading_dash_filename(self):
        import os

        dash = self.home / "-h"
        other = self.home / "other.pdf"
        _make_text_pdf(dash, "Dash filename text")
        _make_text_pdf(other, "Other page text")
        prev = Path.cwd()
        try:
            os.chdir(self.home)
            text = pdftools.extract_text(Path("-h"))
            self.assertIn("Dash filename text", text)
            merged = pdftools.merge_pdfs([Path("-h"), Path("other.pdf")], Path("dash-merged.pdf"))
            self.assertIn("Dash filename text", pdftools.extract_text(merged))
        finally:
            os.chdir(prev)

    def test_run_tool_cancels_subprocess(self):
        import sys
        import threading
        from ame_toolkit.core.jobs import Cancelled, Job

        job = Job()
        timer = threading.Timer(0.15, job.cancelled.set)
        timer.start()
        try:
            with (
                patch.object(pdftools, "sandbox_command", side_effect=lambda cmd, **_: list(cmd)),
                self.assertRaises(Cancelled),
            ):
                pdftools._run_tool(
                    [sys.executable, "-c", "import time; time.sleep(10)"],
                    "python",
                    "python",
                    job,
                    ro_paths=(self.home,),
                )
        finally:
            timer.cancel()

    def test_symlinked_ancestor_output_dir_rejected(self):
        real_dir = self.home / "real"
        real_dir.mkdir()
        link_dir = self.home / "linkdir"
        link_dir.symlink_to(real_dir)
        nested = link_dir / "sub"
        src = _make_text_pdf(self.home / "src.pdf", "hello")
        with self.assertRaisesRegex(ValueError, "Unsafe destination directory"):
            pdftools.extract_text(src, output=nested / "out.txt")
        with self.assertRaisesRegex(ValueError, "Unsafe destination directory"):
            pdftools.require_output_dir(link_dir)

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_images_to_pdf_preserves_exif_orientation(self):
        src = self.home / "portrait.jpg"
        img = Image.new("RGB", (80, 40), (10, 20, 30))
        exif = img.getexif()
        exif[0x0112] = 6
        img.save(src, format="JPEG", exif=exif)
        out = self.home / "portrait.pdf"
        pdftools.images_to_pdf([src], out)
        raw = out.read_bytes()
        self.assertIn(b"/Width 40\n/Height 80", raw)

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_strip_exif_removes_metadata_keeps_source(self):
        src = self.home / "photo.jpg"
        out_dir = self.home / "clean"
        out_dir.mkdir()
        img = Image.new("RGB", (64, 64), (120, 40, 80))
        exif = img.getexif()
        exif[0x010E] = "Private description"
        img.save(src, format="JPEG", exif=exif)

        with Image.open(src) as before:
            self.assertEqual(before.getexif().get(0x010E), "Private description")

        cleaned = imagetools.strip_exif([src], out_dir)[0]
        self.assertNotEqual(cleaned, src)
        with Image.open(cleaned) as after:
            self.assertNotIn(0x010E, after.getexif())
        with Image.open(src) as original:
            self.assertEqual(original.getexif().get(0x010E), "Private description")

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_strip_exif_and_resize_preserve_orientation_and_palette_alpha(self):
        out_dir = self.home / "out"
        out_dir.mkdir()

        portrait = self.home / "rot.jpg"
        img = Image.new("RGB", (100, 40), (50, 100, 150))
        exif = img.getexif()
        exif[0x0112] = 6
        img.save(portrait, format="JPEG", exif=exif)

        cleaned = imagetools.strip_exif([portrait], out_dir)[0]
        with Image.open(cleaned) as after:
            self.assertEqual(after.size, (40, 100))

        resized = imagetools.resize_images([portrait], out_dir, max_size=1600, width=20)[0]
        with Image.open(resized) as after:
            self.assertEqual(after.size, (20, 50))

        pal = Image.new("P", (16, 16), 0)
        pal.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
        pal.putpixel((8, 8), 1)
        pal.info["transparency"] = 0
        pal_path = self.home / "pal.png"
        pal.save(pal_path, format="PNG", transparency=0)
        clean_pal = imagetools.strip_exif([pal_path], out_dir)[0]
        with Image.open(clean_pal) as after:
            self.assertEqual(after.mode, "RGBA")
            self.assertEqual(after.getpixel((0, 0))[3], 0)
            self.assertEqual(after.getpixel((8, 8))[3], 255)

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_resize_images_uses_tightest_bounds(self):
        src = self.home / "big.png"
        out_dir = self.home / "out"
        out_dir.mkdir()
        Image.new("RGB", (400, 200), (1, 2, 3)).save(src, format="PNG")
        out = imagetools.resize_images([src], out_dir, max_size=1600, width=100, height=40)[0]
        with Image.open(out) as img:
            self.assertEqual(img.size, (80, 40))

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_publish_new_fallback_when_renameat2_unsupported(self):
        import ctypes
        import errno

        src = self.home / "src.png"
        out_dir = self.home / "out"
        out_dir.mkdir()
        Image.new("RGB", (10, 10), (9, 8, 7)).save(src, format="PNG")

        class FakeLibC:
            def __init__(self):
                def _rename(*_args):
                    ctypes.set_errno(errno.ENOSYS)
                    return -1
                self.renameat2 = _rename

        with patch.object(pdftools.ctypes, "CDLL", return_value=FakeLibC()):
            out = imagetools.convert_images([src], out_dir, "PNG")[0]
        self.assertTrue(out.is_file())
        self.assertEqual(out.stat().st_mode & 0o777, 0o644)

    def test_parse_page_spec_and_missing_office_tools(self):
        self.assertEqual(pdftools.parse_page_spec("1-2,5,2"), (1, 2, 5))
        with self.assertRaisesRegex(ValueError, "range"):
            pdftools.parse_page_spec("5-2")
        with self.assertRaisesRegex(ValueError, "out of range"):
            pdftools.parse_page_spec("4", max_pages=3)
        docx = self.home / "doc.docx"
        docx.write_bytes(b"fake")
        pdf = self.home / "doc.pdf"
        _make_text_pdf(pdf, "Hello")
        with patch.object(shutil, "which", return_value=None), \
                patch.object(pdftools, "_load_pdf2docx", return_value=None):
            with self.assertRaisesRegex(ValueError, "LibreOffice"):
                pdftools.office_to_pdf(docx, self.home / "out.pdf")
            with self.assertRaisesRegex(ValueError, "LibreOffice"):
                pdftools.pdf_to_word(pdf, self.home / "out.docx")
        with self.assertRaisesRegex(ValueError, "90, 180, or 270"):
            pdftools.rotate_pdf(pdf, self.home / "rot.pdf", 45)

    @unittest.skipUnless(_have_sandboxed("pdfseparate", "pdfunite", "pdftoppm", "gs"), "poppler, gs, and usable bubblewrap required")
    def test_split_rotate_render_and_protect_unlock_pdf(self):
        p1 = _make_text_pdf(self.home / "p1.pdf", "Page One")
        p2 = _make_text_pdf(self.home / "p2.pdf", "Page Two")
        merged = pdftools.merge_pdfs([p1, p2], self.home / "two.pdf")

        split = pdftools.split_pdf(merged, self.home / "only2.pdf", "2")
        text = pdftools.extract_text(split)
        self.assertIn("Page Two", text)
        self.assertNotIn("Page One", text)

        rotated = pdftools.rotate_pdf(p1, self.home / "rot90.pdf", 90)
        self.assertTrue(rotated.read_bytes().startswith(b"%PDF-"))

        img_dir = self.home / "rendered"
        img_dir.mkdir()
        pages = pdftools.pdf_to_images(merged, img_dir, fmt="png", dpi=72)
        self.assertEqual(len(pages), 2)

        prot = pdftools.protect_pdf(p1, self.home / "secret.pdf", "s3cr3t")
        self.assertTrue(prot.is_file())
        unlocked = pdftools.unlock_pdf(prot, self.home / "open.pdf", "s3cr3t")
        self.assertIn("Page One", pdftools.extract_text(unlocked))

    @unittest.skipUnless(
        sandbox.is_bwrap_available() and (sandbox.system_tool("soffice") or sandbox.system_tool("libreoffice")),
        "LibreOffice and usable bubblewrap required",
    )
    def test_office_to_pdf_and_pdf_to_word_isolated(self):
        txt = self.home / "note.rtf"
        txt.write_text(r"{\rtf1\ansi Hello LibreOffice\par}", encoding="utf-8")
        out_pdf = self.home / "note.pdf"
        pdftools.office_to_pdf(txt, out_pdf)
        self.assertTrue(out_pdf.read_bytes().startswith(b"%PDF-"))

        out_docx = self.home / "roundtrip.docx"
        pdftools.pdf_to_word(out_pdf, out_docx)
        self.assertTrue(out_docx.is_file())
        self.assertTrue(out_docx.read_bytes().startswith(b"PK"))

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_compress_image_to_target_reached_and_unreachable(self):
        import random

        rng = random.Random(42)
        src = self.home / "noisy.jpg"
        out_dir = self.home / "target_out"
        out_dir.mkdir()
        img = Image.new("RGB", (600, 400))
        img.putdata([(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)) for _ in range(600 * 400)])
        exif = img.getexif()
        exif[0x010E] = "Keep secret"
        img.save(src, format="JPEG", quality=95, exif=exif)
        orig_bytes = src.read_bytes()

        out, before, after, reached = imagetools.compress_image_to_target(
            src, out_dir, 40 * 1024, fmt="JPEG", strip_exif_data=True,
        )
        self.assertTrue(reached)
        self.assertLessEqual(after, 40 * 1024)
        self.assertEqual(before, len(orig_bytes))
        self.assertEqual(after, out.stat().st_size)
        self.assertEqual(src.read_bytes(), orig_bytes)
        with Image.open(out) as cleaned:
            self.assertNotIn(0x010E, cleaned.getexif())

        tiny_out, tiny_before, tiny_after, tiny_reached = imagetools.compress_image_to_target(
            src, out_dir, 50, fmt="JPEG", strip_exif_data=True,
        )
        self.assertFalse(tiny_reached)
        self.assertGreater(tiny_after, 50)
        self.assertTrue(tiny_out.is_file())
        self.assertEqual(tiny_before, len(orig_bytes))
        self.assertNotEqual(tiny_out, out)

    def test_parse_target_bytes(self):
        self.assertEqual(pdftools.parse_target_bytes(500, "KB"), 500 * 1024)
        self.assertEqual(pdftools.parse_target_bytes(2, "MB"), 2 * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            pdftools.parse_target_bytes(0, "KB")
        with self.assertRaisesRegex(ValueError, "Unsupported size unit"):
            pdftools.parse_target_bytes(2, "GB")

    @unittest.skipUnless(_have_sandboxed("gs"), "ghostscript and usable bubblewrap required")
    def test_compress_pdf_to_target_reached_and_unreachable(self):
        src = _make_text_pdf(self.home / "target_src.pdf", "Target compression test content")
        orig_bytes = src.read_bytes()
        out = self.home / "target_ok.pdf"
        saved, before, after, reached = pdftools.compress_pdf_to_target(src, out, 500 * 1024)
        self.assertEqual(saved, out)
        self.assertTrue(reached)
        self.assertLessEqual(after, 500 * 1024)
        self.assertEqual(before, len(orig_bytes))
        self.assertEqual(src.read_bytes(), orig_bytes)

        tiny_out = self.home / "target_tiny.pdf"
        saved_tiny, _, after_tiny, reached_tiny = pdftools.compress_pdf_to_target(src, tiny_out, 10)
        self.assertEqual(saved_tiny, tiny_out)
        self.assertFalse(reached_tiny)
        self.assertGreater(after_tiny, 10)
        self.assertTrue(tiny_out.is_file())

    @unittest.skipUnless(_have_sandboxed("gs") and Image is not None, "ghostscript, Pillow, and usable bubblewrap required")
    def test_compress_image_backed_pdf_reaches_200kb_target(self):
        import random

        rng = random.Random(7)
        photo = self.home / "scan.jpg"
        img = Image.new("RGB", (900, 1200))
        # Blocky texture compresses well with JPEG/downsampling while starting ~250-350 KB at Q95.
        pixels = []
        for y in range(1200):
            row_val = (y * 3) % 256
            for x in range(900):
                pixels.append((
                    (row_val + (x // 4) * 7 + rng.randint(0, 18)) % 256,
                    (row_val + (y // 4) * 5 + rng.randint(0, 18)) % 256,
                    ((x + y) // 3 + rng.randint(0, 18)) % 256,
                ))
        img.putdata(pixels)
        img.save(photo, format="JPEG", quality=95)
        src_pdf = self.home / "scanned.pdf"
        pdftools.images_to_pdf([photo], src_pdf)
        src_size = src_pdf.stat().st_size
        self.assertGreater(src_size, 200 * 1024)

        out = self.home / "scanned-200k.pdf"
        saved, before, after, reached = pdftools.compress_pdf_to_target(src_pdf, out, 200 * 1024)
        self.assertEqual(saved, out)
        self.assertEqual(before, src_size)
        self.assertTrue(reached, f"Expected <= 200 KB from {src_size} bytes, got {after} bytes")
        self.assertLessEqual(after, 200 * 1024)

    def test_run_batch_collects_failures_and_cancellation(self):
        from ame_toolkit.core.jobs import Cancelled, Job, run_batch

        items = [Path("ok1"), Path("bad"), Path("ok2")]

        def worker(path: Path, _job: Job):
            if path.name == "bad":
                raise ValueError("corrupt input")
            return path.with_suffix(".out")

        result = run_batch(items, worker)
        self.assertFalse(result.cancelled)
        self.assertEqual(len(result.succeeded), 2)
        self.assertEqual(len(result.failed), 1)
        self.assertEqual(result.failed[0].source, Path("bad"))
        self.assertEqual(result.failed[0].error, "corrupt input")

        job = Job()

        def cancel_second(path: Path, _job: Job):
            if path.name == "bad":
                job.cancelled.set()
                raise Cancelled("Cancelled.")
            return path

        cancelled_result = run_batch(items, cancel_second, job=job)
        self.assertTrue(cancelled_result.cancelled)
        self.assertEqual(len(cancelled_result.succeeded), 1)
        self.assertEqual(len(cancelled_result.failed), 0)
