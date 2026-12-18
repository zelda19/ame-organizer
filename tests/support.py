import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class TemporaryHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.downloads = self.home / "Downloads"
        self.downloads.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_DATA_HOME": str(self.home / "data"),
        }))


class Sandbox(TemporaryHome):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {
            "PYTHONPATH": str(ROOT / "src"), "DISPLAY": "", "WAYLAND_DISPLAY": "",
        }))

    def command(self, *args, answers="", status=0):
        result = subprocess.run(
            [sys.executable, *args], cwd=self.home, input=answers, text=True,
            capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def legacy(self, *args, **kwargs):
        return self.command(ROOT / "organizer.py", *args, **kwargs)

    def ame(self, *args, **kwargs):
        return self.command("-m", "ame_toolkit", *args, **kwargs)
