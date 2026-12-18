import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.downloads = self.home / "Downloads"
        self.downloads.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "HOME": tmp.name, "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_DATA_HOME": str(self.home / "data"),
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
