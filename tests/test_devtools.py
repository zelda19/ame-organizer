import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import tests.support  # ensures src/ is on sys.path

from ame_toolkit.core import devtools
from ame_toolkit.core.jobs import Cancelled, Job
from ame_toolkit.core.workspace import (
    Note,
    all_tags,
    detect_terminal,
    export_notes_markdown,
    extract_tags,
)


def _b64url(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class DevToolsTests(unittest.TestCase):
    def test_hash_text_and_unsupported_algorithm(self):
        self.assertEqual(devtools.SUPPORTED_ALGORITHMS, ("sha256", "sha512", "md5"))
        for algo in devtools.SUPPORTED_ALGORITHMS:
            expected = hashlib.new(algo, b"hello").hexdigest()
            self.assertEqual(devtools.hash_text("hello", algo), expected)
        self.assertEqual(devtools.hash_text("hello", "SHA256"), hashlib.sha256(b"hello").hexdigest())
        with self.assertRaises(ValueError):
            devtools.hash_text("hello", "sha1")

    def test_hash_file_streaming_progress_symlink_and_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "sample.bin"
            data = b"a" * 150000
            target.write_bytes(data)

            steps = []
            job = Job(progress=lambda done, total, path: steps.append((done, total, path)))
            digest = devtools.hash_file(target, "sha256", job)
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            self.assertTrue(len(steps) >= 2)
            self.assertEqual(steps[-1][0], len(data))
            self.assertEqual(steps[-1][1], len(data))

            link = root / "link.bin"
            link.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                devtools.hash_file(link)

            with self.assertRaisesRegex(ValueError, "regular files"):
                devtools.hash_file(root)

            cancelled = Job()
            cancelled.cancelled.set()
            with self.assertRaises(Cancelled):
                devtools.hash_file(target, "sha256", cancelled)

            with self.assertRaisesRegex(ValueError, "Could not open"):
                devtools.hash_file(root / "missing.bin")

    def test_verify_digest(self):
        actual = devtools.hash_text("abc")
        self.assertTrue(devtools.verify_digest(actual, actual))
        self.assertTrue(devtools.verify_digest(actual, f"  {actual.upper()}\n"))
        self.assertFalse(devtools.verify_digest(actual, ""))
        self.assertFalse(devtools.verify_digest(actual, "   "))
        self.assertFalse(devtools.verify_digest(actual, "0" * 64))

    def test_json_and_toml(self):
        pretty = devtools.format_json('{"b":1,"a":[2,3]}')
        self.assertEqual(pretty, '{\n  "b": 1,\n  "a": [\n    2,\n    3\n  ]\n}')
        self.assertEqual(devtools.format_json(pretty, minify=True), '{"b":1,"a":[2,3]}')
        with self.assertRaises(ValueError):
            devtools.format_json("")
        with self.assertRaisesRegex(ValueError, "Invalid JSON"):
            devtools.format_json("{bad}")

        toml_src = '[app]\nname = "ame"\nport = 8080\ndate = 2026-01-15\n'
        parsed = devtools.validate_toml(toml_src)
        self.assertEqual(parsed["app"]["name"], "ame")
        converted = json.loads(devtools.toml_to_json(toml_src))
        self.assertEqual(converted["app"]["port"], 8080)
        self.assertEqual(converted["app"]["date"], "2026-01-15")
        with self.assertRaises(ValueError):
            devtools.validate_toml("   ")
        with self.assertRaisesRegex(ValueError, "Invalid TOML"):
            devtools.validate_toml("= broken")

    def test_base64_and_url_codecs(self):
        encoded = devtools.b64_encode("hello 🌍")
        self.assertEqual(devtools.b64_decode(encoded), "hello 🌍")
        self.assertEqual(devtools.b64_decode(f" {encoded}\n"), "hello 🌍")
        with self.assertRaises(ValueError):
            devtools.b64_decode("   ")
        with self.assertRaisesRegex(ValueError, "padding"):
            devtools.b64_decode("abc")
        with self.assertRaisesRegex(ValueError, "Invalid Base64"):
            devtools.b64_decode("@@@@")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            devtools.b64_decode(base64.b64encode(b"\xff\xfe").decode("ascii"))

        raw = "a b/c?d=e&f=g"
        self.assertEqual(devtools.url_decode(devtools.url_encode(raw)), raw)

    def test_decode_jwt(self):
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {"sub": "123", "name": "Ame"}
        token = f"{_b64url(header)}.{_b64url(payload)}.sig"
        dec_h, dec_p = devtools.decode_jwt(token)
        self.assertEqual(dec_h, header)
        self.assertEqual(dec_p, payload)

        for bad in ("only.two", "a.b.c.d", "..sig", "!!!.@@@.sig", f"{_b64url([1, 2])}.{_b64url(payload)}.sig"):
            with self.assertRaisesRegex(ValueError, "Malformed JWT"):
                devtools.decode_jwt(bad)

    def test_diff_and_stats(self):
        diff = devtools.text_diff("line1\nline2\n", "line1\nline3\n", "a.txt", "b.txt")
        self.assertIn("--- a.txt", diff)
        self.assertIn("+++ b.txt", diff)
        self.assertIn("-line2", diff)
        self.assertIn("+line3", diff)
        self.assertEqual(devtools.text_diff("same\n", "same\n"), "")

        self.assertEqual(devtools.text_stats(""), {"lines": 0, "words": 0, "chars": 0})
        self.assertEqual(
            devtools.text_stats("hello world\nsecond line"),
            {"lines": 2, "words": 4, "chars": 23},
        )

    def test_generators(self):
        pw = devtools.generate_password(24, symbols=True)
        self.assertEqual(len(pw), 24)
        pw_nosym = devtools.generate_password(32, symbols=False)
        self.assertEqual(len(pw_nosym), 32)
        self.assertTrue(pw_nosym.isalnum())
        for bad in (0, 3, 257, True):
            with self.assertRaises(ValueError):
                devtools.generate_password(bad)

        tok = devtools.generate_token(32)
        self.assertTrue(len(tok) >= 32)
        for bad in (0, -1, 513, False):
            with self.assertRaises(ValueError):
                devtools.generate_token(bad)

        parsed_uuid = uuid.UUID(devtools.generate_uuid())
        self.assertEqual(parsed_uuid.version, 4)


class WorkspaceUpgradeTests(unittest.TestCase):
    def test_extract_and_all_tags(self):
        self.assertEqual(extract_tags("Fix #Bug and #Arch-Linux; ignore foo#bar and #bug"), ("bug", "arch-linux"))
        self.assertEqual(extract_tags("No tags here"), ())
        notes = (
            Note(1, "Alpha #zeta #beta", 1_700_000_000_000_000_000),
            Note(2, "Beta #alpha #BETA", 1_700_000_001_000_000_000),
        )
        self.assertEqual(all_tags(notes), ("alpha", "beta", "zeta"))

    def test_export_notes_markdown_refuses_overwrite_and_symlink(self):
        notes = (
            Note(1, "Release checklist\nCheck tests #release #qa", 1_700_000_000_000_000_000),
            Note(2, "Plain note", 1_700_000_001_000_000_000),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "notes.md"
            saved = export_notes_markdown(notes, dest)
            self.assertEqual(saved, dest)
            content = dest.read_text(encoding="utf-8")
            self.assertIn("# Ame Toolkit Notes", content)
            self.assertIn("## Release checklist", content)
            self.assertIn("#release #qa", content)
            self.assertIn("## Plain note", content)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)

            with self.assertRaisesRegex(ValueError, "Refusing to overwrite"):
                export_notes_markdown(notes, dest)

            link = root / "link.md"
            link.symlink_to(dest)
            with self.assertRaisesRegex(ValueError, "Refusing to overwrite"):
                export_notes_markdown(notes, link)

            empty_dest = root / "empty.md"
            export_notes_markdown((), empty_dest)
            self.assertIn("_No notes._", empty_dest.read_text(encoding="utf-8"))

            real_dir = root / "real"
            real_dir.mkdir()
            link_dir = root / "linkdir"
            link_dir.symlink_to(real_dir)
            with self.assertRaisesRegex(ValueError, "Unsafe destination directory"):
                export_notes_markdown(notes, link_dir / "nested" / "out.md")
            self.assertFalse((real_dir / "nested").exists())

    def test_cli_commands_and_cancelled_exit_code(self):
        import contextlib
        import io
        import shutil
        import sys
        from ame_toolkit import cli

        def run_cli(*argv):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, "argv", ["ame", *argv]), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main()
            return code, out.getvalue(), err.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, _ = run_cli("hash", "--text", "hello", "--expect", devtools.hash_text("hello"))
            self.assertEqual(code, 0)
            self.assertIn("Match", out)

            toml_file = root / "cfg.toml"
            toml_file.write_text('name = "ame"\n', encoding="utf-8")
            code, out, _ = run_cli("fmt", "toml", "--to-json", str(toml_file))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out), {"name": "ame"})

            token = f"{_b64url({'alg': 'none'})}.{_b64url({'sub': 'u1'})}.sig"
            code, out, _ = run_cli("jwt", token)
            self.assertEqual(code, 0)
            self.assertIn('"sub": "u1"', out)

            code, out, _ = run_cli("passgen", "--uuid")
            self.assertEqual(code, 0)
            uuid.UUID(out.strip())

            with patch("ame_toolkit.core.devtools.hash_file", side_effect=Cancelled()):
                sample = root / "f.bin"
                sample.write_bytes(b"x")
                code, _out, err = run_cli("hash", str(sample))
            self.assertEqual(code, 130)
            self.assertIn("Cancelled", err)

            from ame_toolkit.core import sandbox

            if sandbox.is_bwrap_available() and sandbox.system_tool("pdfunite") and sandbox.system_tool("pdftotext"):
                from tests.test_media import _make_text_pdf
                a = _make_text_pdf(root / "a.pdf", "Alpha")
                b = _make_text_pdf(root / "b.pdf", "Beta")
                merged = root / "m.pdf"
                code, _out, _ = run_cli("pdf", "merge", str(merged), str(a), str(b))
                self.assertEqual(code, 0)
                code, out, _ = run_cli("pdf", "text", str(merged))
                self.assertEqual(code, 0)
                self.assertIn("Alpha", out)

            try:
                from PIL import Image
            except ImportError:
                Image = None
            if Image is not None:
                img = root / "pic.png"
                out_dir = root / "imgs"
                out_dir.mkdir()
                Image.new("RGB", (20, 20), (1, 2, 3)).save(img)
                code, out, _ = run_cli("image", "convert", str(out_dir), "JPEG", str(img))
                self.assertEqual(code, 0)
                self.assertTrue(Path(out.strip()).is_file())

    def test_csv_json_regex_clean_and_case_tools(self):
        import contextlib
        import io
        import sys
        from ame_toolkit import cli

        csv_in = 'name,note\nAlice,"hello, world"\nBob,ok\n'
        as_json = devtools.csv_to_json(csv_in)
        self.assertEqual(json.loads(as_json)[0]["note"], "hello, world")
        back_csv = devtools.json_to_csv(as_json)
        self.assertIn("Alice", back_csv)
        self.assertIn('"hello, world"', back_csv)
        with self.assertRaisesRegex(ValueError, "list of objects"):
            devtools.json_to_csv('{"a": 1}')

        hits = devtools.test_regex(r"(\w+)=(\d+)", "a=10 B=20", ignore_case=True)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[1]["groups"], ("B", "20"))
        with self.assertRaisesRegex(ValueError, "Invalid regular expression"):
            devtools.test_regex("[unclosed", "abc")

        cleaned = devtools.clean_text("  b \n\n a \n b \n", trim=True, drop_empty=True, dedupe=True, sort_lines=True)
        self.assertEqual(cleaned, "a\nb")
        self.assertEqual(devtools.convert_case("helloWorld test", "snake"), "hello_world_test")
        self.assertEqual(devtools.convert_case("hello_world test", "camel"), "helloWorldTest")
        self.assertEqual(devtools.convert_case("HelloWorldTest", "kebab"), "hello-world-test")
        with self.assertRaisesRegex(ValueError, "Unsupported case style"):
            devtools.convert_case("x", "mocking")

        out = io.StringIO()
        with patch.object(sys, "argv", ["ame", "text", "case", "snake"]), \
                patch.object(sys, "stdin", io.StringIO("MyTestValue")), \
                contextlib.redirect_stdout(out):
            code = cli.main()
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "my_test_value")

    def test_detect_terminal(self):
        with patch("ame_toolkit.core.workspace.shutil.which", side_effect=lambda name: "/usr/bin/kitty" if name == "kitty" else None):
            self.assertEqual(detect_terminal(), ["/usr/bin/kitty"])

        with patch("ame_toolkit.core.workspace.shutil.which", side_effect=lambda name: "/usr/bin/wezterm" if name == "wezterm" else None):
            self.assertEqual(detect_terminal(), ["/usr/bin/wezterm", "start"])

        with patch("ame_toolkit.core.workspace.shutil.which", return_value=None):
            self.assertIsNone(detect_terminal())
