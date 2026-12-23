import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import support


class PrivateStateTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("unshare"), "unshare required")
    def test_private_state_in_unprivileged_user_namespace(self):
        probe = subprocess.run(["unshare", "-Ur", "true"], capture_output=True, text=True)
        if probe.returncode:
            self.skipTest(probe.stderr.strip())

        with tempfile.TemporaryDirectory(dir="/tmp") as temporary:
            result = subprocess.run(
                ["unshare", "-Ur", sys.executable, "-c", """
import os
from pathlib import Path
import sys

from ame_toolkit.core._private_state import read_json, write_json

path = Path(sys.argv[1]) / "ame-toolkit" / "settings.json"
write_json(path, {"ready": True})
assert read_json(path) == {"ready": True}
assert path.stat().st_uid == os.geteuid()
assert path.stat().st_mode & 0o777 == 0o600
""", temporary],
                env={**os.environ, "PYTHONPATH": str(Path(support.__file__).resolve().parents[1] / "src")},
                capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
