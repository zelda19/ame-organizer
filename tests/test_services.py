import json
import os
from subprocess import TimeoutExpired
from unittest.mock import patch

from .support import Sandbox


SERVICES = [
    {"unit": "zeta.service", "load": "loaded", "active": "active", "sub": "running",
     "description": "Local music player"},
    {"unit": "alpha.service", "load": "loaded", "active": "failed", "sub": "failed",
     "description": "Network & sync"},
    {"unit": "archive.service", "load": "masked", "active": "inactive", "sub": "dead",
     "description": "Archive helper"},
]


class ServiceTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.command_log = self.home / "command"
        self.program = self.home / "systemctl"
        self.program.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@" > "$HOME/command"\n'
            f"cat <<'JSON'\n{json.dumps(SERVICES)}\nJSON\n")
        self.program.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {"PATH": f"{self.home}:{os.environ['PATH']}"}))

    def test_display_free_read_only_service_listing_and_local_filters(self):
        listing = self.command("-S", "-m", "ame_toolkit", "services")
        self.assertLess(listing.index("alpha.service"), listing.index("zeta.service"))
        self.assertIn("masked", listing)
        self.assertIn("running", listing)
        self.assertEqual(self.command_log.read_text().splitlines(), [
            "--system", "list-units", "--type=service", "--all", "--no-pager",
            "--no-ask-password", "--output=json",
        ])
        matches = self.ame("services", "--user", "--state", "failed", "NETWORK")
        self.assertIn("alpha.service", matches)
        self.assertNotIn("zeta.service", matches)
        self.assertIn("--user", self.command_log.read_text())
        self.assertNotIn("NETWORK", self.command_log.read_text())
        self.assertIn("No matching", self.ame("services", "--", "--help"))
        self.assertNotIn("--help", self.command_log.read_text())

    def test_no_bus_missing_tool_and_malformed_output_are_actionable(self):
        self.program.write_text("#!/bin/sh\necho 'Bus unavailable' >&2\nexit 1\n")
        self.assertIn("Bus unavailable", self.ame("services", status=1))
        for invalid in ("invalid", "{}", '[{"unit":null}]'):
            self.program.write_text(f"#!/bin/sh\necho '{invalid}'\n")
            self.assertIn("Unexpected systemctl", self.ame("services", status=1))
        with patch.dict(os.environ, {"PATH": str(self.downloads)}):
            self.assertIn("requires systemctl", self.ame("services", status=1))

    def test_timeout_and_cancellation(self):
        from ame_toolkit.core.jobs import Cancelled, Job
        from ame_toolkit.core.services import services
        job = Job()
        job.cancelled.set()
        with self.assertRaises(Cancelled):
            services(job=job)
        self.assertFalse(self.command_log.exists())
        with patch("subprocess.run", side_effect=TimeoutExpired("systemctl", 5)):
            with self.assertRaisesRegex(ValueError, "timed out"):
                services()
